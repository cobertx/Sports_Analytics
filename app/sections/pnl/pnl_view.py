"""Persistent personal P&L tab; recording history never places an order."""
from app.components.presentation import signed_state
from datetime import datetime
from decimal import Decimal
from uuid import uuid4
import sqlite3

from app.shell.navigation import scoped_callback

from dash import Input,Output,State,ctx,dcc,html,no_update,set_props
from dash.exceptions import PreventUpdate
import plotly.graph_objects as go

from sports_analytics import pnl
from app.components.charts import empty_figure
from app.sections.pnl import bet_history, manual_entry
from app.sections.backtesting.backtesting_results import field,figure


def dollars(cents):return f'${Decimal(cents)/100:,.2f}'


def local(value):return datetime.fromisoformat(value).astimezone(pnl.ZONE).strftime('%Y-%m-%d %H:%M:%S %Z') if value else ''


def balance_chart(entries, through=None):
    chart = figure('Recorded balance history', 'Date/time (America/Indianapolis)', 'USD')
    names = ('FanDuel', 'Kalshi', 'Combined')
    totals = {name: [0, 0] for name in names[:2]}
    changes = {}
    active = set()
    for event in entries:
        name = event['account'].strip().casefold()
        if name in {'fanduel', 'kalshi'}:
            changes.setdefault(event['at'], []).append(event)
    if not changes:
        chart.add_annotation(text='Record a FanDuel bet or sync Kalshi to see your balance history.',
                             x=.5, y=.5, xref='paper', yref='paper', showarrow=False)
        return chart
    if through and through > max(changes):
        changes[through] = []
    points = {name: [] for name in names}
    dates = sorted(changes)
    for date in dates:
        for event in changes[date]:
            name = event['account'].strip().lower()
            name = 'FanDuel' if name == 'fanduel' else 'Kalshi'
            active.add(name)
            totals[name][0] += event['cash'] + event['open']
            totals[name][1] += event['pnl']
        for name in names[:2]:
            points[name].append(tuple(totals[name]) if name in active else (None, None))
        points['Combined'].append(tuple(map(sum, zip(*totals.values()))))
    x = [datetime.fromisoformat(date).astimezone(pnl.ZONE).replace(tzinfo=None).isoformat() for date in dates]
    for name, color in zip(names, ('#4ba8ff', '#2dcc9f', '#f0ae54')):
        y, profit = zip(*points[name])
        chart.add_trace(go.Scatter(
            x=x, y=[v / 100 if v is not None else None for v in y], name=name, mode='lines+markers',
            line=dict(shape='hv', color=color), marker=dict(size=4),
            customdata=[v / 100 if v is not None else None for v in profit],
            hovertemplate='%{x|%b %d, %Y %H:%M}<br>Portfolio $%{y:,.2f}<br>Cumulative P&L $%{customdata:,.2f}<extra>%{fullData.name}</extra>',
        ))
    chart.update_layout(showlegend=True, hovermode='x unified')
    chart.update_xaxes(type='date')
    return chart


def layout(kalshi_configured=False):
    statuses=[dict(label=s.replace('_',' ').title(),value=s) for s in pnl.STATUSES]
    return html.Section([
        dcc.Store(id='pnl-token'),dcc.Store(id='pnl-revision'),dcc.Download(id='pnl-download'),
        dcc.Store(id='pnl-kalshi-revision'),
        dcc.Interval(id='pnl-kalshi-poll',interval=5000,max_intervals=0,disabled=not kalshi_configured),
        html.Section([
            html.H2('P&L History'),
            html.P('Record FanDuel bets and sync Kalshi to track balances, open stakes and trading P&L in USD.'),
            html.Div([field('Account',dcc.Dropdown(id='pnl-account',options=[dict(label='All accounts',value='__all__')],value='__all__',clearable=False)),
                      html.Button('Refresh history',id='pnl-refresh',n_clicks=0,className='export-button'),
                      html.Button('Sync Kalshi now',id='pnl-kalshi-sync',n_clicks=0,className='export-button',disabled=not kalshi_configured),
                      html.Button('Export manual ledger CSV',id='pnl-export',n_clicks=0,className='export-button')],className='pnl-toolbar'),
            html.P(id='pnl-kalshi-status',className='load-status',role='status'),
            html.P(id='pnl-status',className='load-status',role='status',**{'aria-live':'polite'}),
        ],className='panel pnl-heading'),
        html.Div(id='pnl-kpis',className='pnl-kpis'),html.P(id='pnl-empty',className='chart-note'),
        html.Section(dcc.Graph(id='pnl-balance-chart',figure=empty_figure('Loading recorded balances…').update_layout(
                                   title=dict(text='Recorded balance history',font=dict(size=15)),height=365),
                               config={'displaylogo':False}),className='panel'),
        html.P('Portfolio total is recorded cash plus the cost of open stakes. Hover over the chart to see cumulative P&L. '
               'The account filter applies to the cards and Bet History. Times use America/Indianapolis.',
               className='chart-note'),
        manual_entry.layout(statuses),
        html.Details([
            html.Summary('Settle or correct a recorded bet'),
            html.Div([
                field('Recorded bet',dcc.Dropdown(id='pnl-bet-select',options=[],placeholder='Choose a bet')),
                field('Outcome',dcc.Dropdown(id='pnl-settle-status',options=statuses,value='won',clearable=False)),
                html.Div(manual_entry.timestamp_field('Settlement Timestamp', 'pnl-correction'),
                         id='pnl-correction-timestamp',className='pnl-timestamp-field'),
                field('Actual gross return ($, optional)',dcc.Input(id='pnl-return',type='number',min=0,step=.01)),
                field('Settlement fees ($)',dcc.Input(id='pnl-fees',type='number',min=0,step=.01,value=0)),
            ],className='backtest-controls'),
            html.P('Saved settlements can be corrected. Previous versions remain in the local audit trail. '
                   'A correction replaces the recorded settlement rather than crediting a second payout.',className='chart-note'),
            html.Button('Save settlement',id='pnl-settle',n_clicks=0,className='apply-criteria-button'),
        ],className='panel pnl-form'),
        html.Details([
            html.Summary('Opening balances, deposits and withdrawals'),
            html.Div([
                field('Account name',dcc.Input(id='pnl-cash-account',type='text',value='FanDuel',maxLength=100)),
                field('Transaction',dcc.Dropdown(id='pnl-cash-kind',options=[dict(label=k.title(),value=k) for k in ['opening','deposit','withdrawal','adjustment']],value='opening',clearable=False)),
                field('Amount ($)',dcc.Input(id='pnl-cash-amount',type='number',step=.01)),
                field('Date/time (optional)',dcc.Input(id='pnl-cash-at',type='text',placeholder='YYYY-MM-DDTHH:MM; blank = now')),
                field('Notes',dcc.Input(id='pnl-cash-notes',type='text',maxLength=500)),
            ],className='backtest-controls'),
            html.P('Use positive amounts for opening balances, deposits and withdrawals. Adjustments may be positive or negative. '
                   'Each account can have one opening balance.',className='chart-note'),
            html.Button('Save cash transaction',id='pnl-cash-save',n_clicks=0,className='apply-criteria-button'),
        ],className='panel pnl-form'),
        bet_history.layout(statuses),
    ],id='pnl-page',className='pnl-page',style={'display':'none'})


def register(app,ledger,kalshi_sync,data_service,backtesting_service):
    manual_entry.register(app,data_service,backtesting_service)
    bet_history.register(app)
    app.clientside_callback("function(tab){return tab==='PNL'?{}:{display:'none'};}",
                            Output('pnl-page','style'),Input('sport','value'))

    app.clientside_callback("function(tab){return tab==='PNL'?-1:0;}",
                            Output('pnl-kalshi-poll','max_intervals'),Input('sport','value'))
    app.clientside_callback(f"function(account){{return account==='{pnl.KALSHI_API_ACCOUNT}';}}",
                            Output('pnl-export','disabled'),Input('pnl-account','value'))
    app.clientside_callback("function(status){return status==='open'?{display:'none'}:{};}",
                            Output('pnl-correction-timestamp','style'),Input('pnl-settle-status','value'))

    @scoped_callback(app,'pnl',Output('pnl-kalshi-status','children'),Output('pnl-kalshi-sync','disabled'),
                     Input('sport','value'),Input('pnl-kalshi-poll','n_intervals'),
                     Input('pnl-kalshi-sync','n_clicks'),State('pnl-kalshi-revision','data'),State('pnl-kalshi-status','children'))
    def pnl_kalshi_status(tab, tick, clicks, previous_revision, previous_message):
        if tab != 'PNL':
            raise PreventUpdate
        trigger = ctx.triggered_id
        if trigger == 'pnl-kalshi-sync' and clicks:
            kalshi_sync.request_sync()
        running, error = kalshi_sync.status()
        latest = ledger.kalshi_snapshots(latest_only=True)
        if not kalshi_sync.configured:
            message = 'Set KALSHI_API_KEY_ID and KALSHI_PRIVATE_KEY_PATH in .env to enable Kalshi sync.'
        elif running:
            message = 'Syncing Kalshi…'
        elif error:
            message = error
        else:
            message = 'Kalshi sync runs every 5 minutes while the dashboard is running.'
        revision = latest['confirmed_at'] if latest else None
        if latest:
            message += f" Last synced {local(latest['confirmed_at'])}."
            if latest['first_fill_at']:
                message += f" Kalshi fills are available from {local(latest['first_fill_at']).split(' ')[0]}."
            elif not latest['history_ready']:
                message += ' Historical activity is pending. Current balances use the most recent API snapshot.'
        if trigger in {'pnl-kalshi-poll','pnl-kalshi-sync'} and revision != previous_revision:
            # Poll updates invalidate the saved view, independently of its initial read.
            set_props('pnl-kalshi-revision', {'data':revision})
        return no_update if message == previous_message else message, not kalshi_sync.configured or running

    @scoped_callback(app,'pnl',Output('pnl-token','data'),Input('sport','value'),State('pnl-token','data'))
    def pnl_token(tab,previous):
        if tab!='PNL' or previous:raise PreventUpdate
        return uuid4().hex

    @app.callback(Output('pnl-revision','data'),Output('pnl-status','children'),Output('pnl-token','data',allow_duplicate=True),
                  Input('pnl-add','n_clicks'),Input('pnl-settle','n_clicks'),Input('pnl-cash-save','n_clicks'),
                  State('sport','value'),State('pnl-token','data'),
                  *[State(identity,'value') for identity in [
                      'pnl-bet-account','pnl-account-other','pnl-sport','pnl-market-type',
                      'pnl-selection','pnl-selection-other','pnl-description','pnl-market','pnl-market-other',
                      'pnl-stake','pnl-odds','pnl-add-status','pnl-add-return','pnl-add-fees','pnl-placement-fees',
                      'pnl-execution-time','pnl-settlement-time','pnl-bet-select','pnl-settle-status',
                      'pnl-correction-time','pnl-return','pnl-fees','pnl-cash-account','pnl-cash-kind',
                      'pnl-cash-amount','pnl-cash-at','pnl-cash-notes']],
                  *[State(f'pnl-{identity}-date','date') for identity in ('execution','settlement','correction')],
                  prevent_initial_call=True,
                  running=[(Output(identity,'disabled'),True,False) for identity in ['pnl-add','pnl-settle','pnl-cash-save']])
    def pnl_save(add, settle, cash, tab, token, account, platform_name, sport, market_type,
                 selection, selection_name, details, market, market_name, stake, american, status, gross,
                 fees, placement_fees, execution_time, settlement_time, bet_id, outcome, correction_time,
                 returned, fee, cash_account, cash_kind, amount, at, notes, execution_date,
                 settlement_date, correction_date):
        if tab!='PNL':raise PreventUpdate
        try:
            action=ctx.triggered_id
            if action=='pnl-add' and add:
                account = platform_name if account == manual_entry.OTHER else account
                selection = pnl.text(selection_name if selection == manual_entry.OTHER else selection,
                                     'Selection name', required=True, maximum=200)
                market = market_name if market == manual_entry.OTHER else market
                description = ' · '.join(filter(None, (selection, (details or '').strip())))
                placed = manual_entry.timestamp('Execution Timestamp', execution_date, execution_time)
                settled = manual_entry.timestamp('Settlement Timestamp', settlement_date, settlement_time) if status != 'open' else None
                operation = 'add'
                values = dict(record_type='bet', account=account, sport=sport, market_type=market_type,
                              selection=selection, description=description, market=market, stake=stake,
                              american_odds=american, placed_at=placed, status=status, settled_at=settled,
                              gross_return=gross if status != 'open' else None, fees=fees if status != 'open' else 0,
                              placement_fees=placement_fees)
            elif action=='pnl-settle' and settle:
                settled = manual_entry.timestamp('Settlement Timestamp', correction_date, correction_time) if outcome != 'open' else None
                operation = 'settle'
                values = dict(id=bet_id, status=outcome, settled_at=settled,
                              gross_return=returned if outcome != 'open' else None,
                              fees=fee if outcome != 'open' else 0)
            elif action=='pnl-cash-save' and cash:
                operation='add';values=dict(record_type=cash_kind,account=cash_account,amount=amount,placed_at=at,notes=notes)
            else:raise PreventUpdate
            result=ledger.write(operation,values,token+':'+action if token else token)
            return uuid4().hex,result['message'],uuid4().hex
        except (ValueError,sqlite3.Error) as exc:return no_update,str(exc),no_update

    @scoped_callback(app,'pnl',Output('pnl-account','options'),Output('pnl-bet-select','options'),Output('pnl-bet-account','options'),
                  Input('sport','value'),Input('pnl-revision','data'),Input('pnl-refresh','n_clicks'),
                  Input('pnl-kalshi-revision','data'))
    def pnl_options(tab,revision,refresh,kalshi_revision=None):
        if tab!='PNL':raise PreventUpdate
        records=ledger.records();accounts={r['account_key']:r['account'] for r in records}
        platforms=manual_entry.platforms(accounts.values())
        if ledger.kalshi_snapshots(latest_only=True):
            if 'kalshi' in accounts:
                accounts['kalshi'] = 'Kalshi (manual)'
            accounts[pnl.KALSHI_API_ACCOUNT] = 'Kalshi (API)'
        return [dict(label='All accounts',value='__all__'),*[dict(label=accounts[k],value=k) for k in sorted(accounts)]],[
            dict(label=f"{r['account']} · {r['description']} · {r['status']} · {dollars(r['stake'])} · {r['id'][:8]}",value=r['id']) for r in reversed(records) if r['record_type']=='bet'],platforms

    @app.callback(Output('pnl-revision','data',allow_duplicate=True), Output('pnl-bets-action-status','children'),
                  Input('pnl-bets-action','n_clicks'), State('pnl-bets-selection','data'), State('pnl-bets-view','value'),
                  State('pnl-account','value'), State('pnl-token','data'), State('sport','value'),
                  prevent_initial_call=True, running=[(Output('pnl-bets-busy','data'),True,False)])
    def pnl_update_portfolio(clicks, selection, view, account, token, tab):
        if tab != 'PNL' or not clicks:
            raise PreventUpdate
        selection = selection if isinstance(selection, dict) else {}
        if view not in {'included', 'excluded'} or selection.get('view') != view or selection.get('account') != account:
            return no_update, 'Select bets in the current view.'
        try:
            result = ledger.write('set_portfolio_exclusion', dict(ids=selection.get('ids'), account=account,
                                  excluded=view == 'included'), f'{token}:portfolio:{clicks}' if token else None)
        except (ValueError, sqlite3.Error) as exc:
            return no_update, str(exc)
        return uuid4().hex, result['message']

    @scoped_callback(app,'pnl',Output('pnl-kpis','children'),Output('pnl-balance-chart','figure'),Output('pnl-bet-data','data'),Output('pnl-empty','children'),
                  Input('sport','value'),Input('pnl-revision','data'),Input('pnl-account','value'),Input('pnl-refresh','n_clicks'),
                  Input('pnl-kalshi-revision','data'))
    def pnl_history(tab,revision,account,refresh,kalshi_revision=None):
        if tab!='PNL':raise PreventUpdate
        records = ledger.records()
        snapshots, backfill = ledger.kalshi_history()
        combined = pnl.history(records, '__all__', snapshots, backfill)
        result = combined if account == '__all__' else pnl.history(records, account, snapshots, backfill)
        entries = result['timeline']
        balance = balance_chart(combined['timeline'], snapshots[-1]['confirmed_at'] if snapshots else None)
        manual = 'MANUAL ' if result['kalshi_synced'] else ''
        profit = result['pnl']
        sign = '+' if profit > 0 else '-' if profit < 0 else ''
        total = html.Div([html.Small('TOTAL P&L'),
                          html.Strong(sign + dollars(abs(profit)) if entries else '—',
                                      **{'data-sign': signed_state(profit)}),
                          html.Small('Realized after fees')], className='kpi pnl-total-pnl')
        metrics=[('CURRENT PORTFOLIO TOTAL',dollars(result['bankroll'])),('RECORDED CASH',dollars(result['cash'])),
                 ('OPEN STAKES',dollars(result['open_stake'])),(manual+'SETTLED ROI',f"{result['roi']:.2%}" if result['roi'] is not None else '—'),
                 (manual+'WIN RATE',f"{result['win_rate']:.1%}" if result['win_rate'] is not None else '—')]
        kpis=[total, *[html.Div([html.Small(label),html.Strong(value if entries else '—')],className='kpi') for label,value in metrics]]
        bets = [bet_history.row(record) for record in reversed(result['bets'] + result['excluded_bets'])]
        if entries:
            empty = ''
        elif result['excluded_bets']:
            empty = 'No bets are currently included in this portfolio.'
        else:
            empty = 'No history recorded yet. Add an opening balance or record a bet.'
        return kpis,balance,bets,empty

    @app.callback(Output('pnl-download','data'),Input('pnl-export','n_clicks'),State('sport','value'),State('pnl-account','value'),prevent_initial_call=True)
    def pnl_export(export,tab,account):
        if tab!='PNL':raise PreventUpdate
        if ctx.triggered_id!='pnl-export' or not export or account==pnl.KALSHI_API_ACCOUNT:raise PreventUpdate
        records = [record for record in ledger.records() if account == '__all__' or record['account_key'] == account]
        return dcc.send_string(pnl.csv_text(records),'pnl_history.csv')

"""Arbitrage scan and stake calculator for the shared market-data game view."""

from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from dash import Input, Output, State, dash_table, dcc, html
from dash.exceptions import PreventUpdate

from app.components.presentation import table_cell, table_header
from sports_analytics.arbitrage import allocation, recent, scan
from sports_analytics.kalshi import parse_time
from sports_analytics.market_summary import route_mode
from sports_analytics.nfl_markets import SPORTSBOOKS


LOCAL_TIME = ZoneInfo('America/Indianapolis')


def layout():
    return html.Section([
        html.Div([
            html.Div([html.H3('Arbitrage opportunities'), html.P('Opposing full-game prices across two platforms.')]),
            html.Button('Rerun arbitrage scan', id='arbitrage-scan', n_clicks=0, className='apply-criteria-button'),
        ], className='arbitrage-toolbar'),
        dcc.Loading(html.P(id='arbitrage-status', className='load-status', role='status'), delay_show=350),
        dash_table.DataTable(id='arbitrage-table', columns=[dict(id=key, name=label) for key, label in (
            ('market', 'Market'), ('first', 'First leg'), ('second', 'Second leg'),
            ('roi', 'Est. return'), ('quotes', 'Quote status'))], data=[], row_selectable='single', selected_row_ids=[],
            sort_action='native', page_size=12, style_table={'overflowX': 'auto'},
            style_cell=table_cell(minWidth='110px', whiteSpace='normal', height='auto'), style_header=table_header(),
            style_data_conditional=[{'if': {'column_id': 'roi'}, 'textAlign': 'right', 'fontVariantNumeric': 'tabular-nums'}]),
        html.Div([
            html.Label('Capital available (USD)', htmlFor='arbitrage-capital'),
            dcc.Input(id='arbitrage-capital', type='number', value=100, min=.01, step=.01, debounce=True),
        ], className='field arbitrage-capital'),
        html.Div(id='arbitrage-allocation', role='status'),
        html.P('Returns apply if the game finishes and both bets fill at the listed prices. Cancellation and void rules can differ by venue. '
               'Check current prices and sportsbook limits before placing either leg. Polymarket amounts are shown at $1 per USDC.',
               className='ppp-comparison-note'),
    ], id='arbitrage-panel', className='panel arbitrage-panel')


def price_text(leg):
    price = float(leg['price'])
    return f'{price:+g}' if leg['provider'] in SPORTSBOOKS else f'{100*price:g}¢'


def timestamp(leg):
    return parse_time(leg['timestamp']).astimezone(LOCAL_TIME).strftime('%m/%d %I:%M:%S %p %Z')


def dollars(amount, *, signed=False):
    return ('+' if amount > 0 and signed else '−' if amount < 0 else '') + f'${abs(amount):,.2f}'


def plan(opportunity, capital):
    result = allocation(opportunity, capital)
    if result is None:
        return html.P('Enter a capital amount that covers both legs at the quoted prices and minimum sizes.', className='load-status')
    current = recent(opportunity['legs'], datetime.now(timezone.utc))
    if not current:
        status = 'Saved-price estimate. Rerun the scan and verify current prices before placing a bet.'
    elif result['profit'] <= 0:
        status = 'The available budget and quoted sizes leave no positive return after rounding and estimated fees.'
    else:
        status = 'Estimated stake plan at the quoted prices.'
    body = []
    for leg, position in zip(opportunity['legs'], result['legs']):
        quantity = position['quantity']
        amount = dollars(position['stake']) if quantity is None else f'{quantity:,} shares · {dollars(position["stake"])}'
        body.append(html.Tr([
            html.Th(leg['provider'], scope='row'),
            html.Td([html.Strong(leg['outcome']), html.Small(leg['label'])]),
            html.Td([price_text(leg), html.Small(timestamp(leg))]),
            html.Td(amount), html.Td(dollars(position['fees'])), html.Td(dollars(position['payout'])),
        ]))
    heading = ['Platform', 'Selection', 'Quote', 'Stake', 'Est. fee', 'Gross if this leg wins']
    table = html.Table([html.Thead(html.Tr([html.Th(label, scope='col') for label in heading])), html.Tbody(body)])
    totals = [('Capital used', dollars(result['spent'])), ('Capital left', dollars(result['unallocated'])),
              ('Lower of the two payouts', dollars(result['payout'])), ('Lower net return', dollars(result['profit'], signed=True))]
    return html.Div([
        html.P(status, className='load-status'),
        html.Div(table, className='arbitrage-plan-table', role='region', tabIndex=0, **{'aria-label':'Two-leg stake allocation'}),
        html.Dl([html.Div([html.Dt(label), html.Dd(value)]) for label, value in totals], className='arbitrage-totals'),
    ])


def register(app, quote_jobs):
    from app.shell.navigation import scoped_callback

    def selected_bundle(reference, selected, sport):
        if not reference or reference.get('mode') != 'arbitrage' or reference.get('sport') != sport:
            return None
        if str((reference.get('game') or {}).get('id')) != selected:
            return None
        return quote_jobs.resolve(reference)

    @scoped_callback(app, 'market-summary', Output('arbitrage-table', 'data'),
        Output('arbitrage-table', 'selected_row_ids'), Output('arbitrage-status', 'children'),
        Input('summary-quotes', 'data'), Input('summary-game', 'value'), Input('market-url', 'hash'),
        State('sport', 'value'), State('arbitrage-table', 'selected_row_ids'))
    def arbitrage_scan_view(reference, selected, location, sport, previous_selection):
        if route_mode(location) != 'arbitrage':
            raise PreventUpdate
        bundle = selected_bundle(reference, selected, sport)
        if not bundle:
            return [], [], 'Waiting for this matchup’s quotes.'
        opportunities, compared = scan(bundle)
        rows = []
        for item in opportunities:
            first, second = item['legs']
            def brief(leg):
                return f"{leg['provider']} · {leg['outcome']} · {price_text(leg)}"
            rows.append(dict(id=item['id'], market=item['market'], first=brief(first), second=brief(second),
                             roi=f"{item['roi']:.2%}", quotes='Recent' if item['recent'] else 'Saved prices'))
        if bundle.get('updating'):
            status = 'Checking source quotes. Results update as prices arrive.'
        elif opportunities:
            count = len(opportunities)
            status = f'{count} price pair{"s" if count != 1 else ""} with a positive estimated return. Select a row to size both legs.'
        elif compared:
            status = f'No positive return after estimated fees across {compared:,} compatible cross-platform price pairs.'
        else:
            status = 'No compatible opposite quotes with available prices and exchange depth. Pull a source or rerun the scan.'
        identities = {row['id'] for row in rows}
        selection = [identity for identity in previous_selection or [] if identity in identities]
        return rows, selection or [row['id'] for row in rows[:1]], status

    @app.callback(Output('arbitrage-allocation', 'children'), Input('arbitrage-table', 'selected_row_ids'),
        Input('arbitrage-capital', 'value'), Input('summary-quotes', 'data'),
        State('summary-game', 'value'), State('sport', 'value'), prevent_initial_call=True)
    def arbitrage_capital(selection, capital, reference, selected, sport):
        bundle = selected_bundle(reference, selected, sport)
        if not bundle or not selection:
            return None
        opportunities, _ = scan(bundle)
        opportunity = next((row for row in opportunities if row['id'] == selection[0]), None)
        return plan(opportunity, capital) if opportunity else None

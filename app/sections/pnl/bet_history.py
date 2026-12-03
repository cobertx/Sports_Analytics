"""Compact bet history with browser-side filters and receipt details."""

from datetime import datetime

from dash import ClientsideFunction, Input, Output, State, dcc, html

from app.components.controls import field
from sports_analytics import pnl


def layout(statuses):
    statuses = [dict(label='All results', value='all'), *statuses, dict(label='Sold', value='sold')]
    return html.Section([
        html.H3('Bet History', id='pnl-bets-heading'),
        dcc.Store(id='pnl-bet-data'),
        dcc.Store(id='pnl-bets-page', data=0),
        dcc.Store(id='pnl-bets-selection'),
        dcc.Store(id='pnl-bets-selection-event'),
        dcc.Store(id='pnl-bets-busy', data=False),
        html.Div([
            dcc.RadioItems(id='pnl-bets-view', options=[
                dict(label='Portfolio bets', value='included'), dict(label='Excluded bets', value='excluded')],
                value='included', inline=True, className='pnl-bets-views'),
            html.Div([
                html.Span('0 selected', id='pnl-bets-selection-count', role='status'),
                html.Button('Clear selection', id='pnl-bets-clear', type='button', n_clicks=0,
                            disabled=True, className='export-button'),
                html.Button('Exclude selected', id='pnl-bets-action', type='button', n_clicks=0,
                            disabled=True, className='export-button pnl-bets-action'),
            ], className='pnl-bets-selection-actions'),
        ], className='pnl-bets-membership'),
        html.P(id='pnl-bets-action-status', role='status', className='pnl-bets-action-status'),
        html.Div([
            field('Search bets', dcc.Input(id='pnl-bets-search', type='search',
                                          placeholder='Selection, market, or account')),
            field('Result', dcc.Dropdown(id='pnl-bets-status', options=statuses, value='all', clearable=False)),
            field('Sort by', dcc.Dropdown(id='pnl-bets-sort', options=[
                dict(label=label, value=value) for label, value in [
                    ('Newest first', 'newest'), ('Oldest first', 'oldest'), ('Highest net P&L', 'profit'),
                    ('Lowest net P&L', 'loss'), ('Largest stake', 'stake'), ('Largest return', 'return')]],
                value='newest', clearable=False)),
        ], className='pnl-bets-controls'),
        html.Div([
            html.Span(id='pnl-bets-count', role='status'),
            html.Div([
                html.Button('Previous', id='pnl-bets-prev', type='button', n_clicks=0, disabled=True,
                            className='export-button', **{'aria-label': 'Previous page of bets'}),
                html.Button('Next', id='pnl-bets-next', type='button', n_clicks=0, disabled=True,
                            className='export-button', **{'aria-label': 'Next page of bets'}),
            ], className='pnl-bets-page-buttons'),
        ], className='pnl-bets-pagination'),
        html.Table([
            html.Colgroup([html.Col(className='pnl-bet-col-'+name) for name in
                           ('select', 'date', 'ticket', 'result', 'stake', 'return', 'pnl')]),
            html.Thead(html.Tr([html.Th(label, scope='col', role='columnheader', className='pnl-bet-numeric' if index >= 4 else '')
                               for index, label in enumerate(('Select', 'Executed', 'Bet / selection', 'Result', 'Stake', 'Return', 'Net P&L'))],
                              role='row'), role='rowgroup'),
            html.Tbody(id='pnl-bets', role='rowgroup'),
        ], className='pnl-bets-grid', role='table', **{'aria-labelledby': 'pnl-bets-heading'}),
        html.P(id='pnl-bets-empty', className='chart-note'),
    ], className='panel pnl-table', **{'aria-labelledby': 'pnl-bets-heading'})


def row(record):
    executed = datetime.fromisoformat(record['placed_at']).astimezone(pnl.ZONE)
    settled = datetime.fromisoformat(record['settled_at']).astimezone(pnl.ZONE) if record.get('settled_at') else None
    placement_fees = record.get('placement_fees', 0)
    returned = record['gross_return']
    net = returned - record['stake'] - record['fees'] - placement_fees if returned is not None else -placement_fees or None
    if record.get('synced'):
        net = record['pnl']
    shown_return = (returned - record['stake']) if returned is not None and record['status'] == 'cashed_out' else returned
    return {
        **{key: record.get(key) for key in ('id', 'account', 'account_key', 'sport', 'description', 'market_type', 'market',
                                          'american_odds', 'status', 'notes', 'contracts', 'open_contracts', 'price_cents',
                                          'fill_count')},
        'synced': bool(record.get('synced')),
        'portfolio_excluded': bool(record.get('portfolio_excluded')),
        'execution_date': f'{executed:%b} {executed.day}, {executed:%Y}',
        'placed_at': record['placed_at'],
        'execution_time': executed.strftime('%Y-%m-%d %H:%M:%S %Z'),
        'settlement_time': settled.strftime('%Y-%m-%d %H:%M:%S %Z') if settled else None,
        'stake': record['stake'] / 100,
        'gross_return': returned / 100 if returned is not None else None,
        'return_amount': shown_return / 100 if shown_return is not None else None,
        'legs': (record.get('legs') or '').splitlines(),
        'placement_fees': placement_fees / 100,
        'fees': record['fees'] / 100,
        'pnl': net / 100 if net is not None else None,
    }


def register(app):
    app.clientside_callback(
        ClientsideFunction(namespace='pnl_bets', function_name='render'),
        Output('pnl-bets', 'children'), Output('pnl-bets-empty', 'children'), Output('pnl-bets-count', 'children'),
        Output('pnl-bets-page', 'data'), Output('pnl-bets-prev', 'disabled'), Output('pnl-bets-next', 'disabled'),
        Output('pnl-bets-selection', 'data'), Output('pnl-bets-selection-count', 'children'),
        Output('pnl-bets-action', 'children'), Output('pnl-bets-action', 'disabled'),
        Output('pnl-bets-clear', 'disabled'),
        Input('pnl-bet-data', 'data'), Input('pnl-bets-search', 'value'), Input('pnl-bets-status', 'value'),
        Input('pnl-bets-sort', 'value'), Input('pnl-bets-prev', 'n_clicks'), Input('pnl-bets-next', 'n_clicks'),
        Input('pnl-account', 'value'), Input('pnl-bets-view', 'value'), Input('pnl-bets-selection-event', 'data'),
        Input('pnl-bets-clear', 'n_clicks'), Input('pnl-bets-busy', 'data'),
        State('pnl-bets-page', 'data'), State('pnl-bets-selection', 'data'),
    )

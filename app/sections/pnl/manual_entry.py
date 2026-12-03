"""Manual bet controls backed by local team and player histories."""

import re
import sqlite3

from dash import Input, Output, State, dcc, html
from dash.exceptions import PreventUpdate

from app.components.controls import field
from sports_analytics import pnl
from sports_analytics.data import DataSourceError
from sports_analytics.history_freshness import active_season
from sports_analytics.nba_markets import NBA_TEAM_CODES
from sports_analytics.nfl_markets import NFL_TEAM_CODES
from sports_analytics.service import DataService


OTHER = '__other__'
PLATFORMS = ('FanDuel', 'Kalshi', 'DraftKings', 'BetMGM', 'Polymarket')
TEAMS = {'NBA': NBA_TEAM_CODES, 'NFL': NFL_TEAM_CODES}
GAME_MARKETS = ('Moneyline', 'Point Spread', 'Total Points', 'Team Total', 'Alternate Spread',
                'Alternate Total', 'Parlay', 'Same Game Parlay')
BASKETBALL_PROPS = ('Player Points', 'Rebounds', 'Assists', 'Three-Pointers Made', 'Steals', 'Blocks',
                    'Turnovers', 'Points + Rebounds', 'Points + Assists', 'Rebounds + Assists',
                    'Points + Rebounds + Assists', 'Double-Double', 'Triple-Double')
FOOTBALL_PROPS = ('Passing Yards', 'Passing Touchdowns', 'Passing Completions', 'Interceptions',
                 'Rushing Yards', 'Rushing Attempts', 'Receiving Yards', 'Receptions',
                 'Anytime Touchdown', 'First Touchdown', 'Last Touchdown', 'Longest Reception')


def options(values, other):
    return [*[dict(label=value, value=value) for value in values], dict(label=other, value=OTHER)]


def platforms(saved=()):
    names = {name.strip().casefold(): name for name in PLATFORMS}
    for name in saved:
        names.setdefault(name.strip().casefold(), name)
    return options(names.values(), 'Other platform')


def market_names(sport, kind):
    if kind == 'Game Outcome':
        return GAME_MARKETS
    if sport == 'NBA':
        return BASKETBALL_PROPS
    if sport in {'NFL', 'NCAAF'}:
        return FOOTBALL_PROPS
    return BASKETBALL_PROPS + FOOTBALL_PROPS


def selection_names(service, sport, kind):
    if kind == 'Game Outcome' and sport in TEAMS:
        return sorted(TEAMS[sport])
    if not isinstance(service, DataService) or sport not in {'NBA', 'NFL', 'NCAAF'}:
        return []
    entity_type = 'team' if kind == 'Game Outcome' else 'player'
    queries = service.saved_league_queries(sport, entity_type, active_season(sport))
    keys = [service.key(q) for q in reversed(queries)]
    if sport == 'NCAAF' and entity_type == 'team':
        keys = list(reversed(service.saved_college_team_keys()))
    names = set()
    for key in keys:
        dataset = service.read(key)
        names.update(dataset.frame['entity_name'].dropna().astype(str))
        if names and sport != 'NCAAF':
            break
    return sorted(names, key=str.casefold)


def timestamp(label, day, time):
    time = str(time or '').strip()
    if not day:
        if time:
            raise ValueError(f'Choose a date for the {label.lower()}.')
        return None
    if time and not re.fullmatch(r'\d{2}:\d{2}(?::\d{2})?(?:[+-]\d{2}:\d{2})?', time):
        raise ValueError(f'Use HH:MM or HH:MM:SS for the {label.lower()}.')
    return pnl.stamp(f'{day}T{time or "00:00"}', required=True)


def timestamp_field(label, prefix):
    return html.Div([
        field(label, dcc.DatePickerSingle(id=prefix+'-date', display_format='MMM D, YYYY',
                                         placeholder='Choose a date', clearable=True)),
        field('Local time', dcc.Input(id=prefix+'-time', type='text', placeholder='HH:MM', maxLength=14)),
    ], className='pnl-timestamp')


def layout(statuses):
    return html.Details([
        html.Summary('Manual Bet Entries'),
        html.Div([
            field('Account / platform', dcc.Dropdown(id='pnl-bet-account', options=platforms(),
                                                    value='FanDuel', clearable=False)),
            html.Div(field('Platform name', dcc.Input(id='pnl-account-other', type='text', maxLength=100)),
                     id='pnl-account-other-field', style={'display':'none'}),
            field('Sport', dcc.Dropdown(id='pnl-sport', options=['NBA', 'NFL', 'NCAAF', 'Other'],
                                        value='NBA', clearable=False)),
            field('Market Type', dcc.Dropdown(id='pnl-market-type', options=list(pnl.MARKET_TYPES),
                                              value='Game Outcome', clearable=False)),
            field('Bet / Selection', dcc.Dropdown(id='pnl-selection', options=options(sorted(TEAMS['NBA']), 'Enter a team name'),
                                                  placeholder='Search teams')),
            html.Div(field('Selection name', dcc.Input(id='pnl-selection-other', type='text', maxLength=200)),
                     id='pnl-selection-other-field', style={'display':'none'}),
            field('Market', dcc.Dropdown(id='pnl-market', options=options(GAME_MARKETS, 'Other market'),
                                         placeholder='Search markets')),
            html.Div(field('Market name', dcc.Input(id='pnl-market-other', type='text', maxLength=200)),
                     id='pnl-market-other-field', style={'display':'none'}),
            field('Bet details (optional)', dcc.Input(id='pnl-description', type='text',
                  placeholder='e.g. Over 24.5 or -3.5', maxLength=290)),
            field('Cash stake ($)', dcc.Input(id='pnl-stake', type='number', min=.01, step=.01)),
            field('American odds (optional)', dcc.Input(id='pnl-odds', type='number', step='any')),
            field('Status', dcc.Dropdown(id='pnl-add-status', options=statuses, value='open', clearable=False)),
            field('Placement / fill fees ($)', dcc.Input(id='pnl-placement-fees', type='number', min=0, step=.01, value=0)),
            timestamp_field('Execution Timestamp', 'pnl-execution'),
        ], className='backtest-controls'),
        html.Div([
            timestamp_field('Settlement Timestamp', 'pnl-settlement'),
            field('Actual gross return ($)', dcc.Input(id='pnl-add-return', type='number', min=0, step=.01)),
            field('Settlement fees ($)', dcc.Input(id='pnl-add-fees', type='number', min=0, step=.01, value=0)),
        ], id='pnl-settlement-fields', className='backtest-controls', style={'display':'none'}),
        html.P(id='pnl-return-default', className='chart-note', role='status'),
        html.P('For past bets, enter the dates and times from the bet slip. Blank dates and times use the current local time. '
               'A date without a time uses midnight. Enter an actual return to override the calculated amount.',
               className='chart-note'),
        html.Button('Save bet', id='pnl-add', n_clicks=0, className='apply-criteria-button'),
    ], className='panel pnl-form')


def register(app, service, backtesting_service):
    @app.callback(Output('pnl-selection','options'), Output('pnl-selection','value'),
                  Output('pnl-selection','placeholder'), Output('pnl-market','options'), Output('pnl-market','value'),
                  Input('pnl-sport','value'), Input('pnl-market-type','value'), State('sport','value'),
                  State('pnl-selection','value'), State('pnl-market','value'), prevent_initial_call=True)
    def pnl_entry_options(sport, kind, tab, previous, previous_market):
        if tab != 'PNL' or kind not in pnl.MARKET_TYPES:
            raise PreventUpdate
        noun = 'team' if kind == 'Game Outcome' else 'player'
        try:
            names = selection_names(service, sport, kind)
            if not names and sport == 'NCAAF' and kind == 'Player Props':
                frame = backtesting_service.player_inputs(sport)
                names = sorted(set(frame['entity_name'].dropna().astype(str)), key=str.casefold)
        except (DataSourceError, OSError, sqlite3.Error, KeyError):
            names = []
        markets = market_names(sport, kind)
        return (options(names, f'Enter a {noun} name'), previous if previous in names or previous == OTHER else None,
                f'Search {noun}s' if names else f'Enter a {noun} name',
                options(markets, 'Other market'), previous_market if previous_market in markets or previous_market == OTHER else None)

    for identity, source in (('account','pnl-bet-account'), ('selection','pnl-selection'), ('market','pnl-market')):
        app.clientside_callback("function(value){return value==='__other__'?{}:{display:'none'};}",
                                Output(f'pnl-{identity}-other-field','style'),Input(source,'value'))
    app.clientside_callback("function(status){return status==='open'?{display:'none'}:{};}",
                            Output('pnl-settlement-fields','style'),Input('pnl-add-status','value'))

    @app.callback(Output('pnl-add-return','placeholder'), Output('pnl-return-default','children'),
                  Input('pnl-stake','value'), Input('pnl-odds','value'), Input('pnl-add-status','value'),
                  prevent_initial_call=True)
    def pnl_default_return(stake, american, status):
        try:
            cents = pnl.money(stake)
            if cents <= 0:
                raise ValueError()
            gross, _ = pnl.settlement(cents, american, 'won' if status == 'open' else status)
        except ValueError:
            return 'Enter actual return', ''
        amount = f'{gross / 100:.2f}'
        label = 'Potential gross return if won' if status == 'open' else 'Default gross return'
        return amount, f'{label} ${gross / 100:,.2f}'

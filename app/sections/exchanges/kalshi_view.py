"""Kalshi game cards and exchange quotes, kept separate from sportsbook prices."""
from app.components.presentation import table_cell, table_header, signed_state
import re
import hashlib
from collections import OrderedDict
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlparse
from dash import dash_table, dcc, html
from dash.dash_table.Format import Format, Scheme, Symbol

from sports_analytics.kalshi import CATEGORIES, DOCS, NBA_TABS, KalshiService, category, in_category, ticker
from sports_analytics.game_information import ADDITIONAL_INFORMATION
from sports_analytics.display_time import format_eastern
from app.sections.markets.market_view import logo_badge, market_provider_heading, NBA_LOGO_FILES, NFL_LOGO_FILES, NCAAF_LOGO_FILES
from app.shell.loading import market_loading
from sports_analytics.nba_markets import NBA_TEAM_CODES
from sports_analytics.nfl_markets import NFL_TEAM_CODES
from app.sections.markets.mispricing import chart_criteria_controls, quick_controls
from sports_analytics.kalshi_analysis import FILTER, implied, adapter
from app.sections.markets import prop_probability, quick_methods, quick_visibility
from app.sections.markets.market_view import probability_text
from models.Game_Outcome.PPP.PPP import fair_american_odds
from app.sections.markets.lazy_markets import markets as lazy_markets
from app.sections.market_structure.market_structure_link import line_actions
from sports_analytics.kalshi_labels import selection, selection_rows, player_market, player_stat
from sports_analytics.kalshi_analysis import player_subject
from . import kalshi_slip

DEFAULT_QUOTE_UPDATE_SECONDS = {'Kalshi': 30, 'Polymarket': 5}

MULTIWORD_MASCOTS = {'Crimson Tide', 'Sun Devils', 'Red Wolves', 'Black Knights', 'Golden Bears',
    'Blue Devils', 'Yellow Jackets', 'Fighting Illini', "Ragin' Cajuns", 'Golden Gophers',
    'Wolf Pack', 'Tar Heels', 'Mean Green', 'Fighting Irish', 'Nittany Lions', 'Scarlet Knights',
    'Horned Frogs', 'Red Raiders', 'Green Wave', 'Golden Hurricane', 'Demon Deacons', 'Trail Blazers'}


def normalize_team(value):
    return re.sub(r'[^a-z0-9]','',value.casefold())


@lru_cache(maxsize=3)
def team_aliases(sport):
    """Index static logo aliases once, retaining every ambiguous match."""
    files = {'NBA': NBA_LOGO_FILES, 'NFL': NFL_LOGO_FILES, 'NCAAF': NCAAF_LOGO_FILES}.get(sport, {})
    codes = {'NBA': NBA_TEAM_CODES, 'NFL': NFL_TEAM_CODES}.get(sport, {})
    aliases_by_name={}
    for canonical in sorted({Path(filename).stem for filename in files.values()}):
        mascot = next((value for value in MULTIWORD_MASCOTS if canonical.endswith(' '+value)), canonical.split()[-1])
        city = canonical[:-(len(mascot)+1)]
        code = codes.get(canonical, '')
        aliases = {canonical, code, city, mascot, f'{code} {mascot}',
                   f'{"".join(word[0] for word in city.split())} {mascot}',city.replace(' State',' St')} - {''}
        for alias in {normalize_team(alias) for alias in aliases}:
            aliases_by_name.setdefault(alias,[]).append((canonical,code))
    return aliases_by_name


@lru_cache(maxsize=256)
def team_identity(name, sport):
    """Resolve exact local name/code aliases, leaving ambiguous cities unbranded."""
    matches=team_aliases(sport).get(normalize_team(name),[])
    if len(matches) == 1:
        canonical, code = matches[0]
        return dict(name=canonical, abbreviation=code or ''.join(word[0] for word in canonical.split())[:4])
    return dict(name=name, abbreviation=''.join(word[0] for word in name.split())[:4].upper())


def matchup(game):
    fallback = None
    files = {'NBA': NBA_LOGO_FILES, 'NFL': NFL_LOGO_FILES, 'NCAAF': NCAAF_LOGO_FILES}.get(game['sport'], {})
    explicit = {t.get('ordering'):t for t in game.get('teams',[]) if isinstance(t,dict)}
    if {'away','home'} <= explicit.keys():
        teams=[]
        for side in ['away','home']:
            original=explicit[side]
            alias,name=original.get('alias') or '',original.get('name') or ''
            candidates=[alias,alias+' '+name,original.get('abbreviation') or '']
            if name.casefold() in files or game['sport']!='NCAAF':candidates.append(name)
            resolved=[team_identity(value.strip(),game['sport']) for value in candidates if value.strip()]
            team=next((t for t in resolved if t['name'].casefold() in files),
                      dict(name=alias or name,abbreviation=(original.get('abbreviation') or side).upper()))
            teams.append({**team,'logo_url':original.get('logo')})
        return teams,['Away','Home']
    for title in dict.fromkeys([game.get('matchup_title'), game.get('title')]):
        if not title: continue
        parts = re.split(r'\s+(at|@|vs\.?|versus)\s+', title, maxsplit=1, flags=re.I)
        if len(parts) != 3: continue
        teams = [team_identity(value.strip(), game['sport']) for value in (parts[0], parts[2])]
        labels = ['Away', 'Home'] if parts[1].lower() in {'at', '@'} else ['Matchup', 'Matchup']
        result = teams, labels
        if all(team['name'].casefold() in files for team in teams):
            return result
        fallback = fallback or result
    return fallback


def team_badge(team, sport):
    badge=logo_badge(team['name'],team['abbreviation'],sport)
    url=team.get('logo_url') or ''
    parsed=urlparse(url)
    if badge.className=='team-badge' and parsed.scheme=='https' and parsed.hostname in {
            'polymarket-upload.s3.us-east-2.amazonaws.com','images.polymarket.com'}:
        return html.Span(html.Img(src=url,alt=team['name']+' logo',className='team-logo'),className='team-badge team-badge-logo')
    return badge


def route(value):
    match = re.fullmatch(r'#(nba|nfl|ncaaf)-kalshi-(market|game-(.+))', value or '')
    if not match: return None
    sport = match[1].upper()
    identity = match[3]
    if identity and (not ticker(identity) or not identity.startswith(f'KX{sport}GAME-')): return None
    return sport, identity


def href(sport, game_id=None):
    return f'#{sport.lower()}-kalshi-' + ('game-' + game_id if game_id else 'market')


def field(label, control):
    return html.Div([html.Label(label, htmlFor=control.id), control], className='field')


def layout(provider='Kalshi'):
    from app.sections.information.game_information_view import layout as information_layout
    prefix = provider.lower()
    polymarket = provider == 'Polymarket'
    default_frequency = DEFAULT_QUOTE_UPDATE_SECONDS[provider]
    sides = ('Outcome 1', 'Outcome 2') if polymarket else ('Yes', 'No')
    cents = Format(precision=2, scheme=Scheme.fixed, symbol=Symbol.yes, symbol_suffix='¢', symbol_prefix='')
    count = Format(precision=2, scheme=Scheme.fixed, group=True)
    columns = [dict(name='Event / market', id='event_title'), dict(name='Contract', id='title'),
               dict(name=sides[0], id='yes_label'), dict(name=sides[1], id='no_label')]
    columns += [dict(name=name, id=key, type='numeric', format=cents) for name, key in
                [(sides[0]+' bid', 'yes_bid'), (sides[0]+' ask', 'yes_ask'), (sides[1]+' bid', 'no_bid'),
                 (sides[1]+' ask', 'no_ask'), ('Last '+sides[0]+' trade', 'last_price')]]
    columns += [dict(name=name, id=key, type='numeric', format=count) for name, key in
                [('Volume (USD)' if polymarket else 'Contracts traded', 'volume'), ('24h volume', 'volume_24h'), ('Open interest', 'open_interest')]
                if not polymarket or key!='open_interest']
    columns += [dict(name='Status', id='status'), dict(name='Market ID' if polymarket else 'Ticker', id='ticker'), dict(name='Quote fetched (UTC)', id='quote_fetched_at')]
    percent=Format(precision=2,scheme=Scheme.percentage)
    columns[4:4]=[dict(name=heading+' '+label,id=side+'_'+key,type='numeric',format=percent)
                  for side,heading in zip(('yes','no'),sides) for label,key in [('market implied','implied'),
                      ('calculated probability','probability'),('edge','edge')]]
    return html.Section([
        dcc.Store(id=f'{prefix}-games'), dcc.Store(id=f'{prefix}-context'), dcc.Store(id=f'{prefix}-quotes'),
        dcc.Store(id=f'{prefix}-rules-signature'),
        *([dcc.Store(id='kalshi-models'),dcc.Store(id='kalshi-applied-criteria'),
           dcc.Store(id='kalshi-filter-quotes'), dcc.Store(id='kalshi-quick-request'),dcc.Store(id='kalshi-quick-scan'),
           dcc.Store(id='kalshi-quick-state'),dcc.Store(id='kalshi-game-archive'),
           dcc.Store(id='kalshi-opened-archive')] if not polymarket else []),
        *([dcc.Store(id='polymarket-distribution-state'),dcc.Store(id='polymarket-models'),
           dcc.Store(id='polymarket-quick-request'),dcc.Store(id='polymarket-quick-completed'),
           dcc.Interval(id='polymarket-model-poll',interval=750,disabled=True)] if polymarket else []),
        dcc.Interval(id=f'{prefix}-list-timer', interval=60000, disabled=True),
        dcc.Interval(id=f'{prefix}-quote-timer', interval=1000*default_frequency, disabled=True),
        dcc.Store(id=f'{prefix}-cache-state'),dcc.Interval(id=f'{prefix}-cache-poll',interval=1500,disabled=True),
        market_provider_heading(provider, 'https://polymarket.com/sports' if polymarket else 'https://kalshi.com/sports'),
        html.Div([
            html.Div([field('Game window', dcc.Dropdown(id=f'{prefix}-days', options=[dict(label='Today / next 24 hours', value=1),
                dict(label='Next 7 days', value=7), dict(label='Next 14 days', value=14)], value=7, clearable=False)),
                html.Button('Refresh games', id=f'{prefix}-list-refresh', n_clicks=0, className='export-button')], className='market-controls'),
            dcc.Loading(html.Div(id=f'{prefix}-list-status', role='status', className='load-status'),
                        color='#57dbc4',delay_show=500,overlay_style={'visibility':'visible'}),
            html.Div(id=f'{prefix}-game-cards'),
        ], id=f'{prefix}-list'),
        html.Section([
            html.Div([html.A(f'← Back to {provider} games', id=f'{prefix}-back', className='back-to-games'),
                html.Button('Pull Live Markets / Save snapshot', id=f'{prefix}-pull', n_clicks=0, className='pull-markets-button')
                if polymarket else html.Div([
                    html.Button('Refresh & save tab',id='kalshi-pull',n_clicks=0,className='export-button'),
                    html.Button('Pull all markets',id='kalshi-game-pull',n_clicks=0,className='pull-markets-button')
                ],className='kalshi-pull-actions')],
                className='detail-page-actions'),
            html.Div(id='kalshi-game-pull-status',role='status',className='load-status') if not polymarket else None,
            html.Div(id=f'{prefix}-game-header'),
            html.Div(id='kalshi-game-conditions',className='market-game-conditions') if not polymarket else None,
            html.Div([
                field('View', dcc.Dropdown(id=f'{prefix}-snapshot', options=[dict(label='Live quotes', value='live')], value='live', clearable=False)),
                field('Quote updates', dcc.Dropdown(id=f'{prefix}-frequency', options=[dict(label='Every 2 seconds', value=2),
                    dict(label='Every 5 seconds', value=5), dict(label='Every 10 seconds', value=10),
                    dict(label='Every 30 seconds', value=30), dict(label='Paused', value=0)],
                    value=default_frequency, clearable=False)),
            ], className='kalshi-detail-controls'),
            html.Div(id='kalshi-snapshot-status',className='snapshot-description',role='status') if not polymarket else None,
            html.Div([
                field('Game Outcome Forecast Method',dcc.Dropdown(id='polymarket-game-method',value='PPP',clearable=False,
                    options=quick_methods.game_options())),
                field('Player Forecast Method',dcc.Dropdown(id='polymarket-player-method',value='WHP',clearable=False,
                    options=quick_methods.player_options(detailed=True))),
            ],className='forecast-methods') if polymarket else None,
            html.Details([html.Summary('Mispricing Filter'),chart_criteria_controls(prefix),
                          quick_controls(prefix,f'{prefix}-quick-results')],
                         className='panel market-criteria') if polymarket else None,
            dcc.Tabs(id=f'{prefix}-category', value='Game Lines', children=[], mobile_breakpoint=0, className='market-category-tabs'),
            filter_panel() if not polymarket else None,
            information_layout('kalshi-') if not polymarket else None,
            html.Div([
                html.Div([
                    html.Div(id=f'{prefix}-quote-status',className='load-status exchange-update-line',role='status'),
                    html.Div(id=f'{prefix}-model-status',className='forecast-history exchange-update-line',role='status'),
                ],className='exchange-update-status'),
                market_loading('Loading the selected markets…', id=f'{prefix}-sections-transition'),
                html.Div(id=f'{prefix}-market-sections'),
                html.Details([html.Summary('Detailed quote table & CSV export'),
                  dash_table.DataTable(id=f'{prefix}-table', columns=columns, data=[], page_size=20, sort_action='native',
                    filter_action='native', export_format='csv', tooltip_duration=None,
                    style_table={'overflowX': 'auto'},
                    style_cell=table_cell(minWidth='95px', maxWidth='290px', whiteSpace='normal', height='auto'),
                    style_header=table_header())],
                    id=f'{prefix}-detail-table',open=False,className='panel kalshi-detail-table'),
                html.Details([html.Summary('Contract rules, payout & settlement'), html.Div(id=f'{prefix}-rules')],
                             id=f'{prefix}-rules-panel',open=False,className='panel kalshi-rules'),
                html.Div(id=f'{prefix}-game-distributions'),
            ], id=f'{prefix}-quote-content'),
            prop_probability.outlet(prefix),
        ], id=f'{prefix}-detail', style={'display': 'none'}, className='sportsbook-view kalshi-sportsbook'),
        kalshi_slip.layout() if not polymarket else None,
        html.Details([html.Summary('API connection & update speed'),
            html.P([f'This page uses {provider}’s ', html.A('public market-data REST API',
                href='https://docs.polymarket.com/market-data/discover-markets' if polymarket else DOCS, target='_blank', rel='noopener noreferrer'),
                f'. No {provider} account, key or The Odds API credits are used to read these endpoints. '
                f'Live quotes refresh every {default_frequency} seconds by default. You can choose a different interval, '
                'pause updates or save a snapshot. Polling stops when you leave the market page or view a saved snapshot.']),
            html.P(['Polymarket discovery uses Gamma; quotes use public batched CLOB order books. '
                    'Gamma reference probabilities are not substituted for missing order-book prices. For streaming data, see ',
                    html.A('real-time data',href='https://docs.polymarket.com/market-data/realtime-data',target='_blank',rel='noopener noreferrer')]) if polymarket else
            html.P(['For streaming ticker/order-book updates, Kalshi requires a signed WebSocket handshake: '
                'a Kalshi API key ID and an RSA private key kept on the server. See ',
                html.A('WebSocket setup', href='https://docs.kalshi.com/getting_started/quick_start_websockets',
                       target='_blank', rel='noopener noreferrer'), '. Public polling works immediately without that setup.']),
            html.P(f'Only provider-linked game events are grouped together. Markets absent from {provider} are not synthesized. '
                   f'{provider} contract rules may differ from sportsbook settlement rules. Saved snapshots include full rules in JSON/CSV.')
        ], className='panel kalshi-api-info'),
    ], id=f'{prefix}-page', style={'display': 'none'}, className='kalshi-page')


def cards(catalog, provider='Kalshi', game_href=href, *, saved=None):
    groups = {}
    for game in catalog.get('games', []):
        day = format_eastern(game['start']).split(' ')[0] if game.get('start') else 'Start time unavailable'
        groups.setdefault(day, []).append(game)
    content = []
    for day, games in groups.items():
        content.append(html.H3(day, className='game-date-heading'))
        content.append(html.Div([game_card(game,provider,game_href,saved=(saved or {}).get(game['id'])) for game in games], className='game-grid'))
    return content or html.P(f'No open {provider} game events in this window. Try 14 days or refresh the list.', className='saved-market-empty')


def game_card(game, provider='Kalshi', game_href=href, *, saved=None):
    teams = matchup(game)
    rows = []
    if teams:
        for index, (team, label) in enumerate(zip(*teams)):
            if index: rows.append(html.Div('@' if label=='Home' else 'vs', className='game-at'))
            rows.append(html.Div([team_badge(team,game['sport']),
                html.Div([html.Strong(team['name']), html.Small(label)])], className='game-team'))
    else:
        rows.append(html.H3(game['title']))
    return html.Article([
        html.A(href=game_href(game['sport'],game['id']),className='game-card-hit',
               **{'aria-label':f"View {provider} markets for {game['title']}"}),
        html.Div([html.Span(game['sport']+' · '+provider.upper(),className='game-sport'),
                  html.Span(format_eastern(game['start']) if game.get('start') else 'Start time unavailable',
                            className='game-time')],className='game-card-heading'),
        *rows,
        html.Small(game.get('venue'),className='kalshi-venue') if game.get('venue') else None,
        html.Div([html.Small(f"{len(game['events'])} linked event groups"),
                  html.A('View markets →' if provider=='Kalshi' else 'View / Pull markets →',
                         href=game_href(game['sport'],game['id']))],className='game-card-footer'),
        html.Div([
            html.Small(saved or 'No game snapshot yet',id=dict(type='kalshi-card-status',game=game['id']),role='status'),
            html.Button('Pull all markets',id=dict(type='kalshi-card-pull',game=game['id']),n_clicks=0,
                        className='pull-markets-button',**{'aria-label':'Pull all markets for '+game['title']})
        ],className='game-card-footer kalshi-card-actions') if provider=='Kalshi' else None,
    ],className='panel game-card kalshi-game-card')


def game_header(game, provider='Kalshi', event_url=None):
    if not game: return html.P(f'Choose a game from the {provider} list, or refresh the games to resolve this link.')
    teams = matchup(game)
    def team(item):
        return html.Div([team_badge(item,game['sport']),
            html.Strong(item['abbreviation']),html.Small(item['name'])],className='matchup-team')
    banner = html.Div([team(teams[0][0]), html.Div([
        html.Strong(format_eastern(game['start']) if game.get('start') else 'Scheduled start unavailable'),
        html.Small(game['sport']+' · '+provider),
        html.Small(game['venue']) if game.get('venue') else None],className='matchup-start'),team(teams[0][1])],className='matchup-banner') if teams else html.H2(game['title'])
    return html.Div([banner,
        html.A(f'Open this game on {provider} ↗', href=event_url or KalshiService.url(game['id']), target='_blank', rel='noopener noreferrer', className='market-link')],
        className='kalshi-matchup-header')


def categories(game):
    available = {category(game['sport'], t) for t in game['events']} if game else set()
    tabs=[]
    for value in CATEGORIES:
        if value not in available:continue
        tabs.append(value)
        if value=='Player Props' and game['sport']=='NBA':
            tabs.extend(tab for tab in NBA_TABS if any(in_category('NBA',t,tab) for t in game['events']))
    if game:
        tabs.append(FILTER)
        if game.get('sport') in {'NFL','NBA'}:tabs.append(ADDITIONAL_INFORMATION)
    return tabs


def filter_panel():
    return html.Section([
        html.H2(FILTER),html.H3('Apply Criteria'),
        html.P('Choose the methods and thresholds used to highlight selections in the market tabs.',className='ppp-comparison-note'),
        html.Div([
            html.Div([
                field('Game Outcome Forecast Method',dcc.Dropdown(id='kalshi-game-method',value='PPP',
                    clearable=False,options=quick_methods.game_options())),
                html.P(id='kalshi-game-forecast-history',className='forecast-history',role='status'),
            ],className='forecast-method-control'),
            html.Div([
                field('Player Forecast Method',dcc.Dropdown(id='kalshi-player-method',value='WHP',
                    clearable=False,options=quick_methods.player_options(detailed=True))),
                html.P(id='kalshi-player-forecast-history',className='forecast-history',role='status'),
            ],className='forecast-method-control'),
        ],className='forecast-methods'),
        html.Div([
            field('Estimated Probability (%)',dcc.Input(id='kalshi-probability-threshold',type='number',value=75,min=0,max=100,step='any')),
            field('Edge (percentage points)',dcc.Input(id='kalshi-edge-threshold',type='number',value=5,min=-100,max=100,step='any')),
            html.Button('Apply Criteria',id='kalshi-apply-criteria',n_clicks=0,className='apply-criteria-button'),
        ],className='criteria-controls'),
        quick_visibility.slot('kalshi','kalshi-criteria-status',class_name='criteria-status',role='status'),
        dcc.Loading(quick_visibility.slot('kalshi','kalshi-filter-results'),delay_show=500,
                    overlay_style={'visibility':'visible'},color='#57dbc4'),
        quick_controls('kalshi', 'kalshi-quick-results'),
    ],id='kalshi-filter-panel',className='panel market-criteria')


def market_groups(snapshot):
    groups = OrderedDict()
    for row in (snapshot or {}).get('rows', []):
        event=row['event_ticker']
        sport=(snapshot or {}).get('sport','')
        if not row.get('sports_market_type') and player_market(row,sport):
            name=player_subject(row)
            if name:event+='-PLAYER-'+hashlib.sha256(name.casefold().encode()).hexdigest()[:16]
        groups.setdefault(event, []).append(row)
    return groups


def market_rows(rows):
    if any(row.get('line') is not None for row in rows):
        return sorted(rows,key=lambda row:(row.get('line') is None,row.get('line') or 0,row['ticker']))
    return rows


def odds_text(probability):
    value=fair_american_odds(probability)
    if value is not None:return f'{value:+.0f}'
    return '+∞' if probability==0 else '−∞' if probability==1 else '—'


def prop_outcome(row, sport, side, snapshot=None, provider='Kalshi'):
    from sports_analytics.market_summary import comparison,polymarket_target
    target=polymarket_target(snapshot,row) if provider=='Polymarket' else adapter(row,sport,())
    if not target or not target[0]['market_key'].startswith('player_'):
        return None
    return comparison(*target, side, provider, sport, ())


def prop_lines(rows, sport):
    for row in rows:
        if not player_market(row, sport):
            continue
        for side in ('yes', 'no'):
            outcome = prop_outcome(row, sport, side)
            if outcome:
                yield dict(comparison=outcome, provider='Kalshi', method=row.get('model_method'),
                           probability=row.get(side+'_probability'), implied=implied(row, side))


def prop_chart_key(row,snapshot,provider,side):
    if not snapshot or (provider=='Kalshi' and not player_market(row,snapshot['sport'])):
        return None
    return prop_probability.player_line(prop_outcome(row,snapshot['sport'],side,snapshot,provider))


def prop_chart_context(snapshot):
    return dict(context=[snapshot['sport'],snapshot['game_id'],snapshot.get('category')],
                snapshot=(snapshot.get('view_scope') or [None])[0])


def comparison_rows(row,snapshot=None,provider='Kalshi'):
    polymarket=provider=='Polymarket'
    formatter=selection
    if polymarket:
        from sports_analytics.polymarket_labels import selection as formatter
    result=[]
    for side in ((row['_display_side'],) if '_display_side' in row else ('yes','no')):
        probability=row.get(side+'_probability');market=implied(row,side)
        edge=probability-market if probability is not None and market is not None else None
        label=row.get(side+'_label') or side.title()
        display=row.get('_display_label') or formatter(row,side,snapshot)[0]
        price=(kalshi_slip.price(snapshot,row,side,display,odds_text(market))
               if not polymarket and kalshi_slip.available(snapshot,row,market) else
               html.Span(odds_text(market),className='market-price kalshi-price',
                         title='American odds equivalent of this outcome’s quoted buying price / payout, before fees.'))
        action={}
        if key:=prop_chart_key(row,snapshot,provider,side):
            display,action=prop_probability.row_action(display,key,provider.lower(),**prop_chart_context(snapshot))
        result.append(html.Div([
            html.Div([html.Span(display,className='market-selection'),
                      html.Small('Previously loaded quote · '+str(row.get('quote_fetched_at') or 'timestamp unavailable'),
                                 className='kalshi-outcome-labels') if row.get('quote_stale') else None,
                      *line_actions(snapshot or {},row,provider,side,grouped=row.get('category')=='Game Lines')],
                     title=f"{row['title']} · {side.title()}: {label} · {row['ticker']} · Payout/notional ${row['notional']:g} · {row['status']}"),
            price,
            html.Span(probability_text(market),className='market-probability'),
            html.Span(probability_text(probability),className='market-probability model-probability',title=row.get('model_method','')+': '+row.get('model_detail','Estimate unavailable')),
            html.Span(odds_text(probability),className='market-probability model-fair-odds'),
            html.Span(f'{100*edge:+.2f} pp' if edge is not None else '—',className='market-edge',**{'data-sign':signed_state(edge)}),
        ],**({'id':dict(type='kalshi-comparison-row',sport=snapshot['sport'],game=snapshot['game_id'],ticker=row['ticker'],side=side)}
             if not polymarket and snapshot else {}),
            className='market-outcome market-line-comparison'+
            (' market-criteria-match' if row.get(side+'_match') else ''),
            key=row['ticker']+'-'+side,**action))
    return result


def market_body(rows,snapshot,provider,count):
    return html.Div([html.Div(comparison_rows(row,snapshot,provider),className='kalshi-contract',key=row['ticker']+'-'+row.get('_display_side','both'))
                     for row in rows[:count]],className='market-outcomes')


def market_sections(snapshot, provider='Kalshi', *,lazy=True,view_id=None):
    """Sportsbook-style market ladders, retaining the exchange's binary quotes."""
    groups = market_groups(snapshot)
    polymarket = provider=='Polymarket'
    if not groups:
        return html.P('Quotes could not be loaded. Use the existing refresh or snapshot controls to retry.' if snapshot.get('error') else
                      'No contracts are available in this category.',className='saved-market-empty',role='status')

    def outcome(row):
        return html.Div(comparison_rows(row,snapshot,provider),className='kalshi-contract',key=row['ticker']+'-'+row.get('_display_side','both'))

    sections = []
    view=(view_id or lazy_markets.view()) if lazy else None
    names = {'GAME':'Game winner', 'SPREAD':'Alternate spreads', 'TOTAL':'Total points', 'TEAMTOTAL':'Team totals'}
    for index,(event,rows) in enumerate(groups.items()):
        family = event.split('-',1)[0].removeprefix('KX'+snapshot['sport'])
        title = rows[0].get('section') or names.get(family) or (rows[0]['event_title'] or rows[0]['title']).replace(':',' -',1)
        if not polymarket and player_market(rows[0],snapshot['sport']):
            name=player_subject(rows[0])
            if name:
                stat=rows[0].get('event_title','').split(':',1)
                stat=stat[1].strip() if len(stat)==2 else player_stat(rows[0],snapshot['sport']) or family.removesuffix('PROT')
                title=name+' - '+stat+(' (Protected)' if family.endswith('PROT') else '')
        if polymarket:
            from sports_analytics.polymarket_labels import section_title
            title=section_title(title)
        rows = selection_rows(rows,snapshot,provider)
        chart_key=next((key for row in rows if (key:=prop_chart_key(row,snapshot,provider,row.get('_display_side','yes')))),None)
        # Stable keys and unchanged open props preserve native accordion state
        # while live quote values update, including the nested "Show more" list.
        sections.append(html.Details([
            html.Summary([html.Strong(title),html.Span('⌄',className='market-chevron',**{'aria-hidden':'true'})],
                         **prop_probability.block_action(chart_key,provider.lower(),**prop_chart_context(snapshot))),
            html.Div([
                html.Div([html.Span(label) for label in
                    ['Selection','Market odds','Market implied probability','Calculated probability','Model fair odds','Edge']],
                    className='market-comparison-heading market-line-comparison'),
                lazy_markets.panel(view,index,lambda count,rows=rows:market_body(rows,snapshot,provider,count),
                    len(rows),initial=index<2,text_more=not polymarket) if lazy and (len(rows)>6 or index>=2) else html.Div([outcome(row) for row in rows[:6]],className='market-outcomes'),
                html.Details([html.Summary('Show more'),html.Div([outcome(row) for row in rows[6:]])],
                    className='more-market-lines',open=False) if not lazy and len(rows)>6 else None,
            ],className='kalshi-market-lines'),
        ],id='kalshi-section-'+event,key=event,open=index<2,className='sportsbook-market kalshi-market',
            **{'data-market-scope':'|'.join([provider,snapshot['sport'],snapshot['game_id'],snapshot['category'],
                                           str((snapshot.get('view_scope') or ['live'])[0])])}))
    return sections


def table(snapshot, include_rules=True, provider='Kalshi', *, build_rows=True, build_tooltips=None):
    rows, tips, rules = [], [], []
    if build_tooltips is None: build_tooltips=include_rules
    for original in (snapshot or {}).get('rows', []):
        if build_rows:
            row = dict(original)
            for key in ['yes_bid', 'yes_ask', 'no_bid', 'no_ask', 'last_price']:
                row[key] = 100 * original[key] if original.get(key) is not None else None
            row['quote_fetched_at'] = original.get('quote_fetched_at') or (snapshot or {}).get('fetched_at')
            row['quote_stale'] = bool(original.get('quote_stale'))
            rows.append(row)
        if build_tooltips:
            detail = f"{original['rules_primary']}\n{original['rules_secondary']}\nContract payout/notional: ${original['notional']:g}"
            tips.append({key: dict(value=detail, type='text') for key in ['title', 'yes_label', 'no_label', 'ticker']})
        if not include_rules: continue
        rules.append(html.Details([html.Summary(original['title']), html.P(('Market ID: ' if provider=='Polymarket' else 'Ticker: ') + original['ticker']),
            html.P(f"Contract notional: ${original['notional']:g} · Status: {original['status']}"),
            html.P(original['rules_primary']), html.P(original['rules_secondary'])]))
    return rows, tips, rules

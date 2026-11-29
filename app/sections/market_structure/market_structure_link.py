"""Small, provider-independent context for a market's shared activity panel."""
import json
import math
import re
from dash import html
from app.sections.markets.prompt_history import button as history_button
from sports_analytics.nfl_markets import SPORTSBOOKS


def reference(snapshot, row, provider='FanDuel', side='yes'):
    """Related outcome identity, without asserting identical refund rules."""
    from app.sections.markets.prompt_history import fanduel_target, exchange_target
    from sports_analytics.market_summary import comparison
    from app.sections.exchanges.kalshi_view import team_identity, matchup
    sport = snapshot['sport']
    family = row['event_ticker'].partition('-')[0].removeprefix('KX'+sport) if provider=='Kalshi' else ''
    scope_fields = ('title','event_title','rules_primary')
    if not family.endswith('PROT'):
        scope_fields += ('rules_secondary',)
    period = ' '.join(str(row.get(key) or '') for key in scope_fields)
    if re.search(r'\b(?:first|second|1st|2nd)\s+half\b|\b[1-4](?:st|nd|rd|th)\s+quarter\b|\bregulation[ -]only\b', period, re.I):
        return None
    scoring_order = {'FIRSTTD':'player_1st_td', 'LASTTD':'player_last_td'}
    if provider in SPORTSBOOKS:
        target = fanduel_target(snapshot, row)
        if target and target['market'] in scoring_order.values() and row['selection'] in {'Yes','No'}:
            target.update(note=None, line=.5, compare='gt' if row['selection']=='Yes' else 'lt')
    else:
        family = family.removesuffix('PROT')
        if family in scoring_order and row.get('market_type') in {None,'binary'} and row.get('cap_strike') is None:
            from sports_analytics.kalshi_analysis import player_subject
            name = player_subject(row)
            target = dict(name=name, market=scoring_order[family], line=.5, compare='gt' if side=='yes' else 'lt') if name else None
        elif family == 'RRYDS':
            # These contracts settle on combined rushing and receiving yards.
            return None
        else:
            target = exchange_target(snapshot, row, provider, side, include_protected=True)
    if not target or target.get('note') or target.get('compare') not in {'gt','ge','lt','le'}:
        return None
    market = {'player_anytime_td':'player_tds','spreads':'alternate_spreads','totals':'alternate_totals'}.get(target['market'],target['market'])
    spread = market == 'alternate_spreads'
    line = math.floor(target['line'])+.5 if target['compare'] in {'gt','le'} else math.ceil(target['line'])-.5
    teams = ([team_identity(snapshot[key], sport)['name'] for key in ('home_team','away_team')] if provider in SPORTSBOOKS
             else [team['name'] for team in matchup(snapshot['game'])[0]])
    if spread and target['compare'] in {'lt','le'}:
        name = team_identity(target['name'], sport)['name']
        other = next((team for team in teams if team != name), None)
        if not other:
            return None
        target = {**target, 'name':other};line = -line
    adapted = dict(market_key=market.removesuffix('_alternate'), subject=target['name'],
        selection=target['name'] if spread else 'Over' if target['compare'] in {'gt','ge'} else 'Under',
        line=-line if spread else line)
    # comparison treats game spread keys specially, including winner markets.
    if spread:
        adapted['market_key'] = 'alternate_spreads'
    if target['market']=='team_total':adapted['market_key']='team_totals'
    result = comparison(adapted, False, 'yes', 'Kalshi', sport, teams)
    if result and target['market'] == 'team_total':
        result['key'][2] = team_identity(target['name'], sport)['name'].casefold()
    return result['key'] if result else None


def context(snapshot, row, provider='FanDuel', side='yes'):
    # Imports are deferred because market matching also uses the quote views.
    from sports_analytics.market_summary import entries
    from app.sections.exchanges.kalshi_view import matchup
    from sports_analytics.kalshi import parse_time
    if provider in SPORTSBOOKS:
        game = dict(id=str(snapshot.get('game_id', '')), start=snapshot.get('commence_time'),
            home=dict(name=snapshot.get('home_team')), away=dict(name=snapshot.get('away_team')))
    else:
        original = snapshot.get('game') or {}
        teams = matchup(original) if original.get('sport') else None
        if not teams:
            return None
        game = dict(id=str(snapshot.get('game_id', '')), start=original.get('start'),
                    away=dict(name=teams[0][0]['name']), home=dict(name=teams[0][1]['name']))
    sport = snapshot.get('sport')
    if sport not in {'NBA', 'NFL', 'NCAAF'} or not parse_time(game['start']) or not all(game[s]['name'] for s in ('away', 'home')):
        return None
    bundle = dict(sport=sport, game=game, providers={provider:dict(snapshot={**snapshot, 'rows':[row]}, game=snapshot.get('game'))})
    rows = entries(bundle)
    chosen = next((item for item in rows if item['side'] == (None if provider in SPORTSBOOKS else side)), None)
    return dict(sport=sport, game=game, focus=chosen['comparison']['key'] if chosen and chosen['comparison'] else None,
        reference=reference(snapshot,row,provider,side),
        label=(chosen['group'] + ' · ' + chosen['selection'])[:300] if chosen else str(row.get('title', 'Market'))[:300],
        category=row.get('category') or ('Player Props' if row.get('market_key', '').startswith('player_') else 'Game Lines'),
        provider=provider, ticker=str(row.get('ticker', '')))


def button(snapshot, row, provider='FanDuel', side='yes', *, surface='quotes'):
    try:
        target = context(snapshot, row, provider, side)
    except (KeyError, TypeError, ValueError):
        target = None
    if not target:
        return html.Button('Market Structure', disabled=True, className='market-structure-button',
            title='The teams or scheduled start for this game have not been identified.')
    title = ('Show Kalshi activity for the closest matching contract' if provider=='FanDuel'
             else 'Compare trading activity and liquidity across market sources')
    if surface=='summary':
        return html.Button('Market Structure',className='market-structure-button',
            **{'data-structure-context':json.dumps(target,sort_keys=True,separators=(',',':'))},
            title=title)
    return html.Button('Market Structure', id=dict(type='market-structure-open',
        context=json.dumps(target, sort_keys=True, separators=(',', ':')), surface=surface), n_clicks=0,
        className='market-structure-button', title=title)


def line_actions(snapshot, row, provider='FanDuel', side='yes', *, surface='quotes', grouped):
    controls = [history_button(snapshot, row, provider, side), button(snapshot, row, provider, side, surface=surface)]
    return [html.Div(controls, className='market-line-actions')] if grouped else controls

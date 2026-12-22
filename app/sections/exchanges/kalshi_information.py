"""Resolve the ESPN game independently from the Kalshi quote selection."""
import sqlite3

from dash import Input, Output, State, ctx, html, no_update
from dash.exceptions import PreventUpdate

from app.sections.information.game_information_view import contents, conditions
from app.shell.navigation import scoped_callback
from sports_analytics.data import DataSourceError
from sports_analytics.game_information import ADDITIONAL_INFORMATION
from sports_analytics.kalshi import parse_time
from sports_analytics.nba_markets import NBA_TEAM_CODES
from sports_analytics.nfl_markets import NFL_TEAM_CODES
from .kalshi_view import matchup, route, team_identity


def resolve(game, schedule, refresh=False):
    sport, start = game['sport'], parse_time(game.get('start'))
    teams = matchup(game)
    codes = NBA_TEAM_CODES if sport=='NBA' else NFL_TEAM_CODES
    if not teams or sport not in {'NBA','NFL'} or not start:
        return None, False
    names = [team['name'] for team in teams[0]]
    if names[0]==names[1] or not all(name in codes for name in names):
        return None, False
    try:
        games, pending = schedule.near_start(sport,start,refresh=refresh)
    except (DataSourceError,OSError,sqlite3.Error):
        games, pending = [], False
    matches = []
    for candidate in games:
        actual = [team_identity(candidate[side]['name'],sport)['name'] for side in ('away','home')]
        if candidate.get('time_tbd') or not str(candidate.get('id','')).isdigit():
            continue
        if actual==names or (teams[1]==['Matchup','Matchup'] and actual==names[::-1]):
            matches.append(candidate)
    if len(matches)==1:
        return dict(matches[0],sport=sport), pending
    if teams[1]!=['Away','Home']:
        return None, pending
    return dict(id=game['id'],sport=sport,start=game['start'],away=teams[0][0],home=teams[0][1]), pending


def scope(game):
    return [game['sport'], game['id'], game.get('start'),game.get('matchup_title'),game.get('title')]


def active(game,page,location):
    return bool(page=='kalshi' and game and game.get('sport') in {'NBA','NFL'}
                and route(location)==(game['sport'],game['id']))


def register(app,service,schedule):
    app.clientside_callback("""function(game,page,hash,category,packet){
        const route=window.dash_clientside.market_transition.route(hash);
        const active=page==='kalshi' && game && ['NBA','NFL'].includes(game.sport)
            && route?.provider==='kalshi' && route.sport===game.sport && route.game===game.id;
        const show=active && category==='Additional Information';
        return [{display:show?'block':'none'},!(active && (show||game.sport==='NFL')),
                packet?.pending?1500:300000];
    }""", Output('kalshi-game-additional-information','style'),
        Output('kalshi-game-information-poll','disabled'),Output('kalshi-game-information-poll','interval'),
        Input('kalshi-context','data'),Input('workspace-page','value'),Input('market-url','hash'),
        Input('kalshi-category','value'),Input('kalshi-game-information-data','data'))

    @scoped_callback(app,'kalshi',Output('kalshi-game-information-data','data'),
                     Input('kalshi-context','data'),Input('workspace-page','value'),Input('market-url','hash'),
                     Input('kalshi-category','value'),Input('kalshi-game-information-refresh','n_clicks'),
                     Input('kalshi-game-information-poll','n_intervals'),State('kalshi-game-information-data','data'))
    def kalshi_information(game,page,location,category,clicks,tick,previous):
        news = category==ADDITIONAL_INFORMATION
        if not active(game,page,location) or (game['sport']!='NFL' and not news):
            raise PreventUpdate
        refresh = ctx.triggered_id=='kalshi-game-information-refresh' and bool(clicks)
        resolved,pending = resolve(game,schedule,refresh)
        result = dict(exchange=scope(game),game=resolved,pending=pending)
        if resolved:
            matched = resolved['id']!=game['id']
            if matched or news:
                packet = service.load(resolved,news=news,refresh=refresh,event_metadata=matched)
                result.update(packet=packet,pending=pending or packet['pending'])
        return no_update if result==previous else result

    @scoped_callback(app,'kalshi',Output('kalshi-game-information-content','children'),
                     Output('kalshi-game-conditions','children'),Input('kalshi-game-information-data','data'),
                     Input('kalshi-context','data'),Input('kalshi-category','value'),
                     Input('workspace-page','value'),Input('market-url','hash'))
    def kalshi_information_view(data,game,category,page,location):
        if not active(game,page,location):
            return [],[]
        current = data if data and data.get('exchange')==scope(game) else {}
        resolved,packet = current.get('game'),current.get('packet')
        loading = not current or current.get('pending')
        context,header = [],[]
        if category==ADDITIONAL_INFORMATION:
            if resolved:
                context = contents(packet,resolved,service.information.now())
            else:
                context = html.P('Checking the matchup…' if loading else
                                 'The teams and start time could not be verified for this game.',role='status')
        if game['sport']=='NFL':
            if resolved and resolved['id']!=game['id']:
                header = conditions(packet,resolved)
            else:
                header = html.P('Checking stadium and kickoff…' if loading else
                                'Kickoff conditions unavailable. No unique scheduled game matched.',
                                className='game-condition-status',role='status')
        return context,header

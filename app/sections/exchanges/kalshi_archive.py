"""A game pull publishes one small archive reference to the browser."""
from datetime import datetime, timezone
from pathlib import Path

from dash import MATCH, Input, Output, State, ctx, set_props
from dash.exceptions import PreventUpdate

from sports_analytics.data import DataSourceError
from sports_analytics.display_time import format_eastern
from sports_analytics.kalshi import ALL_MARKETS, GAME_ARCHIVE
from .kalshi_view import route


def saved_at(filename):
    stamp = datetime.strptime(filename.split('_')[0], '%Y%m%dT%H%M%S%fZ')
    return format_eastern(stamp.replace(tzinfo=timezone.utc))


def card_labels(service, games):
    labels = {}
    for game in games:
        try:
            latest = next(iter(service.history(game, ALL_MARKETS)), None)
            if latest:
                labels[game['id']] = 'Saved ' + saved_at(latest)
        except (TypeError, ValueError, OSError):
            labels[game['id']] = 'Snapshot history unavailable'
    return labels


def pull(service, game):
    sport, identity = game['sport'], game['id']
    # Resolve the exact provider links on the server, including props added
    # after the list first appeared. Never write client-supplied contracts.
    catalog = service.games(sport, 14, current=True)
    current = next((g for g in catalog['games'] if g['id']==identity), None)
    if not current:
        raise DataSourceError('Game no longer listed. Refresh the games and try again.')
    snapshot = service.all_quotes(current, refresh=True)
    snapshot['notices'] = list(dict.fromkeys([*catalog.get('notices', []), *snapshot['notices']]))
    filename = Path(service.save_game(snapshot)).with_suffix('.json').name
    rows = snapshot['rows']
    fresh = sum(not row.get('quote_stale') for row in rows)
    message = f"Saved {fresh} fresh contracts · {saved_at(filename)}"
    if fresh < len(rows):
        message += f" · {len(rows)-fresh} stale quotes excluded from filters"
    if snapshot['notices']:
        message += ' · ' + ' '.join(snapshot['notices'])
    return dict(sport=sport, game_id=identity, selection=GAME_ARCHIVE+filename, message=message)


def register(app, service):
    card = dict(type='kalshi-card-pull', game=MATCH)

    @app.callback(Output(dict(type='kalshi-card-status', game=MATCH),'children'),
                  Input(card,'n_clicks'), State('kalshi-games','data'), State('workspace-page','value'),
                  State('sport','value'), State('market-url','hash'), prevent_initial_call=True,
                  running=[(Output(card,'disabled'),True,False)])
    def kalshi_card_pull(clicks, catalog, page, sport, location):
        if (not clicks or page!='kalshi' or route(location)!=(sport,None)
                or (catalog or {}).get('sport')!=sport):
            raise PreventUpdate
        identity = ctx.triggered_id['game']
        game = next((g for g in catalog['games'] if g['id']==identity and g['sport']==sport), None)
        if not game:
            raise PreventUpdate
        try:
            result = pull(service, game)
        except (DataSourceError, OSError, ValueError) as exc:
            return 'Pull failed. ' + str(exc)
        set_props('kalshi-game-archive', {'data':dict(result,from_card=True)})
        return result['message']

    @app.callback(Output('kalshi-game-archive','data'), Input('kalshi-game-pull','n_clicks'),
                  State('kalshi-context','data'),State('workspace-page','value'),
                  State('sport','value'),State('market-url','hash'), prevent_initial_call=True,
                  running=[(Output('kalshi-game-pull','disabled'),True,False),
                           (Output('kalshi-game-pull','children'),'Pulling markets…','Pull all markets')])
    def kalshi_game_pull(clicks,game,page,sport,location):
        if (not clicks or page!='kalshi' or not game or sport!=game['sport']
                or route(location)!=(sport,game['id'])):
            raise PreventUpdate
        try:
            result = pull(service, game)
        except (DataSourceError, OSError, ValueError) as exc:
            return dict(sport=sport,game_id=game['id'],message='Pull failed. '+str(exc))
        set_props(dict(type='kalshi-card-status',game=game['id']),{'children':result['message']})
        return result

    app.clientside_callback("""function(data,game){
        return data && game && data.sport===game.sport && data.game_id===game.id ? data.message : '';
    }""",Output('kalshi-game-pull-status','children'),Input('kalshi-game-archive','data'),Input('kalshi-context','data'))

    app.clientside_callback("""function(selection,category){
        const info=category==='Additional Information',filter=category==='Mispricing Filter';
        if(info)return [true,'Current reports are independent of the selected quote snapshot.'];
        if(selection?.startsWith('game:'))return [true,
            'Saved game · Quote updates paused. All tabs and filters use this pull.'];
        if(selection && selection!=='live')return [true,
            'Saved tab · Quote updates paused. Filters use this category only.'];
        if(filter)return [true,'Live quotes · Run a filter to check all linked categories.'];
        return [false,'Choose a market price to compare individual contracts in your selection slip.'];
    }""",Output('kalshi-frequency','disabled'),Output('kalshi-snapshot-status','children'),
        Input('kalshi-snapshot','value'),Input('kalshi-category','value'))

"""Shared exchange navigation and polling; inactive pages never fetch quotes."""
from datetime import datetime, timezone
from threading import Lock
from time import time
import json

from app.shell.navigation import scoped_callback

from dash import Input, Output, State, ctx, dcc, html, no_update
from dash.exceptions import PreventUpdate

from sports_analytics.data import DataSourceError
from sports_analytics.kalshi import SPORTS
from app.sections.exchanges import kalshi_view as default_view
from sports_analytics.display_time import format_eastern
from app.sections.exchanges.exchange_render import render
from sports_analytics.kalshi_analysis import FILTER, decorate
from sports_analytics.page_cache import QuotePages
from app.sections.markets.market_navigation import remembered_market


def register(app, service, *, view=None, provider='Kalshi',pages=None):
    view = view or default_view
    prefix = provider.lower()
    default_frequency = default_view.DEFAULT_QUOTE_UPDATE_SECONDS[provider]
    pages=pages or (QuotePages(service) if getattr(service,'background',False) is True else None)
    polling = {}
    polling_lock = Lock()
    app.clientside_callback(f'''function(page,selected,frequency,category,games,quotes){{
        const state=quotes?{{game:quotes.game_id,category:quotes.category,updating:!!quotes.updating,page_pending:!!quotes.page_pending}}:null;
        const waiting=(games&&games.updating)||(state&&state.updating&&selected==='live'&&(frequency>0||state.page_pending)&&category!=='Mispricing Filter');
        return [page!=={json.dumps(prefix)}||!waiting,state];
    }}''',Output(f'{prefix}-cache-poll','disabled'),Output(f'{prefix}-cache-state','data'),
        Input('workspace-page','value'),Input(f'{prefix}-snapshot','value'),Input(f'{prefix}-frequency','value'),
        Input(f'{prefix}-category','value'),Input(f'{prefix}-games','data'),Input(f'{prefix}-quotes','data'))
    def callback(*args, **kwargs):
        def decorate(function):
            function.__name__ = function.__name__.replace('kalshi_', prefix+'_', 1)
            return scoped_callback(app,prefix,*args, **kwargs)(function)
        return decorate
    app.clientside_callback("""function(page,sport,hash,frequency,selected,game,category,saved){
        const prefix='"""+prefix+"""',supported=['NBA','NFL','NCAAF'].includes(sport),active=page===prefix&&supported,
            route=window.dash_clientside.market_transition.route(hash),detail=active&&route&&route.provider===prefix&&route.sport===sport&&!!route.game;
        const defaultFrequency="""+str(default_frequency)+""";
        frequency=[0,2,5,10,30].includes(frequency)?frequency:defaultFrequency;
        const live=active&&detail&&game&&game.sport===sport&&selected==='live'&&frequency>0&&category!=='Mispricing Filter',
            href='#'+sport.toLowerCase()+'-'+prefix+'-market', entry=saved?.v===2?saved.entries?.[prefix+':'+sport]:null,
            remembered=entry&&window.dash_clientside.market_transition.route(entry.route);
        return [{display:active?'grid':'none'},supported?{}:{display:'none'},'sport-page-link'+(active?' active':''),
            remembered?.provider===prefix&&remembered.sport===sport?entry.route:href,
            {display:detail?'none':'block'},{display:detail?'block':'none'},href,!active,!live,1000*(frequency||defaultFrequency)];
    }""",
        Output(f'{prefix}-page', 'style'), Output(f'{prefix}-page-link', 'style'),
                  Output(f'{prefix}-page-link', 'className'), Output(f'{prefix}-page-link', 'href'),
                  Output(f'{prefix}-list', 'style'), Output(f'{prefix}-detail', 'style'), Output(f'{prefix}-back', 'href'),
                  Output(f'{prefix}-list-timer', 'disabled'), Output(f'{prefix}-quote-timer', 'disabled'),
                  Output(f'{prefix}-quote-timer', 'interval'),
        Input('workspace-page','value'),Input('sport','value'),Input('market-url','hash'),
        Input(f'{prefix}-frequency','value'),Input(f'{prefix}-snapshot','value'),Input(f'{prefix}-context','data'),
        Input(f'{prefix}-category','value'),State('market-return','data'))

    @callback(Output(f'{prefix}-games', 'data'), Output(f'{prefix}-list-status', 'children'),
                  Output(f'{prefix}-game-cards', 'children'),
                  Input('workspace-page', 'value'), Input('sport', 'value'), Input(f'{prefix}-days', 'value'),
                  Input(f'{prefix}-list-refresh', 'n_clicks'), Input(f'{prefix}-list-timer', 'n_intervals'),
                  State(f'{prefix}-games', 'data'),Input(f'{prefix}-cache-poll','n_intervals'))
    def kalshi_games(page, sport, days, _refresh, _tick, previous=None,_cache_tick=None):
        if page != prefix or sport not in SPORTS: raise PreventUpdate
        if ctx.triggered_id==f'{prefix}-cache-poll' and not (previous or {}).get('updating'):raise PreventUpdate
        if (ctx.triggered_id in {'workspace-page',f'nav-{prefix}-active'} and previous and [previous.get('sport'),previous.get('window_days')]==[sport,days]
                and 0<=time()-previous.get('checked_at',0)<60):raise PreventUpdate
        try:
            refresh=ctx.triggered_id == f'{prefix}-list-refresh'
            catalog = (pages.catalogs.read(sport, days, refresh=refresh, poll=ctx.triggered_id==f'{prefix}-cache-poll')
                       if pages else service.games(sport, days, refresh=refresh))
            catalog={**catalog,'window_days':days,'checked_at':time()}
            if catalog.get('pending'):
                return catalog, f'Checking {provider} for upcoming games…', []
            message = f"{len(catalog['games'])} {provider} game events · Fetched {format_eastern(catalog['fetched_at'])}."
            if catalog.get('notices'): message += ' ' + ' '.join(catalog['notices'])
            same_games = previous and not previous.get('pending') and previous.get('sport')==sport and previous.get('games')==catalog['games']
            same_catalog = (same_games and previous.get('notices')==catalog.get('notices')
                            and previous.get('fetched_at')==catalog.get('fetched_at') and previous.get('window_days')==days
                            and bool(previous.get('updating'))==bool(catalog.get('updating')))
            return (no_update if same_catalog else catalog, message, no_update if same_games else view.cards(catalog))
        except (DataSourceError, OSError, ValueError, TypeError) as exc:
            if previous and not previous.get('pending') and (previous.get('sport'),previous.get('window_days'))==(sport,days):
                retained={**previous,'updating':False} if previous.get('updating') else no_update
                return retained, str(exc)+' Showing previously loaded games. Check their timestamp.', no_update
            return dict(sport=sport, games=[]), str(exc), []

    @callback(Output(f'{prefix}-context', 'data'), Output(f'{prefix}-game-header', 'children'),
                  Output(f'{prefix}-category', 'children'), Output(f'{prefix}-category', 'value'),
                  Input(f'{prefix}-games', 'data'), Input('market-url', 'hash'), Input('sport', 'value'),
                  State(f'{prefix}-context', 'data'), State(f'{prefix}-category', 'value'),State('market-return','data'))
    def kalshi_game(catalog, location_hash, sport, previous, selected,market_return=None):
        route = view.route(location_hash)
        if not route or route[0]!=sport or not route[1]:raise PreventUpdate
        if not catalog or catalog.get('sport') != sport:
            return None, '', [], 'Game Lines'
        game = next((g for g in catalog['games'] if g['id'] == route[1]), None)
        # Discovery lists only open events and may temporarily omit a live game
        # or some linked categories. It must not tear down the game being read.
        if previous and (previous.get('sport'),previous.get('id'))==(sport,route[1]):
            if game is None:return (no_update,)*4
            game={**game,'events':list(dict.fromkeys([*previous.get('events',[]),*game.get('events',[])]))}
            if provider=='Polymarket':
                game={**game,'categories':list(dict.fromkeys([*previous.get('categories',[]),*game.get('categories',[])]))}
        choices = view.categories(game)
        remembered=remembered_market(market_return,sport,location_hash,prefix)
        restored=remembered.get('category') if remembered else None
        if game and game == previous:
            return no_update, no_update, no_update, restored if restored in choices and restored!=selected and ctx.triggered_id in {'market-url',f'nav-{prefix}'} else no_update
        selection = selected if selected in choices and previous and previous.get('id') == route[1] else choices[0] if choices else 'Game Lines'
        if restored in choices and (not previous or previous.get('id')!=route[1] or ctx.triggered_id in {'market-url',f'nav-{prefix}'}):selection=restored
        return (game if game != previous else no_update, view.game_header(game),
                no_update if previous and choices==view.categories(previous) else
                [dcc.Tab(label=c, value=c, className='market-category-tab',
                         selected_className='market-category-tab selected'+(' market-filter-tab-selected' if c==FILTER else ''))
                 for c in choices],
                no_update if selection==selected else selection)

    def history_options(game, category):
        options = [dict(label='Live quotes', value='live')]
        if game:
            try:
                for filename in service.history(game, category):
                    stamp = datetime.strptime(filename.split('_')[0], '%Y%m%dT%H%M%S%fZ').replace(tzinfo=timezone.utc)
                    options.append(dict(label='Saved ' + format_eastern(stamp), value=filename))
            except (OSError, ValueError): pass
        return options

    @callback(Output(f'{prefix}-quotes', 'data'), Output(f'{prefix}-quote-status', 'children'),
                  Output(f'{prefix}-snapshot', 'options'), Output(f'{prefix}-snapshot', 'value'),
                  Input('workspace-page', 'value'), Input('sport', 'value'), Input(f'{prefix}-context', 'data'),
                  Input(f'{prefix}-category', 'value'), Input(f'{prefix}-snapshot', 'value'),
                  Input(f'{prefix}-quote-timer', 'n_intervals'), Input(f'{prefix}-pull', 'n_clicks'),
                  State(f'{prefix}-frequency', 'value'),State('market-url','hash'),
                  Input(f'{prefix}-cache-poll','n_intervals'),State(f'{prefix}-cache-state','data'),
                  State(f'{prefix}-quotes','data'),State(f'{prefix}-quote-status','children'),State('market-return','data'))
    def kalshi_quotes(page, sport, game, category, selected, _tick, pulls, frequency,location_hash=None,_cache_tick=None,cache_state=None,previous_snapshot=None,previous_status=None,market_return=None):
        if page != prefix or sport not in SPORTS: raise PreventUpdate
        if location_hash is not None:
            route=view.route(location_hash)
            if not route or not game or (route[0],route[1])!=(sport,game.get('id')):raise PreventUpdate
        pull = bool(pulls) and ctx.triggered_id == f'{prefix}-pull'
        if provider=='Kalshi' and category==FILTER:
            # The deliberate all-category scan owns this fetch/save. Keep one
            # owner of the View dropdown while allowing Pull to leave an archive.
            if pull and selected!='live':return no_update,no_update,no_update,'live'
            raise PreventUpdate
        if not game or game.get('sport') != sport:
            return (None, f'Choose a {provider} game to load its contracts.', history_options(None, category),
                    'live' if selected!='live' else no_update)
        if ctx.triggered_id in {f'{prefix}-quote-timer',f'{prefix}-cache-poll'} and (selected != 'live' or
                (not frequency and not (ctx.triggered_id==f'{prefix}-cache-poll' and (cache_state or {}).get('page_pending')))):raise PreventUpdate
        if ctx.triggered_id==f'{prefix}-cache-poll' and (not cache_state or not cache_state.get('updating') or
                (cache_state.get('game'),cache_state.get('category'))!=(game['id'],category)):raise PreventUpdate
        key = (sport,game['id'],category,selected)
        automatic = ctx.triggered_id in {f'{prefix}-quote-timer',f'{prefix}-cache-poll'}
        with polling_lock:
            if automatic and key in polling: raise PreventUpdate
            # Every request is counted so a slow manual pull also suppresses polls.
            polling[key] = polling.get(key,0)+1
        selection_before = selected
        try:
            reload_history = ctx.triggered_id in {f'{prefix}-context', f'{prefix}-category', f'{prefix}-pull'} or selected is None
            options = history_options(game, category) if reload_history else no_update
            remembered=remembered_market(market_return,sport,location_hash,prefix)
            if not pull and remembered and remembered.get('category')==category and ctx.triggered_id in {'market-url',f'nav-{prefix}',f'{prefix}-context',f'{prefix}-category'}:
                options=history_options(game,category) if options is no_update else options
                if remembered.get('snapshot') in {o['value'] for o in options}:selected=remembered['snapshot']
            if reload_history and selected not in {o['value'] for o in options}:
                selected = 'live'
            archived = selected not in {None, 'live'} and not pull
            if archived:snapshot=service.saved(game,category,selected)
            elif pages is not None and not pull:snapshot=pages.read(game,category,poll=ctx.triggered_id==f'{prefix}-cache-poll')
            else:
                snapshot=service.quotes(game,category,refresh=pull,save=pull)
                if pages is not None:pages.remember(game,category,snapshot)
            same = (previous_snapshot and (previous_snapshot.get('sport'),previous_snapshot.get('game_id'),
                    previous_snapshot.get('category'),previous_snapshot.get('selection'))==
                    (sport,game['id'],category,selected))
            if not archived and same and previous_snapshot.get('rows'):
                # A transient empty/partial response is not a market deletion.
                # Retain missing selections explicitly marked with their old time.
                current={row['ticker']:row for row in snapshot['rows']}
                missing=[{**row,'quote_stale':True,'quote_fetched_at':row.get('quote_fetched_at') or previous_snapshot.get('fetched_at')}
                         for row in previous_snapshot['rows'] if row['ticker'] not in current]
                rows=[current.pop(row['ticker'],row) for row in previous_snapshot['rows'] if row['ticker'] in current]
                rows.extend(current.values())
                if missing:
                    by_ticker={row['ticker']:row for row in [*rows,*missing]}
                    rows=[by_ticker.pop(row['ticker']) for row in previous_snapshot['rows']]
                    rows.extend(by_ticker.values())
                snapshot={**snapshot,'rows':rows}
                if missing:
                    snapshot['notices']=[*snapshot.get('notices',[]),
                        f'{len(missing)} selections were absent from the latest response. Previously loaded quotes remain visible with their original timestamps.']
                    if not snapshot.get('fetched_at'):snapshot['fetched_at']=previous_snapshot.get('fetched_at')
            notices=list(snapshot.get('notices') or [])
            if not snapshot['rows']:
                status='Loading market odds…' if snapshot.get('updating') else 'No market odds for this category.'
            elif snapshot.get('saved'):
                status='Odds snapshot saved'
                notices.append(snapshot['saved'])
            elif archived:
                status='SAVED SNAPSHOT'
            elif snapshot.get('updating'):
                status='Updating market odds'
            else:
                status='Market odds update notice' if notices else 'Market odds updated'
            if snapshot.get('fetched_at'):
                status+=' · Fetched '+format_eastern(snapshot['fetched_at'])
            if notices:
                status=html.Span(status,title=' '.join(notices)).to_plotly_json()
            if pull: options = history_options(game, category)
            chosen = 'live' if pull else selected
            snapshot={**snapshot,'selection':chosen}
            # Re-emitting the dropdown's own input needlessly retriggers refreshes.
            return (no_update if snapshot==previous_snapshot else snapshot,
                    no_update if status==previous_status else status,options,chosen if chosen != selection_before else no_update)
        except (DataSourceError, OSError, ValueError, TypeError) as exc:
            message='Market odds unavailable.'
            same=(previous_snapshot and (previous_snapshot.get('sport'),previous_snapshot.get('game_id'),
                previous_snapshot.get('category'),previous_snapshot.get('selection'))==(sport,game['id'],category,selected))
            snapshot={**(previous_snapshot if same else {}),'sport':sport,'game_id':game['id'],'category':category,
                'rows':[{**row,'quote_stale':True,'quote_fetched_at':row.get('quote_fetched_at') or previous_snapshot.get('fetched_at')}
                        for row in previous_snapshot.get('rows',[])] if same else [],'selection':selected,
                'error':str(exc),'updating':False,'page_pending':False}
            if same and snapshot['rows']:
                message='Odds refresh failed · Showing previously loaded quotes'
                if snapshot.get('fetched_at'):
                    message+=' · Fetched '+format_eastern(snapshot['fetched_at'])
            return snapshot, html.Span(message,title=str(exc)).to_plotly_json(), no_update, no_update
        finally:
            with polling_lock:
                polling[key] -= 1
                if not polling[key]: del polling[key]

    @callback(Output(f'{prefix}-table', 'data'), Output(f'{prefix}-table', 'tooltip_data'), Output(f'{prefix}-rules', 'children'),
                  Output(f'{prefix}-market-sections', 'children'),
                  Output(f'{prefix}-rules-signature', 'data'),
                  Input(f'{prefix}-quotes', 'data'), Input(f'{prefix}-context', 'data'), Input(f'{prefix}-category', 'value'),
                  Input(f'{prefix}-detail-table','open'), Input(f'{prefix}-rules-panel','open'),
                  State(f'{prefix}-rules-signature', 'data'),State('workspace-page','value'),State('market-url','hash'),
                  Input(f'{prefix}-snapshot','value'),
                  # Quote rendering must not wait for the forecast callback.
                  *([State('kalshi-models','data'),State('kalshi-applied-criteria','data'),
                     Input('kalshi-game-method','value'),Input('kalshi-player-method','value')]
                    if provider=='Kalshi' else [Input('polymarket-models','data'),
                        Input('polymarket-game-method','value'),Input('polymarket-player-method','value'),
                        Input('polymarket-chart-criteria','data')]))
    def kalshi_table(snapshot, game, category, table_open=False, rules_open=False, previous_signature=None,
                     page=None,location_hash=None,selected='live',*model_options):
        if page is not None and page!=prefix:raise PreventUpdate
        if location_hash is not None:
            route=view.route(location_hash)
            if not route or not game or (route[0],route[1])!=(game['sport'],game['id']):raise PreventUpdate
        if provider=='Kalshi' and category==FILTER:return (no_update,)*5
        if not snapshot or not game or (snapshot.get('sport'), snapshot.get('game_id'), snapshot.get('category')) != (game['sport'], game['id'], category):
            return [], [], [], [], None
        if provider=='Kalshi':
            models,criteria,method,player_method=model_options or (None,None,'PPP','WHP')
            snapshot=decorate(snapshot,game,selected,method,player_method,models,criteria)
            scope=[selected,method,player_method]
        else:
            if not view.matches_snapshot(snapshot,game,category,selected):raise PreventUpdate
            models,method,player_method,*applied=model_options or (None,'PPP','WHP')
            snapshot=view.decorate(snapshot,game,selected,method,player_method,models,*applied)
            scope=[selected]
        snapshot={**snapshot,'game':game,'view_scope':scope}
        return render(snapshot,previous_signature,table_open=table_open,rules_open=rules_open,provider=provider)

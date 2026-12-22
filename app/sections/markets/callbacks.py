"""Sportsbook matchup, forecast and filtering callbacks."""

from copy import copy
from datetime import date
import hashlib
import json
from uuid import uuid4
from time import time
from dash import Input, Output, State, ctx, dcc, html, no_update
from dash.exceptions import PreventUpdate
from flask import has_request_context
from sports_analytics.data import DataSourceError
from sports_analytics.draftkings_public import PUBLIC_SOURCE
from sports_analytics.history_freshness import current_analysis_snapshot, saved_nba_history
from sports_analytics.page_cache import forecast_revision
from sports_analytics.player_history_refresh import refresh_live_history
from sports_analytics.filter_jobs import request_key
from sports_analytics.nba_markets import NBA_CATEGORIES
from sports_analytics.nfl_markets import SPORTSBOOK_NAMES
from sports_analytics import nba_quick_probability
from sports_analytics.ncaaf_forecast_service import NCAAFMarketForecastService
from models.season_weights import POLICY_VERSION
from app.sections.markets.market_view import CATEGORIES, game_header, latest_pull_text, market_sections
from app.sections.markets.market_navigation import market_bookmaker, market_prefix, market_game_id, market_game_sport, remembered_market
from app.shell.navigation import full_market_label, sportsbook_labels, scoped_callback
from app.sections.markets.mispricing import (
    ALL_PROBABILITIES, FILTER_CATEGORY, consensus_rankings, criteria_values, filter_context,
    prioritize_probability, quick_progress, rank_markets, results as mispricing_results, run_forecasts, selected_methods,
)
from app.sections.markets import quick_filter_monitor, quick_methods, quick_visibility
from sports_analytics.display_time import format_eastern
from sports_analytics.availability_adjustment import note as availability_note
from sports_analytics import injury_report
from sports_analytics.filtered_results import completed_scan
from sports_analytics.game_information import ADDITIONAL_INFORMATION
from sports_analytics.ppp_service import PPPMarketService
from sports_analytics.epa_service import EPAMarketService
from sports_analytics.nba_ppp_service import NBAPPPMarketService
from sports_analytics.nba_epa_service import NBAEPAMarketService
from sports_analytics.elo_service import ELOMarketService, NBAELOMarketService
from sports_analytics.nba_pace_service import NBAPaceMarketService
from sports_analytics.nba_adjusted_efficiency_service import NBAAdjustedEfficiencyMarketService
from sports_analytics.nba_four_factors_service import NBAFourFactorsMarketService
from app.paths import PROJECT_DIRECTORY
from app.sections.parlay.callbacks import register as register_parlay


def register(app, market_services, game_services, player_services, *, ncaaf_model_data,
             availability_service, market_page_tasks, filter_jobs, filtered_results_service, data, draftkings_services=None):
    books = {'fanduel': market_services, 'draftkings': draftkings_services or {}}
    def book_service(location, sport):
        service = books[market_bookmaker(location)].get(sport)
        if service is None:
            raise PreventUpdate
        return service

    app.clientside_callback('''function(page,history,hash,snapshot,category){
        return page!=='market'||category==='Mispricing'||category==='Additional Information'||!history||!history.pending||
            JSON.stringify(history.context)!==JSON.stringify([hash,snapshot]);
    }''',Output('market-model-poll','disabled'),Input('workspace-page','value'),Input('market-forecast-history','data'),
        Input('market-url','hash'),Input('market-snapshot','value'),Input('market-category','value'))

    app.clientside_callback('function(hash,sport,page){return window.dash_clientside.market_transition.select(hash,sport,page);}',
        Output('sport','value'),Output('workspace-page','value'),Input('market-url','hash'),State('sport','value'),State('workspace-page','value'))

    # List and slip need to refresh on a book change, not every game or tab.
    app.clientside_callback("""function(hash,previous){
        const route=window.dash_clientside.market_transition.route(hash);
        const book=route?.bookmaker||'fanduel';
        return route?.provider==='market'&&book!==previous?book:window.dash_clientside.no_update;
    }""", Output('market-bookmaker','data'), Input('market-url','hash'), State('market-bookmaker','data'))

    detail_labels = {f'#{market_prefix(sport, book)}-game-': (*sportsbook_labels(sport, book),
                     "Get free lines" if book == "draftkings" else "Pull Live Markets", full_market_label(sport),
                     (sport, book) != ("NBA", "fanduel"))
                     for sport in market_services for book in books}
    app.clientside_callback('''function(hash){
        const labels='''+json.dumps(detail_labels)+''';
        const prefix=(hash||'').replace(/[0-9]+$/, '');
        return labels[prefix]||labels['#nfl-game-'];
    }''',Output('market-back-link','href'),Output('market-detail-credit','children'),
        Output('market-detail-pull','children'),Output('market-detail-full','children'),
        Output('market-detail-free','hidden'),Input('market-url','hash'))

    quick_methods.register_controls(app,'market')
    app.clientside_callback('''function(hash,previous,saved){const no=window.dash_clientside.no_update;
        const route=window.dash_clientside.market_navigation.route(hash),entry=route&&window.dash_clientside.market_navigation.entry(saved,route.sport,route.bookmaker);
        if(!route)return [no,no];
        const options=route.sport==='NBA'?${nba}:${other};
        const allowed=value=>options.some(option=>option.value===value);
        const desired=entry?.route===hash&&allowed(entry.method)?entry.method:(allowed(previous)?previous:'PPP');
        return [options,desired===previous?no:desired];}'''.replace('${nba}',json.dumps(quick_methods.game_options('NBA')))
            .replace('${other}',json.dumps(quick_methods.game_options())),
        Output('market-forecast-method','options'),Output('market-forecast-method','value'),Input('market-url','hash'),
        State('market-forecast-method','value'),State('market-return','data'))

    @scoped_callback(app,'market',Output("market-list", "style"), Output("market-game-detail", "style"),
                  Output("market-game-header", "children"), Output("market-snapshot", "options"), Output("market-snapshot", "value"),
                  Output("market-detail-context", "data"),
                  Input("market-url", "hash"), Input("sport", "value"), Input("workspace-page", "value"),
                  Input("market-schedule", "data"), Input("market-refresh-signal", "data"),
                  State("market-snapshot", "value"), State("market-detail-context", "data"),State('market-return','data'),
                  State("market-list", "style"), State("market-snapshot", "options"))
    def open_game(location_hash, sport, page, games, refreshed, previous, previous_context, market_return=None,
                  list_style=None, previous_options=None):
        game_id = market_game_id(location_hash)
        if page!='market' or sport not in market_services:raise PreventUpdate
        if not game_id or market_game_sport(location_hash)!=sport:
            return {"display":"block"},{"display":"none"},no_update,no_update,no_update,no_update
        bookmaker = market_bookmaker(location_hash)
        triggered = set(ctx.triggered_prop_ids)
        current_game = previous_context if (previous_context and previous_context.get('sport') == sport
                                            and previous_context.get('bookmaker','fanduel') == bookmaker
                                            and str(previous_context.get('id')) == game_id) else None
        navigating = triggered <= {'market-url.hash','workspace-page.value','nav-market.data'}
        from_list = (list_style or {}).get("display") == "block"
        if current_game and previous and navigating and not from_list:
            return (no_update,)*6

        pulled_snapshot = None
        if ("market-refresh-signal.data" in triggered and refreshed
                and refreshed.get("bookmaker","fanduel") == bookmaker
                and refreshed.get("sport", "NFL") == sport and str(refreshed.get("game_id")) == game_id):
            pulled_snapshot = refreshed.get("snapshot")
        game = next((game for game in (games or []) if str(game["id"]) == game_id), None)
        # The upcoming catalog drops games at tipoff and can be incomplete
        # during refresh. Keep the open game and its snapshot scoped to the URL.
        if current_game and not game and not pulled_snapshot and not from_list:
            return (no_update,)*6
        service = book_service(location_hash, sport)
        snapshots = service.snapshot_options(game_id) if hasattr(type(service), "snapshot_options") else service.history(game_id)
        def snapshot_label(item):
            stamp = format_eastern(item["pulled_at"])
            if bookmaker != "draftkings" and item.get("source") != PUBLIC_SOURCE:
                return stamp
            return stamp + (" · Free game lines" if item.get("source") == PUBLIC_SOURCE else " · Full markets")

        options = [{"label": snapshot_label(item), "value": item.get("csv_file", item["pulled_at"])}
                   for item in snapshots]
        available = {option['value'] for option in options}
        # Card pulls affect the archive while detail controls are offscreen.
        # Advance to a newly saved pull on reentry and preserve an older
        # selection when the latest available snapshot has not changed.
        if current_game and from_list and not pulled_snapshot and options and previous_options:
            latest = options[0]["value"]
            if latest not in {option["value"] for option in previous_options}:
                pulled_snapshot = latest
        if current_game and previous and previous not in available and pulled_snapshot not in available:
            return (no_update,)*6

        game = game or current_game
        if not game and snapshots:
            saved = snapshots[0]
            game = saved.get("game") or {"id": game_id, "start": saved["commence_time"],
                "home": {"name": saved["home_team"], "abbreviation": saved.get("home_abbreviation", "HOME")},
                "away": {"name": saved["away_team"], "abbreviation": saved.get("away_abbreviation", "AWAY")}, "time_tbd": False}
        context = {**game, "sport": sport, "token": current_game["token"] if current_game else uuid4().hex} if game else None
        if context and bookmaker == "draftkings":
            context["bookmaker"] = bookmaker
        remembered=remembered_market(market_return,sport,location_hash)
        restored=remembered.get('snapshot') if remembered else None
        chosen = next((value for value in (pulled_snapshot, previous if current_game else None, restored) if value in available),
                      options[0]['value'] if options else None)
        return ({"display": "none"}, {"display": "block"}, game_header(game, snapshots[0] if snapshots else None, sport, SPORTSBOOK_NAMES[bookmaker]), options,
                no_update if current_game and chosen == previous else chosen,
                no_update if current_game and context == current_game else context)

    @app.callback(Output("market-refresh-signal", "data"),
                  Input("market-detail-pull", "n_clicks"), Input("market-detail-full", "n_clicks"),
                  Input("market-detail-free", "n_clicks"),
                  State("market-detail-context", "data"), State("market-url", "hash"),
                  State("sport", "value"), State("workspace-page", "value"), prevent_initial_call=True,
                  running=[(Output(button, "disabled"), True, False) for button in ("market-detail-pull", "market-detail-full", "market-detail-free")])
    def pull_game_detail(clicks, full_clicks, free_clicks, game, location_hash, sport, page):
        game_id = market_game_id(location_hash)
        full = bool(full_clicks) and ctx.triggered_id == "market-detail-full"
        free = bool(free_clicks) and ctx.triggered_id == "market-detail-free"
        if (not clicks and not full and not free) or sport not in market_services or market_game_sport(location_hash) != sport or page != "market" or not game_id:
            raise PreventUpdate
        bookmaker = market_bookmaker(location_hash)
        if full and bookmaker != "draftkings":
            raise PreventUpdate
        if free and (sport, bookmaker) != ("NBA", "fanduel"):
            raise PreventUpdate
        result = dict(sport=sport, game_id=game_id, bookmaker=bookmaker)
        if (not game or game.get("sport", "NFL") != sport or str(game.get("id")) != game_id
                or game.get("bookmaker","fanduel") != bookmaker):
            return {**result, "error": "Game information is not loaded yet. Refresh the upcoming schedule before pulling."}
        try:
            service = book_service(location_hash, sport)
            if free:
                snapshot = service.pull_public(game)
            elif full:
                snapshot = service.pull_paid(game, f"full:{game_id}:{game['token']}:{full_clicks}")
            else:
                snapshot = service.pull(game, f"detail:{game_id}:{game['token']}:{clicks}")
        except DataSourceError as exc:
            return {**result, "error": str(exc), "attempt": free_clicks if free else full_clicks if full else clicks}
        return {**result, "snapshot": snapshot.get("csv_file", snapshot["pulled_at"]),
                "pulled_at": snapshot["pulled_at"], "source": snapshot.get("source")}

    @scoped_callback(app,'market',Output("market-detail-pull-status", "children"), Input("market-refresh-signal", "data"), Input("market-url", "hash"))
    def detail_pull_status(result, location_hash):
        if (result or {}).get('bookmaker','fanduel') != market_bookmaker(location_hash):
            return []
        if not result or result.get("sport", "NFL") != market_game_sport(location_hash) or str(result.get("game_id")) != market_game_id(location_hash):
            return []
        if result.get("error"):
            return html.P(result["error"], className="market-pull-error")
        label = "Free game lines as of " if result.get("source") == PUBLIC_SOURCE else "Saved new snapshot · "
        return html.P(label + format_eastern(result["pulled_at"]), className="detail-pull-success")

    def saved_snapshot(location_hash, selection):
        game_id = market_game_id(location_hash)
        if not game_id or not selection:
            return None
        bookmaker = market_bookmaker(location_hash)
        service = book_service(location_hash, market_game_sport(location_hash))
        reader = getattr(type(service), "saved_snapshot", None)
        if reader is not None:
            snapshot = reader(service, game_id, selection)
        else:
            snapshot = next((item for item in service.history(game_id)
                             if item.get("csv_file", item["pulled_at"]) == selection), None)
        if snapshot and snapshot.get('bookmaker',bookmaker) == bookmaker:
            return snapshot if 'bookmaker' in snapshot else {**snapshot,'bookmaker':bookmaker}
        return None

    @scoped_callback(app,'market',Output("market-category", "children"), Output("market-category", "value"), Output("market-snapshot-status", "children"),
                  Output('market-category-scope', 'data'), Input("market-snapshot", "value"), Input("market-url", "hash"),
                  State("market-category", "value"), State('market-return','data'), State('market-category-scope', 'data'))
    def snapshot_categories(selection, location_hash, previous, market_return=None, previous_scope=None):
        if not market_game_id(location_hash):raise PreventUpdate
        sport=market_game_sport(location_hash)
        information_tab=(dcc.Tab(label=ADDITIONAL_INFORMATION,value=ADDITIONAL_INFORMATION,className='market-category-tab',
                                selected_className='market-category-tab selected market-info-tab-selected') if sport in {'NBA','NFL'} else None)
        snapshot = saved_snapshot(location_hash, selection)
        scope = [location_hash, selection]
        if not snapshot:
            # Returning to an active filter can briefly miss the saved file.
            # Preserve tabs only when they already belong to this snapshot.
            if previous_scope == scope:
                return (no_update,) * 4
            if information_tab is not None:
                return [information_tab], ADDITIONAL_INFORMATION, "No saved markets yet. Additional Information is available without pulling odds.", None
            return [], None, "No saved markets yet. Use the pull button above to download a snapshot.", None
        available = {row["group"] for row in snapshot["rows"]}
        available.add(FILTER_CATEGORY)
        if information_tab is not None:available.add(ADDITIONAL_INFORMATION)
        categories = NBA_CATEGORIES if market_game_sport(location_hash) == "NBA" else CATEGORIES
        tabs = [dcc.Tab(label=label, value=key, className="market-category-tab", selected_className="market-category-tab selected")
                for key, label in categories if key in available]
        if information_tab is not None:tabs.append(information_tab)
        tabs.append(dcc.Tab(label='Mispricing Filter',value=FILTER_CATEGORY,className='market-category-tab',
                            selected_className='market-category-tab selected market-filter-tab-selected'))
        remembered=remembered_market(market_return,market_game_sport(location_hash),location_hash)
        restored=remembered.get('category') if remembered and remembered.get('snapshot')==selection else None
        value = restored if restored in available else previous if previous in available else tabs[0].value if tabs else None
        cost = f"{snapshot['cost']} credits" if snapshot["cost"] is not None else "Cost not reported"
        details = [html.Span(latest_pull_text(snapshot) + f" · {cost}")]
        directory = "data/market_data"
        if market_bookmaker(location_hash) == "fanduel" and snapshot.get("source") == PUBLIC_SOURCE:
            details.append(html.Small("FanDuel game lines via odds-fetcher. Use Pull Live Markets for alternates and player props when posted."))
            details.extend(html.Small(note) for note in snapshot.get("notices", [])[1:])
        if market_bookmaker(location_hash) == "draftkings":
            directory += "/draftkings"
            package = getattr(book_service(location_hash, sport), 'markets', {})
            missing = snapshot.get("missing", [])
            if snapshot.get("source") == PUBLIC_SOURCE:
                details.append(html.Small("Public game lines from odds-fetcher. For props and alternates, select Full markets."))
            else:
                players = {row["subject"] for row in snapshot["rows"] if row["market_key"].startswith("player_")}
                details.append(html.Small(f"{len(snapshot['rows'])} selections · {len(players)} players"))
            if missing and isinstance(package, dict):
                labels = [package.get(key, (None, key))[1] for key in missing]
                details.append(html.Details([
                    html.Summary(f"{len(missing)} requested markets unavailable"),
                    html.Small("No current prices for " + ", ".join(labels) + "."),
                ], className="snapshot-coverage"))
        details.append(html.Small(f"Saved in {directory}", title=snapshot.get("csv_file", "Saved locally")))
        # A response for a snapshot can arrive after a different tab was clicked.
        return tabs, no_update if value==previous else value, details, scope

    @app.callback(Output("market-applied-criteria", "data"), Output("market-criteria-status", "children"),
                  Output("market-category", "value", allow_duplicate=True),
                  Input("market-apply-criteria", "n_clicks"), State("market-probability-threshold", "value"),
                  State("market-edge-threshold", "value"), State("market-category", "value"), prevent_initial_call=True)
    def apply_market_criteria(clicks, probability, edge, category):
        if not clicks:raise PreventUpdate
        try:criteria=criteria_values(probability,edge)
        except ValueError as exc:return no_update,str(exc),no_update
        return criteria, (
            f"Applied to all calculated selections: estimated probability > {probability:g}% and Edge > {edge:g} percentage points. Player tabs and Game Lines use their selected forecast methods."), no_update if category else FILTER_CATEGORY

    prompt_fields,threshold_fields=quick_methods.pattern_fields('market')

    def prompt_scope(location):
        game_id = market_game_id(location)
        if market_bookmaker(location)=='draftkings':
            game_id = 'draftkings:'+game_id
        return quick_methods.scope('market',market_game_sport(location),game_id)


    @scoped_callback(app,'market',Output('market-quick-prompts','children'),Input('market-quick-prompts-panel','open'),
                  Input('market-url','hash'),Input('market-snapshot','value'),Input('market-category','value'),
                  Input('workspace-page','value'))
    def quick_prompt_methods(opened,location_hash,selection,category,page):
        if ctx.triggered_id=='market-quick-prompts-panel' and not opened:return no_update
        if not opened or page!='market' or category!=FILTER_CATEGORY or not market_game_id(location_hash):return []
        snapshot=saved_snapshot(location_hash,selection)
        return quick_methods.controls('market',(snapshot or {}).get('rows',[]),
            prompt_scope(location_hash))

    @app.callback(Output('mispricing-request','data'),Output('market-quick-status','children'),
                  Input('market-quick-filter','n_clicks'),State('market-quick-probability','value'),State('market-quick-edge','value'),
                  State('market-quick-game-methods','value'),State('market-quick-player-methods','value'),
                  State('market-url','hash'),State('market-snapshot','value'),
                  State(prompt_fields,'value'),State(prompt_fields,'id'),State('mispricing-forecast-history','data'),
                  State(threshold_fields,'value'),State(threshold_fields,'id'),State('market-quick-all-defaults','value'),
                  prevent_initial_call=True)
    def request_quick_filter(clicks,probability,edge,methods,player_methods,location_hash,selection,prompt_values=None,prompt_ids=None,
                             previous_history=None,prompt_thresholds=None,threshold_ids=None,use_defaults=None):
        if not clicks:raise PreventUpdate
        try:
            criteria=criteria_values(probability,edge)
            methods,player_methods=selected_methods(methods,player_methods,market_game_sport(location_hash))
            if not market_game_id(location_hash) or not selection:
                raise ValueError('Choose a saved game snapshot before using Quick Filtering.')
            overrides=quick_methods.settings(prompt_values,prompt_ids,prompt_thresholds,threshold_ids,use_defaults,
                prompt_scope(location_hash))
            request={**filter_context(location_hash,selection,methods,player_methods,criteria),**overrides,'sequence':clicks}
            if has_request_context():
                snapshot = filtering_snapshot(location_hash, selection)
                owner = quick_filter_monitor.owner()
                job, _, _, error = start_filter(snapshot, request, previous_history, refresh=True, owner=owner)
                if error:
                    raise DataSourceError(error)
                request = {**request, 'job':job}
                request = filter_jobs.tasks.track(owner,job,('market',location_hash,selection),request,
                    provider=SPORTSBOOK_NAMES[market_bookmaker(location_hash)],sport=snapshot['sport'],matchup=snapshot['away_team']+' at '+snapshot['home_team'],
                    methods=quick_methods.referenced_methods(methods,player_methods,overrides.get('prompt_methods',{})))
            return request, ''
        except (DataSourceError,OSError,ValueError) as exc:
            return no_update,quick_visibility.status(str(exc),location_hash,selection,clicks)

    @scoped_callback(app,'market',Output("player-forecast-method", "options"), Output("player-forecast-method", "value"),
                  Input("market-url", "hash"), State("player-forecast-method", "value"),State('market-return','data'))
    def player_forecast_methods(location_hash, previous,market_return=None):
        sport=market_game_sport(location_hash)
        if not sport:return no_update,no_update
        supported=quick_methods.player_methods(sport)
        saved=remembered_market(market_return,sport,location_hash)
        if saved and saved.get('player_method') in supported:previous=saved['player_method']
        return quick_methods.player_options(sport,detailed=True),previous if previous in supported else 'WHP'

    @scoped_callback(app,'market',Output("game-forecast-history", "children"), Output("player-forecast-history", "children"),
                  Input("market-forecast-history", "data"), Input("market-url", "hash"),
                  Input("market-snapshot", "value"), Input("market-forecast-method", "value"),
                  Input("player-forecast-method", "value"),Input('mispricing-forecast-history','data'))
    def forecast_history(history, location_hash, selection, game_method, player_method,quick_history=None):
        current = history if history and history.get("context") == [location_hash, selection] else {}
        quick=quick_history if quick_history and quick_history.get('context')==[location_hash,selection] else {}
        current={**current,'game':{**quick.get('game',{}),**current.get('game',{})},
                 'player':{**quick.get('player',{}),**current.get('player',{})}}
        def label(kind, method, prefix):
            if not selection:
                return prefix + "No saved snapshot selected"
            if current.get('pending') and ((current.get('view_key') or [None])[0]=='Game')==(kind=='game'):
                return prefix + 'Calculating…'
            record = current.get(kind, {}).get(method)
            if record is None:
                return prefix + ("Calculating…" if current.get('pending') else "Not calculated yet")
            try:
                last = date.fromisoformat(record["latest_date"]).strftime("%m/%d/%Y")
            except (ValueError, TypeError, KeyError):
                return prefix + "Unavailable"
            if kind == "player":
                last += " · " + record["category"] + ("" if record["category"]=='All player props' else " markets")
            return prefix + last
        return (label("game", game_method or "PPP", "Latest historical game used: "),
                label("player", player_method or "WHP", "Latest historical performance used: "))

    # Imported model code belongs to the current app process. Its data and
    # availability revisions are still checked when submitting a forecast.
    model_sources = []
    for path in sorted((PROJECT_DIRECTORY / 'models').rglob('*.py')):
        stat = path.stat()
        model_sources.append((str(path), stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns))
    model_code = request_key(model_sources)

    def forecast_environment(sport):
        revisions = [model_code]
        if sport in {'NBA','NFL'}:revisions.append(availability_service.revision(sport))
        if sport=='NCAAF':revisions+=forecast_revision(ncaaf_model_data,sport)
        return revisions,int(time()//300)

    def has_game_lines(snapshot):
        return any(row['market_key'] in {'alternate_spreads','alternate_totals','team_totals'} for row in snapshot['rows'])

    def forecast_snapshot_key(snapshot,game=False):
        if game:
            # Native game engines fit team history and ignore the individual
            # quoted lines. Retain both timestamps for snapshot diagnostics.
            return request_key([*(snapshot.get(key) for key in ('sport','game_id','home_team','away_team',
                    'pulled_at','commence_time')), snapshot.get('game'), has_game_lines(snapshot)])
        return request_key({key:value for key,value in snapshot.items() if key!='raw_response'})

    def forecast_method_revision(sport,method,environment=None):
        source=player_services[method] if method in player_services else game_services[sport][method]
        common,epoch=forecast_environment(sport) if environment is None else environment
        parameters=[repr(getattr(source,'config',None)),repr(getattr(source,'scenarios',None)),
                    repr(getattr(getattr(source,'model',None),'config',None))]
        return [method,POLICY_VERSION,forecast_revision(source,sport),common,parameters,epoch]

    def forecast_identity(snapshot,method,category=None,*,environment=None,snapshot_keys=None):
        sport=snapshot['sport']
        source=player_services[method] if method in player_services else game_services[sport][method]
        game=type(source) in (PPPMarketService,EPAMarketService,ELOMarketService,
                              NBAPPPMarketService,NBAEPAMarketService,NBAELOMarketService,NBAPaceMarketService,
                              NBAAdjustedEfficiencyMarketService,NBAFourFactorsMarketService,NCAAFMarketForecastService)
        scope=forecast_snapshot_key(snapshot,game) if snapshot_keys is None else snapshot_keys[game]
        return request_key([forecast_method_revision(sport,method,environment),category,scope])

    def market_forecast(snapshot,method,category,calculate):
        key=forecast_identity(snapshot,method,category)
        def display():
            return injury_report.with_report(data,snapshot,calculate(),method=method)
        if snapshot['sport']=='NBA':
            with saved_nba_history():
                return filter_jobs.forecast(key,display)
        return filter_jobs.forecast(key,display if snapshot['sport']=='NFL' else calculate)

    def forecast_player_markets(snapshot,player_method,category=None):
        if player_method not in quick_methods.player_methods(snapshot['sport']):
            return None,'Choose a player forecast method available for this sport.',{}
        scope=category if player_method=='WHP' else None
        return market_forecast(snapshot,player_method,scope,lambda:calculate_player_markets(snapshot,player_method,scope))

    def calculate_player_markets(snapshot,player_method,category=None):
        forecast,error=None,None
        notices=[]
        rows=[row for row in snapshot['rows'] if row['market_key'].startswith('player_') and
              (category is None or row['group']==category)]
        if not rows:return None,None,{'latest_date':None,'category':'All player props' if category is None else category}
        try:
            player_source=player_services[player_method]
            refresh_live_history(snapshot,player_source)
            if snapshot['sport']=='NCAAF':
                notices=ncaaf_model_data.forecast_players(snapshot,rows,team_totals=player_method!='WHP')
            if player_method!='WHP':
                # One joint game forecast preserves the same simulated volumes
                # and player correlations across tabs and the cross-market filter.
                forecast=player_source.forecast(snapshot)
            else:
                forecast=player_source.forecast({**snapshot,'rows':rows})
            forecast=availability_service.apply(snapshot,forecast,player_method)
        except (DataSourceError,OSError,ValueError) as exc:
            error=str(exc)
            if 'No saved player history.' in error:
                error='Player estimates are unavailable because no saved historical player data is available.'
        if notices and (error or not forecast or not forecast.forecasts):
            error=' '.join([error or 'No eligible player estimates from saved history.',*notices])
        dates=[item.diagnostics.get('last_game_date') for item in forecast.forecasts.values()] if forecast else []
        dates=[value for value in dates if value]
        metadata=dict(latest_date=max(dates) if dates else None,category='All player props' if category is None else category)
        if notices:metadata['source_notices']=notices
        return forecast,error,metadata

    def forecast_game_markets(snapshot,method):
        return market_forecast(snapshot,method,None,lambda:calculate_game_markets(snapshot,method))

    def calculate_game_markets(snapshot,method):
        if not has_game_lines(snapshot):return None,None
        try:
            service=game_services[snapshot['sport']][method]
            return availability_service.apply(snapshot,service.forecast(snapshot),method),None
        except (DataSourceError,OSError,ValueError) as exc:return None,str(exc)

    def filtering_snapshot(location_hash, selection):
        snapshot = saved_snapshot(location_hash, selection)
        if not snapshot:
            raise ValueError('That saved snapshot is unavailable. Choose a snapshot and run Quick Filtering again.')
        return {**snapshot, 'sport':market_game_sport(location_hash)}

    def calculate_filter(snapshot, request, previous_history, report=None, *, previous_scan=None):
        location_hash, selection = request['location'], request['snapshot']
        methods, player_methods = request['game_method'], request['player_method']
        criteria, overrides = request['criteria'], request.get('prompt_methods', {})
        if report:report(5,'Preparing saved quotes and forecast methods')
        assignments=quick_methods.plan(snapshot['rows'],methods,player_methods,overrides)
        needed={method for choices in assignments.values() for method in choices}
        game_methods=[method for method in quick_methods.game_methods(snapshot['sport']) if method in needed]
        chosen_players=[method for method in quick_methods.player_methods(snapshot['sport']) if method in needed]
        sport=snapshot['sport']
        provider = SPORTSBOOK_NAMES[market_bookmaker(location_hash)]
        nba_fanduel = sport == 'NBA' and provider == 'FanDuel'
        revisions,epoch=forecast_environment(sport)
        quote_key=forecast_snapshot_key(snapshot)
        source=current_analysis_snapshot(snapshot)
        live_cutoff=source is not snapshot
        # Archived college scans may gain missing inputs after the source cooldown.
        method_environment=(revisions,epoch if live_cutoff or sport=='NCAAF' else None)
        if not previous_scan or previous_scan['quote_key'] != quote_key or previous_scan['epoch'] != epoch:
            previous_scan = {}

        def evaluate(method,player):
            key=request_key(['sportsbook-method',provider,quote_key,live_cutoff,forecast_method_revision(sport,method,method_environment)])
            if previous_scan.get('method_keys',{}).get(method)==key:
                cached=previous_scan.get('unavailable',{}).get(method)
                if cached is not None:
                    ranking,record=cached
                    return ranking,record,key
            def calculate():
                quotes={**snapshot,'rows':[row for row in snapshot['rows'] if row['market_key'].startswith('player_')==player]}
                if player:
                    record=forecast_player_markets(source,method)
                    ranking=rank_markets(quotes,None,record[0],ALL_PROBABILITIES,player_method=method)
                else:
                    record=forecast_game_markets(source,method)
                    ranking=rank_markets(quotes,record[0],None,ALL_PROBABILITIES,method)
                return ranking,record
            ranking, record = filter_jobs.tasks.evaluate_method(key,calculate,lambda result:not result[1][1])
            return ranking, record, key

        tasks={method:lambda method=method:evaluate(method,False) for method in game_methods}
        tasks.update({method:lambda method=method:evaluate(method,True) for method in chosen_players})
        evaluated=run_forecasts(tasks,sport,report,use_saved_history=True)
        if report:report(85,'Applying thresholds and ranking selections')
        rankings={method:result[0] for method,result in evaluated.items()}
        forecasts={method:result[1] for method,result in evaluated.items()}
        ranked=quick_methods.consensus(rankings,assignments,snapshot['rows'],criteria,
            lambda item:(item['row']['market_key'],item['row']['subject'],item['row']['selection'],str(item['row']['line'])),
            consensus_rankings,prompt_criteria=request.get('prompt_criteria'))
        if nba_fanduel:
            ranked['probability_policy'] = nba_quick_probability.FORECAST_POLICY
        if sport == 'NBA':
            prioritize_probability(ranked, criteria)
        context=[location_hash,selection]
        previous=previous_history if previous_history and previous_history.get('context')==context else {}
        history=dict(context=context,filter_key=request,game=dict(previous.get('game',{})),player=dict(previous.get('player',{})),weighting_policy=POLICY_VERSION)
        for method in game_methods:
            forecast=forecasts[method][0]
            history['game'][method]={'latest_date':forecast.diagnostics.get('last_game_date') if forecast else None}
        for method in chosen_players:history['player'][method]=forecasts[method][2]
        errors=[f'{method} forecast: {record[1]}' for method,record in forecasts.items() if record[1]]
        if sport=='NCAAF' and ranked['evaluated'] and not any('HTTP 429' in error for error in errors):
            notices=[notice for method in chosen_players for notice in forecasts[method][2].get('source_notices',[])]
            notices.extend(notice for method in game_methods if forecasts[method][0]
                           for notice in forecasts[method][0].diagnostics.get('source_notices',[]))
            if any('HTTP 429' in notice for notice in notices):
                errors.append('CollegeFootballData returned HTTP 429. This scan used the saved history that was available.')
        sources=[record[0] for record in forecasts.values()]
        ranked['injury_report']=injury_report.from_forecasts(*sources)
        injury_report.annotate(ranked)
        if not ranked['injury_report']:
            injuries=availability_note(*sources)
            if injuries:errors.append(injuries)
        if hasattr(filtered_results_service,'attach_history'):
            filtered_results_service.attach_history(source,ranked,criteria,provider,quote_time=snapshot.get('pulled_at'))
        if completed_scan(ranked):
            if report:report(95,'Saving filtered selections')
            try:
                filtered_results_service.save(snapshot,ranked,criteria,provider=provider,request=request)
            except (DataSourceError,OSError,ValueError) as exc:
                errors.append('Quick Filtering completed, but its report was not saved: '+str(exc))
        elif report:
            report(100,'No quotes could be evaluated.')
        result=mispricing_results(snapshot,ranked,criteria,errors,
            player_forecasts={method:forecasts[method][0] for method in chosen_players})
        evaluation = dict(
            quote_key=quote_key,
            epoch=epoch,
            method_keys={name:key for name,(_,_,key) in evaluated.items()},
            unavailable={name:(ranking,record) for name,(ranking,record,_) in evaluated.items() if record[1]},
        )
        return quick_visibility.scoped(result,location_hash,selection,request.get('sequence')),history,evaluation

    def start_filter(snapshot, request, previous_history, *, refresh, owner=None):
        environment=forecast_environment(snapshot['sport'])
        snapshot_keys={game:forecast_snapshot_key(snapshot,game) for game in (False,True)}
        methods=quick_methods.referenced_methods(request['game_method'],request['player_method'],request.get('prompt_methods',{}))
        identities=[forecast_identity(snapshot,method,environment=environment,snapshot_keys=snapshot_keys) for method in methods]
        job=request_key([owner,{key:value for key,value in request.items() if key!='sequence'},identities])
        prior=filter_jobs.tasks.latest(owner,('market',request['location'],request['snapshot']))
        previous_scan=None
        if prior and any(prior.get(key)!=request.get(key) for key in ('criteria','prompt_criteria')) and all(
            prior.get(key)==request.get(key) for key in ('game_method','player_method','prompt_methods')
        ):
            state=filter_jobs.tasks.queue.state(prior['job'])
            if not state['pending'] and not state['error']:
                complete=filter_jobs.tasks.peek(prior['job'])
                if complete is not None:
                    previous_scan=complete[2]
        result,pending,error=filter_jobs.tasks.scan(job,lambda report:calculate_filter(
            snapshot,request,previous_history,report,previous_scan=previous_scan),refresh=refresh,force=refresh)
        return job,result,pending,error

    @scoped_callback(app,'market',Output('mispricing-results','children'),Output('mispricing-forecast-history','data'),
                  Input('mispricing-request','data'),Input('market-category','value'),Input('market-url','hash'),
                  Input('market-snapshot','value'),Input('market-quick-game-methods','value'),Input('market-quick-player-methods','value'),
                  Input('market-quick-probability','value'),Input('market-quick-edge','value'),
                  State('mispricing-forecast-history','data'),State('workspace-page','value'),
                  Input(prompt_fields,'value'),State(prompt_fields,'id'),Input('market-quick-poll','n_intervals'),
                  Input('quick-monitor-completions','data'),Input(threshold_fields,'value'),State(threshold_fields,'id'),
                  Input('market-quick-all-defaults','value'),prevent_initial_call=True)
    def quick_filter_markets(request,category,location_hash,selection,methods,player_methods,probability,edge,previous_history,
                             page=None,prompt_values=None,prompt_ids=None,_quick_tick=None,completions=None,
                             prompt_thresholds=None,threshold_ids=None,use_defaults=None):
        if (page is not None and page!='market') or not market_game_id(location_hash):raise PreventUpdate
        triggered = set(getattr(ctx, 'triggered_prop_ids', {})) if page is not None else set()
        monitor_only = triggered == {'quick-monitor-completions.data'}
        restored = None
        if category==FILTER_CATEGORY and [(request or {}).get('location'),(request or {}).get('snapshot')]!=[location_hash,selection]:
            restored = filter_jobs.tasks.latest(quick_filter_monitor.owner(),('market',location_hash,selection))
            if restored:
                request = restored
        if monitor_only:
            if (category != FILTER_CATEGORY or not quick_filter_monitor.completed_run(request,completions)
                    or [request.get('location'), request.get('snapshot')] != [location_hash, selection]):
                raise PreventUpdate
            if previous_history and previous_history.get('completed') and previous_history.get('filter_key') == request:
                raise PreventUpdate
        sequence=(request or {}).get('sequence')
        def in_scope(content):return quick_visibility.scoped(content,location_hash,selection,sequence)
        prompt=in_scope(html.P(quick_visibility.PROMPTS['market'],className='saved-market-empty'))
        def changed_selection():
            if page is None:return prompt,no_update
            previous=previous_history if previous_history and previous_history.get('context')==[location_hash,selection] else {}
            return prompt,dict(previous,context=[location_hash,selection],pending=False,completed=False)
        if category!=FILTER_CATEGORY:return prompt,no_update
        # Mounting or editing the per-prompt selectors only changes controls.
        # Fitting starts when the button publishes a new request.
        explicit=page is not None and (ctx.triggered_id=='mispricing-request' or
                                       'mispricing-request.data' in triggered)
        if page is not None and isinstance(ctx.triggered_id,dict) and not explicit:return changed_selection()
        if not restored:
            try:
                methods,player_methods=selected_methods(methods,player_methods,market_game_sport(location_hash))
                criteria=criteria_values(probability,edge)
                overrides=quick_methods.settings(prompt_values,prompt_ids,prompt_thresholds,threshold_ids,use_defaults,
                    prompt_scope(location_hash))
            except ValueError:return changed_selection()
            expected=filter_context(location_hash,selection,methods,player_methods,criteria)
            if any((request or {}).get(key,{})!=overrides.get(key,{}) for key in ('prompt_methods','prompt_criteria')):
                return changed_selection()
            if not request or any(request.get(key)!=value for key,value in expected.items()):return changed_selection()
        if (page is not None and ctx.triggered_id in {'market-url','nav-market'} and previous_history
                and previous_history.get('context')==[location_hash,selection] and previous_history.get('filter_key')==request):
            return no_update,no_update

        def pending_view(history,progress):
            update=no_update if history is previous_history and history.get('progress')==progress['percent'] else dict(
                history,progress=progress['percent'])
            return in_scope(quick_progress(progress,'market',job=history.get('job'),run=request.get('run'))),update

        def completed_view(result):
            return in_scope(copy(result[0])),{**result[1],'filter_key':request,'pending':False,'completed':True}

        if page is not None and ctx.triggered_id=='market-quick-poll' and previous_history and previous_history.get('filter_key')==request:
            job=previous_history.get('job')
            if job:
                state=filter_jobs.tasks.queue.state(job)
                if state['pending']:return pending_view(previous_history,filter_jobs.tasks.progress(job))
                if state['error']:return in_scope(html.P(state['error'],className='mispricing-error')),dict(previous_history,pending=False)
                result=filter_jobs.tasks.peek(job)
                if result is not None:return completed_view(result)
                return in_scope(html.P('This result expired. Run Quick Filtering again.',className='mispricing-error')),dict(previous_history,pending=False)
        job=request.get('job')
        if job:
            state=filter_jobs.tasks.queue.state(job)
            pending,error=state['pending'],state['error']
            result=filter_jobs.tasks.peek(job)
        else:
            try:
                snapshot=filtering_snapshot(location_hash,selection)
            except ValueError as exc:
                return in_scope(html.P(str(exc),className='saved-market-empty')),no_update
            if page is None:return calculate_filter(snapshot,request,previous_history)[:2]
            job,result,pending,error=start_filter(snapshot,request,previous_history,refresh=explicit)
        if result is not None and not pending and not error:return completed_view(result)
        history=dict(context=[location_hash,selection],filter_key=request,pending=pending,job=job)
        if error:return in_scope(html.P(error,className='mispricing-error')),history
        if not pending:return in_scope(html.P('This result expired. Run Quick Filtering again.',className='mispricing-error')),history
        return pending_view(history,filter_jobs.tasks.progress(job))

    app.clientside_callback("""function(page,category,history,location,selection){
        const pending=page==='market'&&category==='Mispricing'&&history?.pending&&
            history.context?.[0]===location&&history.context?.[1]===selection;
        return [!pending||history.filter_key?.run!=null,!!pending];} """,
        Output('market-quick-poll','disabled'),Output('market-quick-filter','disabled'),
        Input('workspace-page','value'),Input('market-category','value'),Input('mispricing-forecast-history','data'),
        Input('market-url','hash'),Input('market-snapshot','value'))


    @scoped_callback(app,'market',Output("saved-market-sections", "children"), Output("market-forecast-history", "data"),
                  Input("market-category", "value"),
                  Input("market-snapshot", "value"), Input("market-url", "hash"), Input("market-applied-criteria", "data"),
                  Input("market-forecast-method", "value"), Input("player-forecast-method", "value"),
                  State("market-forecast-history", "data"),State('workspace-page','value'),Input('market-model-poll','n_intervals'),Input('history-update-poll','n_intervals'))
    def show_saved_markets(category, selection, location_hash, criteria, method, player_method, previous_history,page=None,_model_tick=None,_history_tick=None):
        from app.sections.markets import prop_probability
        if (page is not None and page!='market') or not market_game_id(location_hash):raise PreventUpdate
        if category is None:
            raise PreventUpdate
        if category in {FILTER_CATEGORY,ADDITIONAL_INFORMATION}:return [],no_update
        method = method or "PPP"
        if method not in quick_methods.game_methods(market_game_sport(location_hash)):
            raise PreventUpdate
        context = [location_hash, selection]
        previous = previous_history if previous_history and previous_history.get("context") == context else {}
        view_key=[category,method,player_method,criteria,POLICY_VERSION]
        trigger = ctx.triggered_id if page is not None else None
        same_view = previous.get('view_key') == view_key
        pending_job = previous.get('job') if same_view and previous.get('pending') else None
        polling = trigger in {'market-model-poll', 'history-update-poll'}
        if polling and pending_job and market_page_tasks.queue.state(pending_job)['pending']:
            # Polling a running fit needs no snapshot reads, filesystem scans,
            # hashes or quote/accordion reconstruction.
            return no_update,no_update
        if trigger in {'market-url','nav-market'} and same_view and not previous.get('pending'):
            return no_update,no_update
        history = {"context": context, "view_key":view_key,"game": dict(previous.get("game", {})), "player": dict(previous.get("player", {}))}
        snapshot = saved_snapshot(location_hash, selection)
        if not snapshot:
            return html.P("Use the pull button above to download this game's first snapshot.", className="saved-market-empty"), history
        if not snapshot["rows"]:
            return html.P(f"The saved response contains no {SPORTSBOOK_NAMES[market_bookmaker(location_hash)]} selections.", className="saved-market-empty"), history
        snapshot = {**snapshot, "sport": market_game_sport(location_hash)}
        player_method=player_method or 'WHP'
        if category!='Game' and player_method not in quick_methods.player_methods(snapshot['sport']):raise PreventUpdate
        def calculate_view():
            if category!='Game':return forecast_player_markets(snapshot,player_method,category)
            forecast,error=forecast_game_markets(snapshot,method)
            return forecast,error,{'latest_date':forecast.diagnostics.get('last_game_date') if forecast else None}
        if page is not None:
            # Highlight thresholds and the other market type's method do not
            # change a forecast. Reuse the exact saved-snapshot calculation.
            # Preparing a cold forecast can itself create input files. Finish
            # that job rather than submitting another one on every poll.
            if polling and pending_job:
                key = pending_job
            else:
                forecast_scope=['game',method] if category=='Game' else ['player',player_method,category if player_method=='WHP' else 'all']
                source = game_services[snapshot['sport']][method] if category == 'Game' else player_services[player_method]
                revision=forecast_revision(source,snapshot['sport'])
                if snapshot['sport'] in {'NBA','NFL'}:revision.append(availability_service.revision(snapshot['sport']))
                if snapshot['sport']=='NCAAF' and category!='Game':revision+=forecast_revision(ncaaf_model_data,'NCAAF')
                forecast_input = {name: value for name, value in snapshot.items() if name != 'raw_response'}
                key=hashlib.sha256(json.dumps([context,forecast_scope,POLICY_VERSION,revision,forecast_input],
                                             sort_keys=True).encode()).hexdigest()
            if (trigger == 'history-update-poll' and same_view and key == previous.get('job')
                    and previous.get('rendered') and not previous.get('pending') and not previous.get('error')
                    and market_page_tasks.peek(key) is not None):
                return no_update, no_update
            resume=previous.get('pending') and previous.get('job')==key
            calculated,pending,error=market_page_tasks.read(key,calculate_view)
            history.update(pending=pending,job=key,error=error)
            if pending and previous.get('view_key')==view_key and previous.get('rendered'):
                history.update(rendered=True,keep_visible=True)
                return no_update,history
            if pending and resume and trigger=='market-model-poll':return no_update,no_update
            if pending or calculated is None:
                return market_sections(snapshot,category,model_error=error,method=player_method if category!='Game' else method,
                    criteria=criteria,loading=pending,prop_context=[*context,category]),history
            forecast,model_error,record=calculated
        else:forecast,model_error,record=calculate_view()
        if category != "Game":
            record={**record,'category':category,'fit':prop_probability.remember_fit(forecast)}
            history['player'][player_method]=record
            history['rendered']=True
            return market_sections(snapshot, category, forecast, model_error, criteria, player_method,
                                   prop_context=[*context,category] if page is not None else None), history
        history['game'][method]=record
        history['rendered']=True
        return market_sections(snapshot, category, forecast, model_error, criteria, method), history

    app.clientside_callback('''function(request,history,hash,snapshot,category,method,page,previous){
        const no=window.dash_clientside.no_update, scope=request?.context;
        if(page!=='market'||!scope||scope[0]!==hash||scope[1]!==snapshot||scope[2]!==category)
            return [no,{display:'none'}];
        const matching=history?.context?.[0]===hash&&history.context[1]===snapshot&&
            history.view_key?.[0]===category&&history.view_key?.[2]===method;
        const revision=JSON.stringify([request.click,method,matching,matching&&!!history.pending,
            matching?history.player?.[method]?.fit||null:null]);
        return [revision===previous?no:revision,{}];
    }''',Output('market-prop-request','data-model-revision'),Output('market-prop-result','style'),
        Input('market-prop-request','data-selection'),Input('market-forecast-history','data'),Input('market-url','hash'),
        Input('market-snapshot','value'),Input('market-category','value'),Input('player-forecast-method','value'),
        Input('workspace-page','value'),State('market-prop-request','data-model-revision'))

    @app.callback(Output('market-prop-result','children'),State('market-prop-request','data-selection'),
        State('market-forecast-history','data'),State('market-url','hash'),State('market-snapshot','value'),
        State('market-category','value'),State('player-forecast-method','value'),State('workspace-page','value'),
        Input('market-prop-request','data-model-revision'),
        prevent_initial_call=True)
    def market_prop_probabilities(request,history,location,selection,category,method,page,_revision=None):
        from app.sections.markets import prop_probability
        from app.sections.markets.market_view import player_probability_chart
        if not request:raise PreventUpdate
        if (page!='market' or not market_game_id(location) or category in {'Game',FILTER_CATEGORY,ADDITIONAL_INFORMATION}
                or request.get('context')!=[location,selection,category]):
            return None
        method=method or 'WHP'
        snapshot=saved_snapshot(location,selection)
        if not snapshot:
            return prop_probability.clicked(prop_probability.message('The saved snapshot is unavailable.'),request)
        history=history or {}
        scope=history.get('view_key') or []
        matching=history.get('context')==[location,selection] and scope[:1]==[category] and scope[2:3]==[method]
        waiting=not matching or history.get('pending',False)
        record=(history.get('player') or {}).get(method,{})
        fit=prop_probability.stored_fit(record.get('fit')) if matching and record.get('category')==category else None
        if fit is None and matching and not waiting and history.get('job'):
            cached=market_page_tasks.peek(history['job'])
            if cached:fit=cached[0]
        content=player_probability_chart(snapshot,request['key'],{method:fit},waiting=waiting)
        return prop_probability.clicked(content,request)

    def exchange_source_revision(game,method,player_method):
        sport=game['sport']
        return [forecast_revision(game_services[sport][method],sport),
                forecast_revision(player_services[player_method],sport)]

    register_parlay(app, saved_snapshot, forecast_game_markets, forecast_player_markets)
    return forecast_game_markets, forecast_player_markets, exchange_source_revision, forecast_method_revision

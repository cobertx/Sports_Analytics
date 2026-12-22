"""Isolated navigation, quote collection and forecast callbacks for Market Summary."""
from concurrent.futures import ThreadPoolExecutor
import json
from time import time
from uuid import uuid4

from app.shell.navigation import scoped_callback,register_visibility,summary_visibility

from dash import ALL,Input,Output,State,ctx,html,no_update,set_props
from dash.exceptions import PreventUpdate
from flask import has_request_context

from sports_analytics.data import DataSourceError,SOURCES
from sports_analytics.display_time import format_eastern
from app.sections.markets.market_view import game_header, criteria_match
from sports_analytics.nfl_markets import DEDICATED_SPORTSBOOKS
from app.sections.markets.mispricing import criteria_values
from app.sections.markets.quick_methods import game_methods,player_methods,register_controls
from sports_analytics.filter_jobs import request_key
from sports_analytics.availability import revision as availability_revision
from sports_analytics.summary_quote_jobs import SummaryQuoteJobs
from sports_analytics import market_summary as analysis
from app.sections.market_summary import market_summary_view as view
from app.sections.market_summary import summary_probability
from app.sections.information.availability_view import injury_cards
from app.sections.market_summary import arbitrage_view
from app.sections.markets import prop_probability, quick_visibility


def attempt(function):
    try:return function(),None
    except (DataSourceError,OSError,ValueError,TypeError) as exc:return None,str(exc)


def quote_version(sport,game,providers):
    """Forecast inputs, excluding refresh notices and other presentation state."""
    transient={'notices','updating','page_pending','saved'}
    return request_key([sport,game,[[p,r.get('game'),
        {k:v for k,v in r['snapshot'].items() if k not in transient} if r.get('snapshot') else None]
        for p,r in sorted(providers.items())]])


def register(app,schedule,markets,kalshi,polymarket,game_forecast,player_forecast,pages=None,tasks=None,source_revision=None,*,
             draftkings=None,betmgm=None,quick_jobs=None,method_revision=None,filtered_results=None):
    register_controls(app,'summary',single='summary-game-method',player_single='summary-player-method')
    quote_jobs=SummaryQuoteJobs()
    arbitrage_view.register(app, quote_jobs)
    books={'FanDuel':markets,'DraftKings':draftkings or {},'BetMGM':betmgm or {}}
    from app.sections.market_summary.summary_filter_callbacks import register as register_quick
    quick_chart_result=register_quick(app,quote_jobs,game_forecast,player_forecast,source_revision,quick_jobs,
                                      method_revision=method_revision,filtered_results=filtered_results)
    costs={provider:{sport:view.pull_estimate(sport,provider) for sport in SOURCES} for provider in books}
    app.clientside_callback("""function(sport,saved){
        return window.dash_clientside.market_navigation.href(saved,sport,'draftkings');
    }""",Output('draftkings-page-link','href'),Input('sport','value'),Input('market-return','data'))
    for mode in DEDICATED_SPORTSBOOKS:
        if mode=='draftkings':continue
        app.clientside_callback("function(sport){return '#'+sport.toLowerCase()+'-"+mode+"-market';}",
            Output(mode+'-page-link','href'),Input('sport','value'))
    app.clientside_callback("function(sport){return '#'+sport.toLowerCase()+'-arbitrage-opportunities';}",
                            Output('arbitrage-page-link','href'),Input('sport','value'))
    app.clientside_callback('''function(page,sport,selected,catalog,bundle,hash){
        const costs='''+json.dumps(costs)+''';
        const mode=window.dash_clientside.market_transition.summary_mode(hash);
        const valid=page==='market-summary'&&catalog?.sport===sport&&(catalog.mode||'summary')===mode&&
            (catalog.games||[]).some(game=>String(game.id)===selected);
        const current=valid&&bundle?.sport===sport&&(bundle.mode||'summary')===mode&&String(bundle.game?.id)===selected;
        const disabled=[],labels=[];
        for(const provider of '''+json.dumps(analysis.PROVIDERS)+'''){
            const record=current?bundle.providers?.[provider]:null,snapshot=record?.snapshot;
            const count=snapshot?.row_count??(snapshot?.rows||[]).length,markets=count===1?'market':'markets';
            const matched=Object.hasOwn(costs,provider)||!!record?.game;
            disabled.push(!valid||!matched);
            labels.push(!valid?'Select a game':!current?'Checking source availability…':!matched?
                'No matching event · refresh upcoming games':record?.error?
                (count?'Pull failed · saved quotes shown':'Unavailable · ready to retry'):!snapshot?'No quotes loaded':
                snapshot.updating?(count?`${count} saved ${markets} · updating`:'Loading source quotes…'):
                count?`${count} ${markets} loaded`:'No markets returned');
        }
        return [...disabled,...labels,...Object.values(costs).map(book=>book[sport]||'Choose a sport to see the credit estimate')];
    }''',*[Output('summary-source-'+p.lower(),'disabled') for p in analysis.PROVIDERS],
        *[Output('summary-source-'+p.lower()+'-status','children') for p in analysis.PROVIDERS],
        *[Output('summary-source-'+p.lower()+'-cost','children') for p in books],
        Input('workspace-page','value'),Input('sport','value'),Input('summary-game','value'),
        Input('summary-catalog','data'),Input('summary-quotes','data'),Input('market-url','hash'))

    def stored_models(models):
        if not models:return None
        if 'rows' in models:return models
        cached=tasks.peek(models.get('job')) if tasks is not None and models.get('job') else None
        if not isinstance(cached,dict) or 'rows' not in cached:return None
        if any(cached.get(key)!=models.get(key) for key in ('bundle_id','method','player_method','weighting_policy','availability_revision')):
            return None
        return {**models,'rows':cached['rows'],'game_distributions':cached.get('game_distributions')}

    if tasks is not None:
        @scoped_callback(app,'market-summary',Output('summary-model-completed','data'),
            Input('summary-model-poll','n_intervals'),State('summary-models','data'),State('summary-game','value'),
            State('workspace-page','value'),State('sport','value'),State('summary-model-completed','data'),prevent_initial_call=True)
        def summary_model_poll(tick,models,selected,page,sport,previous):
            # Poll only the small job reference. Quote bundles and forecast rows
            # must never cross the browser boundary on each timer tick.
            if (page!='market-summary' or not models or not models.get('pending') or not models.get('job')
                    or models.get('sport')!=sport or models.get('game_id')!=selected):raise PreventUpdate
            job=models['job'];cached=tasks.peek(job);state=tasks.queue.state(job)
            if cached is None and state['pending']:raise PreventUpdate
            event=dict(job=job,status='complete' if cached is not None else 'error' if state['error'] else 'missing')
            if event==previous:raise PreventUpdate
            return event

    app.clientside_callback('''function(page,selected,catalog,quotes){
        return page!=='market-summary'||!((catalog&&catalog.updating)||(selected&&quotes&&quotes.updating));
    }''',Output('summary-cache-poll','disabled'),Input('workspace-page','value'),Input('summary-game','value'),
        Input('summary-catalog','data'),Input('summary-quotes','data'))
    register_visibility(app,summary_visibility,Output('market-summary-page','style'),Output('market-data-navigation','style'),
                  Output('market-data-navigation','className'),Output('market-summary-page-link','href'),
                  Output('market-summary-page-link','className'),Output('summary-credit-note','children'))

    @scoped_callback(app,'market-summary',Output('summary-catalog','data'),Output('summary-catalog-status','children'),
                  Input('workspace-page','value'),Input('sport','value'),Input('summary-days','value'),Input('summary-refresh','n_clicks'),
                  State('summary-catalog','data'),Input('summary-cache-poll','n_intervals'),Input('market-url','hash'),prevent_initial_call=True,
                  running=[(Output('summary-refresh','disabled'),True,False)])
    def summary_catalog(page,sport,days,clicks,previous,_cache_tick=None,location=None):
        if page!='market-summary' or sport not in SOURCES or days not in {7,14}:raise PreventUpdate
        mode=analysis.route_mode(location)
        refresh=ctx.triggered_id=='summary-refresh'
        polling=ctx.triggered_id=='summary-cache-poll'
        if polling and not (previous or {}).get('updating'):raise PreventUpdate
        if (not refresh and not polling and previous and [previous.get('sport'),previous.get('days')]==[sport,days]
                and previous.get('mode','summary')==mode
                and 0<=time()-previous.get('checked_at',0)<300):raise PreventUpdate
        def schedule_status(slate):
            if not slate:
                return 'Schedule unavailable. '
            if not slate.games and getattr(slate, 'updating', False):
                return 'Checking for upcoming games… '
            status=f'{len(slate.games)} upcoming games. '
            if getattr(slate, 'fetched_at', None):
                status+='Oldest schedule update '+format_eastern(slate.fetched_at)+'. '
            if getattr(slate, 'updating', False):
                status+='Checking for updates. '
            return status
        if mode in DEDICATED_SPORTSBOOKS:
            slate,error=attempt(lambda:schedule.load(sport,days,refresh=refresh,local_first=True))
            games=slate.games if slate else []
            return dict(sport=sport,days=days,games=games,mode=mode,checked_at=time(),updating=bool(getattr(slate,'updating',False))),[
                html.Span(schedule_status(slate)),html.Span(error or '')]
        def discover(name, service):
            cache=(pages or {}).get(name)
            if cache:
                return cache.catalogs.read(sport, days, refresh=refresh, poll=polling)
            return service.games(sport,days,refresh=refresh)
        with ThreadPoolExecutor(max_workers=3,thread_name_prefix='summary-games') as pool:
            tasks=[pool.submit(attempt,function) for function in
                   [lambda:schedule.load(sport,days,refresh=refresh,local_first=True),lambda:discover('Kalshi',kalshi),
                    lambda:discover('Polymarket',polymarket)]]
            (slate,error),(k_games,k_error),(p_games,p_error)=[task.result() for task in tasks]
        errors=[name+': '+message for name,message in [('ESPN schedule',error),('Kalshi',k_error),('Polymarket',p_error)] if message]
        games=slate.games if slate else []
        if slate and (slate.failed_days or slate.stale_days):errors.append('Some schedule dates have missing or saved coverage. Refresh the game list to retry.')
        updating=bool(getattr(slate,'updating',False) or (k_games or {}).get('updating') or (p_games or {}).get('updating'))
        record=dict(sport=sport,days=days,games=games,mode=mode,Kalshi=k_games,Polymarket=p_games,checked_at=time(),updating=updating)
        for name, catalog in [('Kalshi',k_games),('Polymarket',p_games)]:
            if (catalog or {}).get('pending'):
                errors.append('Checking '+name+' events…')
            elif catalog:
                errors.extend(name+' · '+message for message in catalog.get('notices', []))
        return record,[html.Span(schedule_status(slate)),*[html.Span(message+' ') for message in errors]]

    @app.callback(Output('summary-game','options'),Input('summary-catalog','data'),prevent_initial_call=True)
    def summary_options(catalog):
        games=(catalog or {}).get('games',[])
        return [dict(label=f"{format_eastern(game['start'])} · {game['away']['name']} at {game['home']['name']}",value=str(game['id'])) for game in games]

    # Select immediately in the browser. A catalog poll must not supersede an
    # in-flight server response containing the user's newer game-card click.
    app.clientside_callback('''function(catalog,clicks,back,hash,previous){
        const identities=new Set((catalog?.games||[]).map(game=>String(game.id)));
        const clicked=window.dash_clientside.callback_context.triggered_id;
        const mode=window.dash_clientside.market_transition.summary_mode(hash);
        const game=window.dash_clientside.market_transition.route(hash);
        if(clicked==='market-url'&&mode!==(catalog?.mode||'summary'))return null;
        if(game?.game&&['summary','betmgm'].includes(game.provider)){
            if(clicked==='summary-back'){
                window.location.hash=hash.split('?')[0];
                return null;
            }
            if((clicked==='market-url'||previous==null)&&game.sport===catalog?.sport&&
               mode===(catalog.mode||'summary')&&identities.has(game.game))return game.game;
        }
        if(clicked?.type==='summary-game-choice'&&(clicks||[]).some(Boolean)&&identities.has(clicked.game))return clicked.game;
        if(clicked==='summary-back'||previous!=null&&!identities.has(previous))return null;
        return window.dash_clientside.no_update;
    }''',Output('summary-game','value'),Input('summary-catalog','data'),
        Input({'type':'summary-game-choice','game':ALL},'n_clicks'),Input('summary-back','n_clicks'),Input('market-url','hash'),
        State('summary-game','value'),prevent_initial_call=True)

    @scoped_callback(app,'market-summary',Output('summary-game-cards','children'),Output('summary-game-cards','style'),
                  Output('summary-detail','style'),Output('summary-game-header','children'),
                  Input('summary-catalog','data'),Input('summary-game','value'),Input('workspace-page','value'),Input('sport','value'))
    def summary_selection(catalog,selected,page,sport):
        if page!='market-summary':raise PreventUpdate
        games=catalog.get('games',[]) if catalog and catalog.get('sport')==sport else []
        game=next((g for g in games if str(g['id'])==selected),None)
        mode=(catalog or {}).get('mode')
        provider='Arbitrage' if mode=='arbitrage' else DEDICATED_SPORTSBOOKS.get(mode, 'Market Summary')
        if game:return no_update,{'display':'none'},{'display':'block'},game_header(game,sport=sport,provider=provider)
        return view.cards(games,sport,provider),{}, {'display':'none'},''

    @app.callback(Output('summary-sportsbook-view','options'),Input('summary-quotes','data'),prevent_initial_call=True)
    def sportsbook_snapshot_options(bundle):
        options=[dict(label='Latest saved snapshot',value='latest')]
        mode=(bundle or {}).get('mode')
        provider=DEDICATED_SPORTSBOOKS.get(mode)
        if provider is None:return options
        service=books[provider].get(bundle['sport'])
        if service is None:return options
        selected=str(bundle['game']['id'])
        history,_=attempt(lambda:service.history(selected))
        options.extend(dict(label=format_eastern(snapshot['pulled_at']),value=f"{mode}|{selected}|{snapshot['pulled_at']}")
                       for snapshot in history or [])
        return options
    app.clientside_callback('''function(selected,hash,value){
        const client=window.dash_clientside,mode=client.market_transition.summary_mode(hash);
        const newGame=client.callback_context.triggered_id==='summary-game';
        const otherBook=mode!=='summary'&&value!=='latest'&&!value?.startsWith(mode+'|');
        return newGame||otherBook?'latest':client.no_update;
    }''',Output('summary-sportsbook-view','value'),Input('summary-game','value'),Input('market-url','hash'),
        State('summary-sportsbook-view','value'),prevent_initial_call=True)

    @scoped_callback(app,'market-summary',Output('summary-quotes','data'),Output('summary-quote-status','children'),
                  Input('summary-game','value'),Input('summary-catalog','data'),Input('summary-pull','n_clicks'),
                  Input('workspace-page','value'),Input('sport','value'),State('summary-quotes','data'),
                  Input('summary-cache-poll','n_intervals'),
                  *[Input('summary-pull-'+p.lower(),'n_clicks') for p in analysis.PROVIDERS],
                  State('market-url','hash'),Input('summary-sportsbook-view','value'),Input('arbitrage-scan','n_clicks'),prevent_initial_call=True,
                  running=[(Output(identity,'disabled'),True,False) for identity in
                           ['summary-pull','arbitrage-scan',*['summary-pull-'+p.lower() for p in analysis.PROVIDERS]]])
    def summary_quotes(selected,catalog,clicks,page,sport,previous,_cache_tick=None,fd_clicks=0,k_clicks=0,p_clicks=0,
                       dk_clicks=0,mgm_clicks=0,location=None,sportsbook_view='latest',arbitrage_clicks=0):
        if page!='market-summary' or not catalog or catalog.get('sport')!=sport:raise PreventUpdate
        mode=analysis.route_mode(location)
        if mode!=catalog.get('mode','summary'):raise PreventUpdate
        dedicated=DEDICATED_SPORTSBOOKS.get(mode)
        sources=analysis.providers_for(mode)
        game=next((g for g in catalog['games'] if str(g['id'])==selected),None)
        if not game:raise PreventUpdate
        incoming=previous
        previous=quote_jobs.resolve(previous)
        linked={provider:analysis.matching_game(game,sport,catalog.get(provider)) for provider in ('Kalshi','Polymarket') if provider in sources}
        source_clicks=dict(zip(analysis.PROVIDERS,(fd_clicks,k_clicks,p_clicks,dk_clicks,mgm_clicks)))
        targeted=next((p for p in sources if ctx.triggered_id=='summary-pull-'+p.lower() and source_clicks[p]),None)
        if targeted and incoming and previous is None:
            # An expired server reference must never turn a single-source pull
            # into an empty replacement for the other sources, or spend credits.
            return no_update,[html.P('The saved market view expired. Reselect the game before pulling '+targeted+'. No pull was made.')]
        public_rescan=mode=='arbitrage' and ctx.triggered_id=='arbitrage-scan' and bool(arbitrage_clicks)
        pull=mode!='arbitrage' and ctx.triggered_id=='summary-pull' and bool(clicks)
        requested=set(sources) if pull else {targeted} if targeted else set()
        archive_prefix=f'{mode}|{selected}|'
        selected_archive=isinstance(sportsbook_view,str) and sportsbook_view.startswith(archive_prefix)
        archive=dedicated and not requested and selected_archive
        sportsbook_view=sportsbook_view if archive else 'latest'
        scope=[sport,game,linked]+([mode,sportsbook_view] if dedicated else [])
        same_game=bool(previous and previous.get('sport')==sport and str(previous.get('game',{}).get('id'))==selected
                       and previous.get('mode','summary')==mode)
        if public_rescan and same_game and previous.get('updating'):raise PreventUpdate
        polling=ctx.triggered_id=='summary-cache-poll' and previous is not None
        if polling and not (previous or {}).get('updating'):raise PreventUpdate
        if not requested and not public_rescan and not polling and same_game and previous.get('scope')==scope:raise PreventUpdate
        def sportsbook(provider):
            service=books[provider].get(sport)
            if service is None:raise DataSourceError(provider+' is unavailable for this sport.')
            if provider in requested:
                token=previous['id'] if same_game else uuid4().hex
                action=provider if targeted else 'all'
                count=source_clicks[provider] if targeted else clicks
                snapshot=service.pull({**game,'sport':sport},f'summary:{sport}:{selected}:{token}:{action}:{count}')
            elif archive:
                stamp=sportsbook_view.removeprefix(archive_prefix)
                snapshot=next((item for item in service.history(selected) if item['pulled_at']==stamp),None)
                if snapshot is None:raise DataSourceError(f'The selected {provider} snapshot is unavailable. Choose the latest saved snapshot.')
            else:snapshot=service.latest([selected]).get(selected)
            if not snapshot:raise DataSourceError('No saved snapshot. Use Pull '+provider+' to load this source.')
            return {**snapshot,'sport':sport}
        retained={p for p in sources if targeted and p!=targeted and same_game}
        if polling and same_game:
            retained.update(p for p,record in previous.get('providers',{}).items()
                            if not (record.get('snapshot') or {}).get('updating') or record.get('error'))
        work={provider:lambda provider=provider:sportsbook(provider)
              for provider in books if provider in sources and provider not in retained
              and (not targeted or provider==targeted)}
        for provider,service in [('Kalshi',kalshi),('Polymarket',polymarket)]:
            if provider in retained or (targeted and provider!=targeted):continue
            if linked.get(provider):
                def exchange_quotes(service=service,provider=provider):
                    save=provider in requested
                    refresh=save or public_rescan
                    category='Game Lines' if mode=='arbitrage' else 'All Markets'
                    cache=(pages or {}).get(provider)
                    if cache is not None and not refresh:return cache.read(linked[provider],category,poll=polling)
                    snapshot=(service.quotes(linked[provider],category,refresh=refresh,save=save) if mode=='arbitrage' else
                              service.all_quotes(linked[provider],refresh=refresh,save=save))
                    if cache is not None:cache.remember(linked[provider],category,snapshot)
                    return snapshot
                work[provider]=exchange_quotes
        jobs=dict(previous.get('source_jobs',{})) if same_game else {}
        # A disabled Dash interval can initially be None. Detect the actual web
        # request as well, so its first click can never take the synchronous
        # compatibility path used by direct analytical callers.
        if (has_request_context() or _cache_tick is not None) and not requested:
            loaded={}
            for provider,function in work.items():
                job=jobs.get(provider) if polling else None
                if not job:
                    job=dict(key=uuid4().hex,started_at=time());jobs[provider]=job
                prior=(previous or {}).get('providers',{}).get(provider,{}) if same_game else {}
                result,pending,error=quote_jobs.read(job['key'],lambda f=function:attempt(f),started_at=job['started_at'],
                    repeat=bool(polling and (prior.get('snapshot') or {}).get('updating')))
                snapshot,source_error=result or (None,None)
                error=error or source_error
                if (error or mode=='arbitrage') and not snapshot and (prior.get('snapshot') or {}).get('rows'):
                    snapshot=prior['snapshot']
                if not snapshot and not error:
                    provider_game=game if provider in books else linked[provider]
                    snapshot=dict(sport=sport,game_id=str(provider_game['id']),rows=[],notices=[],fetched_at=None)
                if snapshot and (pending or error):
                    snapshot={**snapshot,'updating':bool((pending or snapshot.get('updating')) and not error),
                              'page_pending':bool((pending or snapshot.get('page_pending')) and not error)}
                loaded[provider]=(snapshot,error)
        else:
            with ThreadPoolExecutor(max_workers=len(sources),thread_name_prefix='summary-quotes') as pool:
                pending={provider:pool.submit(attempt,function) for provider,function in work.items()}
                loaded={provider:task.result() for provider,task in pending.items()}
        providers={};status=[]
        for provider in sources:
            prior=previous.get('providers',{}).get(provider,{}) if same_game else {}
            if provider in retained:
                snapshot,error=prior.get('snapshot'),prior.get('error')
                provider_game=prior.get('game') or (game if provider in books else linked.get(provider))
            else:
                snapshot,error=loaded.get(provider,(None,'No unambiguous matching event in the provider catalog.'))
                provider_game=game if provider in books else linked.get(provider)
            if snapshot and (snapshot.get('sport')!=sport or str(snapshot.get('game_id'))!=str(provider_game['id'])):
                snapshot,error=None,'The provider returned quotes for another game.'
            if (targeted==provider or (provider=='DraftKings' and provider in requested)) and error and prior.get('snapshot'):
                snapshot=prior['snapshot'];provider_game=prior['game']
                error='Saved quotes kept. '+error
            if provider in books and provider not in requested and prior.get('error') and snapshot==prior.get('snapshot'):
                error=prior['error']
            providers[provider]=dict(snapshot=snapshot,game=provider_game,error=error)
            stamp=(snapshot or {}).get('pulled_at') or (snapshot or {}).get('fetched_at') or (snapshot or {}).get('metadata_fetched_at')
            message=error or (f"{len(snapshot['rows'])} markets · {format_eastern(stamp) if stamp else 'Quote time unavailable'}"
                              if snapshot else 'No quotes loaded. Use Pull '+provider+'.')
            status.append(html.P(provider+': '+message))
            status.extend(html.P(provider+': '+notice) for notice in (snapshot or {}).get('notices',[]))
        if not requested and previous and previous.get('scope')==scope and previous.get('providers')==providers:
            return no_update,status
        version=quote_version(sport,game,providers)
        prior_version=(previous.get('version') or quote_version(sport,game,previous['providers'])) if same_game else None
        session=(previous.get('session_id') or previous['id']) if same_game else uuid4().hex
        # Overlapping completion polls can all carry the same pending browser
        # State. Identical finished prices must receive the same ID, otherwise
        # each response restarts forecasts and invalidates the rendered table.
        identity=previous['id'] if version==prior_version else request_key([session,version])
        bundle=dict(id=identity,session_id=session,version=version,sport=sport,game=game,scope=scope,mode=mode,
                    providers=providers,source_jobs=jobs,
                    updating=any((item['snapshot'] or {}).get('updating') and not item.get('error') for item in providers.values()))
        if (has_request_context() and dedicated in requested and selected_archive
                and not providers[dedicated]['error']):
            set_props('summary-sportsbook-view',{'value':'latest'})
        return quote_jobs.wire(bundle) if has_request_context() else bundle,status

    @scoped_callback(app,'market-summary',Output('summary-models','data'),Output('summary-model-status','children'),
                  Input('summary-quotes','data'),Input('summary-game-method','value'),Input('summary-player-method','value'),
                  Input('summary-recalculate','n_clicks'),Input('workspace-page','value'),Input('sport','value'),
                  State('summary-game','value'),State('summary-models','data'),
                  *([Input('summary-model-completed','data'),Input('history-update-poll','n_intervals')] if tasks is not None else []),prevent_initial_call=True,
                  running=[(Output('summary-recalculate','disabled'),True,False)])
    def summary_models(bundle,method,player_method,clicks,page,sport,selected,previous,_model_tick=None,_history_tick=None):
        if (bundle or {}).get('mode')=='arbitrage':raise PreventUpdate
        bundle=quote_jobs.resolve(bundle)
        if page!='market-summary' or not bundle or bundle.get('sport')!=sport or str(bundle['game']['id'])!=selected:raise PreventUpdate
        if not any((record.get('snapshot') or {}).get('rows') for record in bundle.get('providers',{}).values()) and any(
                (record.get('snapshot') or {}).get('page_pending') for record in bundle.get('providers',{}).values()):raise PreventUpdate
        if method not in game_methods(sport) or player_method not in player_methods(sport):raise PreventUpdate
        revision=source_revision(dict(sport=sport),method,player_method) if source_revision else []
        if (analysis.current_models(previous,bundle,method,player_method) and stored_models(previous) is not None
                and (previous or {}).get('source_revision',[])==revision
                and ctx.triggered_id!='summary-recalculate'):raise PreventUpdate
        def compute():
            return analysis.calculate(bundle,method,player_method,game_forecast,player_forecast,include_distributions=True)
        background=tasks is not None and (_model_tick is not None or _history_tick is not None)
        if background:
            key=request_key(['summary-model-v2',bundle['id'],method,player_method,analysis.POLICY_VERSION,availability_revision(sport),revision,clicks])
            models,pending,error=tasks.read(key,compute)
            if pending:
                clear=bool(previous and (previous.get('status')=='complete' or previous.get('job')==key and previous.get('clear')))
                record=dict(job=key,pending=True,status='pending',bundle_id=bundle['id'],sport=sport,game_id=selected,
                    method=method,player_method=player_method,clear=clear)
                if record==previous:return no_update,no_update
                return record,'Quotes available · Calculating probabilities in the background…'
            if error or models is None:
                return dict(job=key,pending=False,status='error',bundle_id=bundle['id'],sport=sport,game_id=selected,
                    method=method,player_method=player_method,clear=True,errors=[error or 'Calculation unavailable.']),\
                    'Calculation failed. '+(error or '')+' Use Recalculate estimates to retry.'
            models={**models,'job':key,'pending':False,'status':'complete'}
        else:models=compute()
        models['source_revision']=revision
        # Overlapping polls for one completed job must publish the same value;
        # a new UUID on every response needlessly retriggers every model cell.
        models['render_id']=models.get('job') or uuid4().hex
        status=(f'{method} game / {player_method} player estimates. Historical cutoff: '+format_eastern(models['cutoff'])+'. '
                'All providers use the earliest quote timestamp, capped at game start, to avoid using later history for older saved prices.' if models['cutoff'] else '')
        # PageTasks already owns the full result. Send a scoped reference rather
        # than retransmitting thousands of model rows on each poll and cell POST.
        wire={key:value for key,value in models.items() if key not in {'rows','game_distributions','injury_report'}} if background else models
        return wire,[html.Span(status),*[html.P(error,className='ppp-comparison-note' if error.startswith('Game injuries:') else 'mispricing-error') for error in models['errors']],
                     injury_cards(models.get('injury_report'),expanded=False)]

    @scoped_callback(app,'market-summary',Output('summary-market-sections','children'),Output('summary-rendered','data'),
                  Input('summary-quotes','data'),State('summary-models','data'),Input('summary-category','value'),
                  Input('summary-game-method','value'),Input('summary-player-method','value'),Input('summary-game','value'),
                  Input('workspace-page','value'),Input('sport','value'),State('summary-rendered','data'),prevent_initial_call=True)
    def summary_sections(bundle,models,category,method,player_method,selected,page,sport,previous=None):
        if (bundle or {}).get('mode')=='arbitrage':raise PreventUpdate
        reference=bundle
        bundle=quote_jobs.resolve(bundle)
        if page!='market-summary':raise PreventUpdate
        if category==view.QUICK:return [],None
        if reference and reference.get('quote_ref') and bundle is None:
            return html.P('This saved market view expired. Select the game again to reload it.',className='saved-market-empty'),\
                [reference['id'],method,player_method,category,analysis.POLICY_VERSION]
        if not bundle or bundle.get('sport')!=sport or str(bundle['game']['id'])!=selected:
            return html.P('Select a game to load its provider quotes.',className='saved-market-empty'),None
        models=stored_models(models)
        ready=analysis.current_models(models,bundle,method,player_method)
        signature=[bundle['id'],method,player_method,category,analysis.POLICY_VERSION]
        if signature==previous:raise PreventUpdate
        rows=models['rows'] if ready else analysis.clean(analysis.entries(bundle))
        provider=DEDICATED_SPORTSBOOKS.get(bundle.get('mode'))
        note = (f'Model estimates and edge use the selected {provider} snapshot. A dash indicates an unavailable estimate.'
                if provider else
                'Sportsbook probabilities exclude pushes. Exchange probabilities keep each binary contract’s equality outcome. '
                       'Different settlement rules can produce different estimates for similar-looking lines. The right-hand estimates use the quote '
                       'with the highest calculated edge; its provider is named below the edge. Unsupported targets remain visible without estimates.')
        return [html.P(note,className='ppp-comparison-note'),*view.sections(bundle,rows,category)],signature

    app.clientside_callback('''function(bundle, category, selected, sport, method, player, models, rendered,hash){
        const mode=window.dash_clientside.market_transition.summary_mode(hash);
        const ready=mode!=='arbitrage'&&category==='Game Lines'&&bundle?.sport===sport&&(bundle.mode||'summary')===mode&&String(bundle.game?.id)===selected;
        const current=ready&&rendered?.[0]===bundle.id&&rendered[1]===method&&rendered[2]===player&&
            (rendered[3]===null||!models?.pending&&rendered[3]===models?.render_id);
        return [ready?{}:{display:'none'},current?'':'summary-probability-pending'];
    }''',Output('summary-game-probabilities','style'),Output('summary-game-probability-charts','className'),
        Input('summary-quotes','data'),Input('summary-category','value'),Input('summary-game','value'),
        Input('sport','value'),Input('summary-game-method','value'),Input('summary-player-method','value'),
        Input('summary-models','data'),Input('summary-game-probability-charts','data-scope'),Input('market-url','hash'))

    @app.callback(Output('summary-chart-criteria','data'),Output('summary-chart-criteria-status','children'),
                  Input('summary-chart-apply','n_clicks'),State('summary-chart-probability','value'),
                  State('summary-chart-edge','value'),State('summary-game','value'),State('sport','value'),
                  State('workspace-page','value'),State('summary-category','value'),State('summary-quotes','data'),
                  prevent_initial_call=True)
    def summary_chart_criteria(clicks,probability,edge,selected,sport,page,category,reference=None):
        if not clicks or not selected or page!='market-summary' or category not in {'Game Lines','Player Props','Other Markets'}:
            raise PreventUpdate
        try:
            criteria=criteria_values(probability,edge)
        except ValueError as exc:
            return no_update,str(exc)
        return dict(criteria=criteria,game_id=selected,sport=sport,applied_at=time(),
                    location=quick_visibility.summary_location(reference,sport)),''

    def active_criteria(applied,bundle,sport,selected):
        location=quick_visibility.summary_location(bundle,sport)
        if applied and (applied.get('sport'),applied.get('game_id'),applied.get('location',location))==(sport,selected,location):
            return applied
        return {}

    @app.callback(Output('summary-game-probability-charts','children'),Output('summary-game-probability-charts','data-scope'),
                  Input('summary-quotes','data'),Input('summary-models','data'),
                  Input('summary-category','value'),Input('summary-game','value'),Input('summary-game-method','value'),
                  Input('summary-player-method','value'),Input('summary-chart-criteria','data'),
                  Input('summary-quick-request','data'),Input('summary-quick-completed','data'),
                  State('sport','value'),State('workspace-page','value'),
                  State('summary-game-probability-charts','data-scope'),prevent_initial_call=True)
    def summary_game_probabilities(reference,model_state,category,selected,method,player_method,
                                   applied,quick,completed,sport,page,previous):
        if page!='market-summary' or category!='Game Lines' or not reference or (
            reference['sport']!=sport or reference.get('mode')=='arbitrage' or str(reference['game']['id'])!=selected
        ):
            raise PreventUpdate
        bundle=quote_jobs.resolve(reference)
        if not bundle:
            return html.P('This saved market view expired. Select the game again to reload it.',className='chart-note'),[
                reference['id'],method,player_method,None,'expired']
        models=stored_models(model_state)
        ready=analysis.current_models(models,bundle,method,player_method)
        waiting=(not model_state or model_state.get('pending') or model_state.get('bundle_id')!=bundle['id']
                 or model_state.get('method')!=method or model_state.get('player_method')!=player_method)
        applied=active_criteria(applied,bundle,sport,selected)
        criteria=applied.get('criteria')
        quick_rows=quick_status=None
        quick_custom_criteria=False
        highlight_scope=applied.get('applied_at')
        if (quick and quick.get('job') and (quick.get('sport'),quick.get('game_id'))==(sport,selected)
                and quick.get('location',quick_visibility.summary_location(bundle,sport))==quick_visibility.summary_location(bundle,sport)
                and quick.get('applied_at',0)>=(highlight_scope or 0)):
            criteria=quick['criteria']
            quick_rows=[]
            if quick['bundle_id']!=bundle['id'] or quick.get('policy')!=analysis.POLICY_VERSION:
                quick_status='Quotes or historical inputs changed. Run Quick Filtering again to update the highlights.'
            elif not completed or completed.get('job')!=quick['job']:
                quick_status='Quick Filtering is running. Highlights appear when the scan finishes.'
            else:
                ranked=quick_chart_result(quick,completed,sport)
                if ranked is None:
                    quick_status='Quick Filtering highlights are unavailable. Run Quick Filtering again.'
                else:
                    quick_rows=ranked['matches']
                    quick_custom_criteria=ranked.get('custom_criteria',False)
            highlight_scope=[quick['job'],quick_status]
        scope=[bundle['id'],method,player_method,models.get('render_id') if ready else None,ready,waiting,highlight_scope]
        if scope==previous:raise PreventUpdate
        rows=models['rows'] if ready else analysis.entries(bundle)
        return summary_probability.panel(bundle,rows,method,waiting,criteria=criteria,quick_rows=quick_rows,
                                         quick_status=quick_status,distributions=models.get('game_distributions') if ready else None,
                                         quick_custom_criteria=quick_custom_criteria),scope

    @app.callback(Output('summary-prop-result','children'),Input('summary-prop-request','data-selection'),
                  Input('summary-quotes','data'),Input('summary-models','data'),Input('summary-category','value'),
                  Input('summary-game','value'),Input('summary-game-method','value'),Input('summary-player-method','value'),
                  Input('summary-quick-request','data'),Input('summary-quick-completed','data'),
                  State('sport','value'),State('workspace-page','value'),prevent_initial_call=True)
    def summary_prop_probabilities(selection,reference,model_state,category,selected,method,player_method,
                                   quick,completed,sport,page):
        if not selection:
            raise PreventUpdate
        if page!='market-summary' or not reference or (
                reference['sport']!=sport or reference.get('mode')=='arbitrage' or str(reference['game']['id'])!=selected):
            return None
        location=quick_visibility.summary_location(reference,sport)
        def show(content):
            setattr(content,'data-prop-chart-tab',view.QUICK if selection.get('job') else 'Player Props')
            return quick_visibility.scoped(prop_probability.clicked(content,selection),location,selected)
        if category==view.QUICK and selection.get('job'):
            ranked=quick_chart_result(quick,completed,sport,('summary',location,selected),selection)
            if not ranked:
                return show(prop_probability.message('This result is unavailable. Run Quick Filtering again.'))
            return show(view.quick_player_chart(ranked,selection['key'],selection.get('methods')))
        if category!='Player Props' or selection.get('job') or selection['bundle']!=reference['id']:
            return None
        bundle=quote_jobs.resolve(reference)
        if bundle is None:
            return show(prop_probability.message('This saved market view expired. Select the game again to reload it.'))
        models=stored_models(model_state)
        ready=analysis.current_models(models,bundle,method,player_method)
        rows=models['rows'] if ready else analysis.entries(bundle)
        waiting=(not model_state or model_state.get('pending') or model_state.get('bundle_id')!=bundle['id']
                 or model_state.get('method')!=method or model_state.get('player_method')!=player_method)
        return show(prop_probability.chart(selection['key'],rows,waiting=waiting,
                    fits={player_method:models.get('player_fit')} if ready else None))

    cells=dict(type='summary-model-table',bundle=ALL,category=ALL,group=ALL)
    @scoped_callback(app,'market-summary',Output(cells,'data-models'),Input('summary-models','data'),
                  Input('summary-game-method','value'),Input('summary-player-method','value'),Input(cells,'data-rows'),
                  Input('workspace-page','value'),Input('sport','value'),Input('summary-chart-criteria','data'),
                  State('summary-quotes','data'),State('summary-game','value'),
                  State(cells,'id'),
                  prevent_initial_call=False)
    def summary_model_cells(models,method,player_method,visible,page,sport,applied,bundle,selected,identities):
        bundle=quote_jobs.resolve(bundle)
        # Forecast completion updates cells independently of the immediate quote view.
        if page!='market-summary' or not identities or not bundle or bundle.get('sport')!=sport or str(bundle['game']['id'])!=selected:
            raise PreventUpdate
        same_scope=bool(models and models.get('bundle_id')==bundle['id']
                        and models.get('method')==method and models.get('player_method')==player_method)
        # A completed result can become invalid after a policy or availability
        # change. Clear its displayed values instead of retaining stale numbers.
        clear=bool(same_scope and (models.get('clear') or not models.get('pending')
                   and not analysis.current_models(models,bundle,method,player_method)))
        models=stored_models(models)
        ready=analysis.current_models(models,bundle,method,player_method)
        # The quote view already has pending placeholders. Do not dispatch
        # redundant writes to every mounted number while the forecast runs.
        if not ready and not clear:raise PreventUpdate
        rows=models['rows'] if ready else analysis.clean(analysis.entries(bundle))
        criteria=active_criteria(applied,bundle,sport,selected).get('criteria')
        lookup={}
        for items in view.comparison_rows(rows,'All Markets').values():
            for item in items:
                shared=view.shared_estimate(item['quotes'])
                if criteria and shared.get('tradable',True) and criteria_match(shared['probability'],shared['edge'],criteria):
                    shared={**shared,'qualifies':True}
                for row in item['quotes'].values():lookup[row['provider'],row['index'],row['side'] or '']=shared
        values=[]
        # One small update per native table. No per-cell Dash outputs/subscribers.
        for identity,anchors in zip(identities,visible):
            if identity['bundle']!=bundle['id']:
                values.append(no_update);continue
            values_by_row={}
            for provider,source_index,side in json.loads(anchors):
                row=lookup.get((provider,source_index,side))
                if row:
                    values_by_row[json.dumps([provider,source_index,side],separators=(',',':'))]=[
                        view.markup(view.metric_values(row,metric,show_provider=bundle.get('mode') not in DEDICATED_SPORTSBOOKS))
                        for metric in view.METRICS]
            values.append(json.dumps(values_by_row,separators=(',',':')))
        return values

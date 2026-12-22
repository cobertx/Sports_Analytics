"""Scoped Polymarket estimates and submitted Quick Filtering runs."""
from uuid import uuid4

from dash import Input, Output, State, ctx, html, no_update
from dash.exceptions import PreventUpdate

from app.sections.exchanges import polymarket_view as view
from app.sections.market_summary.market_summary_view import quick_results
from app.sections.information.availability_view import injury_cards
from app.sections.markets import quick_filter_monitor, quick_methods, quick_visibility
from app.sections.markets.mispricing import criteria_values, quick_progress, selected_methods
from sports_analytics import market_summary as analysis
from sports_analytics.availability import revision as availability_revision
from sports_analytics.data import DataSourceError
from sports_analytics.display_time import format_eastern
from sports_analytics.filter_jobs import request_key
from sports_analytics.summary_filtering import calculate_filter
from sports_analytics.filtered_results import completed_scan


def active(page, game, location):
    return page=='polymarket' and game and view.route(location)==(game['sport'],game['id'])


def register(app,service,game_forecast,player_forecast,tasks,jobs,filtered_results,source_revision,method_revision):
    quick_methods.register_controls(app,'polymarket',single='polymarket-game-method',player_single='polymarket-player-method')
    prompt_fields,threshold_fields=quick_methods.pattern_fields('polymarket')

    @app.callback(Output('polymarket-chart-criteria','data'),Output('polymarket-chart-criteria-status','children'),
        Input('polymarket-chart-apply','n_clicks'),State('polymarket-chart-probability','value'),
        State('polymarket-chart-edge','value'),State('polymarket-context','data'),State('workspace-page','value'),
        State('market-url','hash'),prevent_initial_call=True)
    def polymarket_chart_criteria(clicks,probability,edge,game,page,location):
        if not clicks or not active(page,game,location):
            raise PreventUpdate
        try:
            criteria=criteria_values(probability,edge)
        except ValueError as exc:
            return no_update,str(exc)
        return dict(criteria=criteria,game_id=game['id'],sport=game['sport']),''

    @app.callback(Output('polymarket-models','data'),Output('polymarket-model-status','children'),
        Input('polymarket-quotes','data'),Input('polymarket-model-poll','n_intervals'),
        Input('polymarket-game-method','value'),Input('polymarket-player-method','value'),
        State('polymarket-context','data'),State('polymarket-category','value'),State('polymarket-snapshot','value'),
        State('workspace-page','value'),State('market-url','hash'),State('polymarket-models','data'),prevent_initial_call=True)
    def polymarket_models(snapshot,_tick,method,player_method,game,category,selected,page,location,previous):
        if not active(page,game,location) or not view.matches_snapshot(snapshot,game,category,selected):
            raise PreventUpdate
        sport=game['sport']
        if method not in quick_methods.game_methods(sport) or player_method not in quick_methods.player_methods(sport):
            raise PreventUpdate
        if not snapshot.get('rows'):
            return None,''
        bundle=analysis.exchange_bundle('Polymarket',game,snapshot)
        if not bundle or not bundle['oriented']:
            return None,'A confirmed away/home matchup is required for calculated probabilities.'
        context=view.view_context(game,category,selected,method,player_method)
        rows,source=analysis.prepare_forecast(bundle)
        if source is None or not source['rows']:
            return None,'No timestamped contracts in this view have compatible model rules.'
        signatures=[view.contract_signature(row) for row in snapshot['rows']]
        identity=request_key([context,signatures,source['away_team'],source['home_team'],source['commence_time']])
        previous=previous or {}
        if selected=='live' and previous.get('identity')==identity:
            source['pulled_at']=min(source['pulled_at'],previous['cutoff'])
        key=request_key(['polymarket-models',identity,source,source_revision(game,method,player_method),
                         analysis.POLICY_VERSION,availability_revision(sport)])
        if previous.get('job')==key and not previous.get('pending'):
            raise PreventUpdate
        record=dict(context=context,identity=identity,cutoff=source['pulled_at'],job=key)

        def calculate():
            result=analysis.calculate(bundle,method,player_method,game_forecast,player_forecast,prepared=(rows,source),
                                      include_distributions=True)
            predictions={}
            for row in result['rows']:
                i=row['index']
                estimate=predictions.setdefault(snapshot['rows'][i]['ticker'],dict(signature=signatures[i],
                    detail=row['detail'],method=row.get('method')))
                estimate[row['side']]=row['probability']
            return dict(predictions=predictions,errors=result['errors'],injury_report=result.get('injury_report'),
                        player_fit=result.get('player_fit'),game_distributions=result.get('game_distributions'))

        result,pending,error=tasks.read(key,calculate)
        record['pending']=pending
        if pending:
            if record==previous:raise PreventUpdate
            return record,'Calculating probabilities…'
        if result is None:
            return record,error or 'Calculated probabilities unavailable.'
        record.update(predictions=result['predictions'],player_fit=result['player_fit'])
        errors,report=result['errors'],result['injury_report']
        status=f'{method} game / {player_method} player estimates · History through {format_eastern(record["cutoff"])}.'
        return record,[html.Span(status),*[html.P(message,className='chart-note') for message in errors],
                       injury_cards(report,expanded=False)]

    def scan_snapshot(game,selected,category,snapshot):
        if selected=='live':
            return service.all_quotes(game,refresh=True)
        if not view.matches_snapshot(snapshot,game,category,selected):
            raise ValueError('Wait for the selected saved snapshot to load.')
        return snapshot

    @app.callback(Output('polymarket-quick-prompts','children'),Input('polymarket-quick-prompts-panel','open'),
        Input('polymarket-context','data'),Input('polymarket-snapshot','value'),Input('polymarket-category','value'),
        State('polymarket-quotes','data'),State('workspace-page','value'),State('market-url','hash'),prevent_initial_call=True)
    def polymarket_prompt_methods(opened,game,selected,category,snapshot,page,location):
        if not opened or not active(page,game,location):raise PreventUpdate
        try:
            if selected!='live' and not view.matches_snapshot(snapshot,game,category,selected):
                snapshot={**service.saved(game,category,selected),'selection':selected}
            bundle=analysis.exchange_bundle('Polymarket',game,scan_snapshot(game,selected,category,snapshot))
            rows=(row['target'] for row in analysis.entries(bundle) if row['target']) if bundle else ()
            return quick_methods.controls('polymarket',rows,quick_methods.scope('polymarket',game['sport'],game['id']))
        except (DataSourceError,OSError,ValueError,TypeError) as exc:
            return html.P(str(exc),className='saved-market-empty')

    @app.callback(Output('polymarket-quick-request','data'),Input('polymarket-quick-filter','n_clicks'),
        State('polymarket-context','data'),State('polymarket-snapshot','value'),State('polymarket-category','value'),
        State('polymarket-quotes','data'),State('workspace-page','value'),State('market-url','hash'),
        State('polymarket-quick-game-methods','value'),State('polymarket-quick-player-methods','value'),
        State('polymarket-quick-probability','value'),State('polymarket-quick-edge','value'),
        State(prompt_fields,'value'),State(prompt_fields,'id'),State(threshold_fields,'value'),State(threshold_fields,'id'),
        State('polymarket-quick-all-defaults','value'),prevent_initial_call=True)
    def polymarket_quick_submit(clicks,game,selected,category,snapshot,page,location,methods,players,probability,edge,
                               prompt_values,prompt_ids,threshold_values,threshold_ids,use_defaults):
        if not clicks or not active(page,game,location):raise PreventUpdate
        sport=game['sport']
        request=dict(location=location,selection=selected,sequence=clicks)
        if selected!='live' and not view.matches_snapshot(snapshot,game,category,selected):
            return {**request,'error':'Wait for the selected saved snapshot to load.'}
        try:
            methods,players=selected_methods(methods,players,sport)
            criteria=criteria_values(probability,edge)
            settings=quick_methods.settings(prompt_values,prompt_ids,threshold_values,threshold_ids,use_defaults,
                quick_methods.scope('polymarket',sport,game['id']),ignore_stale=True)
            assigned=quick_methods.referenced_methods(methods,players,settings.get('prompt_methods',{}))
        except (TypeError,ValueError) as exc:
            return {**request,'error':str(exc)}
        key=request_key(['polymarket-quick',location,selected,uuid4().hex])

        def scan(report):
            report(5,'Loading Polymarket quotes')
            quotes=scan_snapshot(game,selected,category,snapshot)
            if not quotes.get('rows'):
                raise ValueError('No Polymarket quotes are available for this scan.')
            bundle=analysis.exchange_bundle('Polymarket',game,quotes)
            if not bundle or not bundle['oriented']:
                raise ValueError('A confirmed away/home matchup is required for Quick Filtering.')
            def revision():return [availability_revision(sport),*[method_revision(sport,method) for method in assigned]]
            for progress in (report,lambda percent,message:report(86+percent//10,'Updated history · '+message)):
                before=revision()
                ranked=calculate_filter(bundle,methods,players,criteria,game_forecast,player_forecast,progress,
                                        use_current_history=selected=='live',**settings)
                if before==revision():break
            else:raise ValueError('Historical inputs changed during the scan. Run Quick Filtering again.')
            ranked['errors'].extend(quotes.get('notices') or [])
            if filtered_results is not None and completed_scan(ranked):
                report(95,'Saving filtered selections')
                if hasattr(filtered_results,'attach_history'):
                    filtered_results.attach_history(quotes,ranked,criteria,'Polymarket',start=game['start'])
                matches=[{**row,'row':quotes['rows'][row['index']]} for row in ranked['matches']]
                try:
                    filtered_results.save(quotes,{**ranked,'matches':matches},criteria,provider='Polymarket',game=game,
                        request=dict(request,game_methods=methods,player_methods=players,**settings))
                except (DataSourceError,OSError,ValueError) as exc:
                    ranked['errors'].append('The filtered selections could not be saved. '+str(exc))
            return bundle,ranked

        _,_,error=jobs.scan(key,scan)
        if error:return {**request,'error':error}
        return jobs.track(quick_filter_monitor.owner(),key,('polymarket',location,selected),
                          dict(request,job=key,criteria=criteria),provider='Polymarket',sport=sport,
                          matchup=game.get('title') or game['id'],methods=assigned)

    app.clientside_callback('''function(request,complete,game,selected,page,hash){
        const active=page==='polymarket' && game && hash===`#${game.sport.toLowerCase()}-polymarket-game-${game.id}`;
        const pending=active && request?.job && request.location===hash && request.selection===selected && complete!==request.job;
        return [!pending||request.run!=null,!active||!!pending];
    }''',Output('polymarket-quick-poll','disabled'),Output('polymarket-quick-filter','disabled'),
        Input('polymarket-quick-request','data'),Input('polymarket-quick-completed','data'),
        Input('polymarket-context','data'),Input('polymarket-snapshot','value'),Input('workspace-page','value'),Input('market-url','hash'))

    @app.callback(Output('polymarket-quick-results','children'),Output('polymarket-quick-status','children'),
        Output('polymarket-quick-completed','data'),Input('polymarket-quick-request','data'),
        Input('polymarket-quick-poll','n_intervals'),Input('polymarket-context','data'),Input('polymarket-snapshot','value'),
        Input('quick-monitor-completions','data'),State('workspace-page','value'),State('market-url','hash'),
        State('polymarket-quick-completed','data'),prevent_initial_call=True)
    def polymarket_quick_results(request,_tick,game,selected,completions,page,location,completed):
        if not active(page,game,location):raise PreventUpdate
        if not request or (request['location'],request['selection'])!=(location,selected):
            request=jobs.latest(quick_filter_monitor.owner(),('polymarket',location,selected))
        if request is None:return None,'',None
        sequence=request['sequence']
        def status(text):return quick_visibility.status(text,location,selected,sequence)
        if request.get('error'):return None,status(request['error']),None
        if ctx.triggered_id=='quick-monitor-completions' and not quick_filter_monitor.completed_run(request,completions):
            raise PreventUpdate
        key=request['job']
        state=jobs.queue.state(key)
        if state['pending']:
            progress=quick_progress(jobs.progress(key),'polymarket',job=key,run=request.get('run'))
            return quick_visibility.scoped(progress,location,selected,sequence),'',no_update
        if completed==key and ctx.triggered_id=='quick-monitor-completions':raise PreventUpdate
        result=jobs.peek(key)
        if result is None:return None,status(state['error'] or 'This result expired. Run Quick Filtering again.'),key
        bundle,ranked=result
        quotes=bundle['providers']['Polymarket']['snapshot']
        stamp=quotes.get('fetched_at') or quotes.get('pulled_at')
        caption=f"{len(ranked['matches'])} qualifying quotes" + (f' · Quotes from {format_eastern(stamp)}' if stamp else '')
        return quick_visibility.scoped(quick_results(bundle,ranked,request['criteria'],standalone=True),location,selected,sequence),status(caption),key

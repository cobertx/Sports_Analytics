"""Sport performance summaries reuse compatible reports and queue only missing runs."""
import math
import json
import threading
from hashlib import sha256
from datetime import date
from itertools import accumulate,pairwise
from pathlib import Path

from app.shell.navigation import scoped_callback

from dash import Input,Output,State,ctx,dcc,html,no_update
from dash.exceptions import PreventUpdate
import numpy as np
import plotly.graph_objects as go

from app.sections.backtesting.backtesting_view import (NBA_EVALUATION_GAMES,SPORTS,GROUPS,PERFORMANCE_ROUTE,format_backtest_time,
    available_models,model_config,model_name,summary_href)
from sports_analytics.backtesting_service import (completed_timestamp,current_player_cohort,default_evaluation_games,eligible_pairs,
    evaluation_bounds,evaluation_sample,parse_evaluation_limit,parse_lookback,season_phases)
from app.sections.backtesting.backtesting_results import field,figure,range_accuracy,valid_prediction_interval
from app.sections.backtesting.performance_cache import SavedComparisons
from sports_analytics.comparison import Comparisons,NBA_PACE_METHODS,PENDING_STATES,compare_reports,game_forecast_cutoff
from sports_analytics.data import DataSourceError
from sports_analytics.display_time import eastern_datetime
from sports_analytics.history_freshness import active_season
from sports_analytics.research_config import configured,default_config
from models.Player_Stats.Weighted_Historical_Performance.markets import NBA,FOOTBALL
from models.Player_Stats.Usage_Opportunity.markets import market_spec

GAME_MARKETS=[dict(label='Scoring margin / Spread',value='margin'),dict(label='Total points',value='total'),
              dict(label='Game winner',value='winner')]
EVALUATION_SCOPE=('limit','start','end','include_playoffs','lookback')


def nba_game_comparison(context):
    return context['sport']=='NBA' and context['group']=='game-outcome'


def displayed_entries(entries):
    """Progress ticks belong to the job monitor, not the comparison charts."""
    return {key:({field:value for field,value in entry.items() if field not in ('percent','message')}
                 if entry.get('state') in PENDING_STATES else entry)
            for key,entry in entries.items()}


def nba_report_sample(report):
    """Use attempted game IDs and forecast cutoffs, including legitimate skips."""
    rows=[*report['records'],*report.get('skipped',[])]
    if not rows or len(rows)!=report.get('attempted',len(rows)):
        return None
    games={}
    for row in rows:
        game,stamp=row.get('game_id'),game_forecast_cutoff(row)
        if game is None or not isinstance(stamp,str) or not stamp or str(game) in games:
            return None
        games[str(game)]=stamp
    return frozenset(games.items())


def settings(context,market,team,limit,start=None,end=None,playoffs='exclude',line=None):
    if context.get('sport') not in SPORTS or context.get('group') not in GROUPS:raise ValueError('Choose a sport and market group.')
    player=context['group']=='player-stats'
    if market not in ((NBA if context['sport']=='NBA' else FOOTBALL) if player else {'margin','total','winner'}):
        raise ValueError('Choose a valid market.')
    if not isinstance(team,str) or not team:raise ValueError('Choose one team or all teams.')
    limit=parse_evaluation_limit(limit)
    if playoffs not in {'exclude','include'}:raise ValueError('Choose a postseason setting.')
    if line is not None and (isinstance(line,bool) or not isinstance(line,(int,float)) or not math.isfinite(line)):
        raise ValueError('Reference line must be finite or blank.')
    return dict(entity='__all__' if player else team,team_filter=team if player and team!='__all__' else None,
                market=market if player else None,limit=limit,start=start or None,end=end or None,
                include_playoffs=playoffs=='include',line=line if player else None,lookback=None)


class PerformanceSummaries(Comparisons):
    def __init__(self,backtesting,*,watch=True):
        super().__init__(backtesting,watch=watch)
        self.root=Path(backtesting.root)/'performance'
        self.views=SavedComparisons(backtesting)

    def latest(self,context,market,team):
        """Load saved comparisons without starting jobs."""
        scope=settings(context,market,team,100)
        if team=='__all__':
            return self.views.cached(context,'manifest',[market,team],
                                     lambda:self._latest(context,scope))
        return self._latest(context,scope)

    def presentation(self,manifest,market,tolerance,basis='all'):
        def build():
            return render(self,manifest,market,tolerance,basis)
        scope=manifest['settings']
        if (manifest.get('source')=='latest-saved' and scope.get('entity')=='__all__'
                and not scope.get('team_filter') and not any(
                    e.get('state') in PENDING_STATES for e in manifest['entries'].values())):
            return self.views.cached(manifest['context'],'results',[manifest,market,tolerance,basis],build)
        return build()

    def _latest(self,context,scope):
        histories={model.key:[saved for saved in self.backtesting.history(context['sport'],context['group'],model.key)
                   if all(saved.get(k)==scope[k] for k in ('entity','team_filter','market'))]
                   for model in available_models(context['sport'],context['group'])}
        def newest(key,line=None,match_line=False):
            for saved in histories[key]:
                if match_line and saved.get('line')!=line:continue
                report=self.backtesting.saved(context['sport'],context['group'],key,saved['run_id'])
                if (report and report['records'] and current_player_cohort(report)
                        and all(report['context'].get(k)==scope[k] for k in ('entity','team_filter','market'))
                        and (not match_line or report['context'].get('line')==line)):
                    return report
        reports={key:report for key in histories if (report:=newest(key))}
        if not reports:return None
        last_completed=max(completed_timestamp(report) for report in reports.values())
        matched=None
        if nba_game_comparison(context) and NBA_PACE_METHODS & reports.keys():
            matched=self.matched_nba_reports(context,histories,reports)
        outside=reports.keys()-matched.keys() if matched else set()
        if matched:reports=matched
        anchor=max(reports.values(),key=lambda r:(completed_timestamp(r),r['run_id']))
        # Event scores are comparable only at one shared player reference line.
        if context['group']=='player-stats':
            line=anchor['context'].get('line')
            reports={key:report for key in histories if (report:=newest(key,line,True))}
        request={key:anchor['context'].get(key,default) for key,default in scope.items()}
        entries={key:(dict(state='completed',run_id=reports[key]['run_id'],reused=True,
                           completed_at=completed_timestamp(reports[key])) if key in reports else
                      dict(state='different sample',message='This method has saved results for a different NBA sample.') if key in outside else
                      dict(state='not saved',message='No saved result for this selection'+
                           (' and shared reference line.' if context['group']=='player-stats' else '.')))
                 for key in histories}
        identity=sha256(json.dumps([context,entries],sort_keys=True).encode()).hexdigest()[:32]
        return dict(id=identity,context=dict(context),entries=entries,settings=request,
                    source='latest-saved',created_at=completed_timestamp(anchor),matched_nba_sample=matched is not None,
                    last_completed_at=last_completed)

    def matched_nba_reports(self,context,histories,latest):
        """Prefer the saved cohort with the most methods, including PACE and AODE when available."""
        def report_scope(saved):return tuple(saved.get(key) for key in EVALUATION_SCOPE)

        required=NBA_PACE_METHODS & latest.keys()
        scopes=set.intersection(*({report_scope(saved) for saved in histories[key]} for key in required))
        cohorts={}
        for key,history in histories.items():
            newest=latest.get(key)
            for saved in history:
                scope=report_scope(saved)
                if scope not in scopes:continue
                report=(newest if newest and newest['run_id']==saved['run_id'] else
                        self.backtesting.saved(context['sport'],context['group'],key,saved['run_id']))
                if not report or not report['records']:continue
                sample=nba_report_sample(report)
                if sample:
                    cohorts.setdefault((scope,sample),{}).setdefault(key,report)
        matched=((sample,reports) for (_,sample),reports in cohorts.items()
                 if required<=reports.keys() and reports.keys()-NBA_PACE_METHODS)
        best=max(matched,key=lambda item:(len(item[1]),max(stamp for _,stamp in item[0]),
                     max((completed_timestamp(r),r['run_id']) for r in item[1].values())),default=None)
        return best[1] if best else None

    def matching(self,context,model,request,coverage=None,*,sample=None):
        defaults=model_config(model,context['sport'])
        for saved in self.backtesting.history(context['sport'],context['group'],model.key):
            if any(saved.get(key)!=value for key,value in request.items()):continue
            report=self.backtesting.saved(context['sport'],context['group'],model.key,saved['run_id'])
            if not report or not report['records'] or not current_player_cohort(report):continue
            if coverage is not None and report.get('coverage')!=coverage:continue
            if not self.full_team_request(report):continue
            original=report['context']
            if any(original.get(key)!=value for key,value in request.items()):continue
            if report.get('config')!=defaults:continue
            if sample is not None and nba_report_sample(report)!=sample:continue
            return report
        return None

    def nba_evaluation_sample(self,request,lower,upper,now):
        try:frame,_=self.backtesting.game_inputs('NBA','ppp')
        except DataSourceError:return None
        phases=('regular','postseason') if request['include_playoffs'] else ('regular',)
        frame=season_phases(frame,'NBA')
        cap=None if request['limit']=='all' else request['limit']
        pairs=eligible_pairs(frame[frame.season_type.isin(phases)],request['entity'],lower,upper,now,limit=cap)
        if not pairs or cap is not None and len(pairs)<cap:return None
        return frozenset((str(pair.iloc[0].game_id),pair.iloc[0].event_date.isoformat()) for pair in pairs)

    @staticmethod
    def full_team_request(report):
        context=report['context']
        if context['sport']!='NBA' or context['group']!='game-outcome' or context['entity']=='__all__':return True
        attempted=report.get('attempted',len(report['records'])+len(report.get('skipped',[])))
        limit=context.get('limit',0)
        return limit=='all' or attempted>=limit

    def matching_jobs(self,context,request,models,*,force=False):
        """Find matching work started outside this Performance Summary."""
        sport,group=context['sport'],context['group']
        player=group=='player-stats'
        keys={model.key for model in models}
        for job in self.backtesting.active_jobs():
            params=job['parameters']
            if force and not params.get('rerun_id'):continue
            key=params.get('key')
            if key not in keys or params.get('sport')!=sport or params.get('group')!=group:continue
            team_filter=params.get('team_filter')
            entity=params.get('entity','__all__')
            if player and entity!='__all__':continue
            if not player and team_filter:entity=team_filter
            team=(team_filter or '__all__') if player else entity
            playoffs=params.get('include_playoffs',False)
            if not isinstance(playoffs,bool):continue
            try:
                limit=params.get('limit')
                scope=settings(context,params.get('market') if player else 'margin',team,
                    default_evaluation_games(sport,entity) if limit is None else limit,
                    params.get('start'),params.get('end'),'include' if playoffs else 'exclude',
                    params.get('line') if player else None)
                scope['lookback']=parse_lookback(params.get('lookback'),sport,group,key)
                if scope!=request:continue
                if params.get('config_overrides') is not None:
                    defaults=default_config(sport,group,key)
                    if configured(defaults,params['config_overrides'])!=defaults:continue
            except (ValueError,TypeError):continue
            yield key,dict(state=job['state'],job_id=job['id'],percent=job['percent'],message=job['message'])

    def ensure(self,context,request,team,*,force=False):
        now=self.backtesting.now()
        lower,upper=evaluation_bounds(request['start'],request['end'],now)
        coverage=None
        if request['limit']=='all' and not force:
            try:
                coverage=self.backtesting.available_games(context['sport'],context['group'],'ppp',request['entity'],
                    request['market'],request['start'],request['end'],request['include_playoffs'],request['team_filter'],coverage=True)
            except DataSourceError:
                coverage={}
        with self.lock:
            models=available_models(context['sport'],context['group'])
            previous=active=None
            running={}
            pending_states=PENDING_STATES
            for saved in self.history(context):
                if saved.get('settings')!=request or force and saved.get('source')!='performance-rerun':continue
                manifest=(self.refresh(context,saved['id']) if any(
                    entry['state'] in pending_states for entry in saved['entries'].values()) else saved)
                if manifest is None:continue
                if previous is None:previous=manifest
                for key,entry in manifest['entries'].items():
                    if entry['state'] in pending_states and entry.get('job_id'):
                        if active is None:active=manifest
                        running.setdefault(key,entry)
            if active and active.get('source')=='performance-rerun' and not force:return active
            for key,entry in self.matching_jobs(context,request,models,force=force):
                running.setdefault(key,entry)

            # An active summary can gain reports from independent backtests or
            # need another method started on a repeat click.
            reference=active or previous
            known=reference['entries'] if reference else {}
            entries={};reused={}
            for model in models:
                if context['group']=='player-stats' and model.key!='whp' and market_spec(context['sport'],request['market']) is None:
                    entries[model.key]=dict(state='unsupported',message='This method does not support the selected statistic.')
                    continue
                entry=known.get(model.key,{})
                if force:
                    entries[model.key]=(entry if active and entry.get('state')=='completed' else
                                        running.get(model.key,dict(state='queued')))
                    continue
                report=self.matching(context,model,request,coverage)
                if report:
                    reused[model.key]=report
                    entries[model.key]=({**entry,'completed_at':completed_timestamp(report)}
                                        if entry.get('state')=='completed' and entry.get('run_id')==report['run_id']
                                        else dict(state='completed',run_id=report['run_id'],reused=True,
                                                  completed_at=completed_timestamp(report)))
                else:
                    entries[model.key]=running.get(model.key,dict(state='queued'))

            if nba_game_comparison(context) and NBA_PACE_METHODS & reused.keys() and len(reused)>1:
                samples={key:nba_report_sample(report) for key,report in reused.items()}
                if len(set(samples.values()))>1 or None in samples.values():
                    expected=self.nba_evaluation_sample(request,lower,upper,now)
                    for model in models:
                        if model.key not in reused or expected is not None and samples[model.key]==expected:continue
                        report=self.matching(context,model,request,coverage,sample=expected) if expected is not None else None
                        entries[model.key]=(dict(state='completed',run_id=report['run_id'],reused=True,
                                                 completed_at=completed_timestamp(report)) if report else
                                            running.get(model.key,dict(state='queued')))

            if reference and entries==known and (not force or active):return reference
            stamps=[entry['completed_at'] for entry in entries.values() if entry.get('completed_at')]
            if force and not active:
                stamps.extend(saved['created_at'] for model in models
                              for saved in self.backtesting.history(context['sport'],context['group'],model.key)
                              if all(saved.get(key)==request[key] for key in ('entity','team_filter','market')))
            manifest=(self.save({**active,'entries':entries}) if active else self.new(context,entries,request,
                      'performance-rerun' if force else 'performance',last_completed_at=max(stamps,default=None)))
            for key,entry in manifest['entries'].items():
                if entry['state']!='queued':continue
                try:
                    job=self.backtesting.start(sport=context['sport'],group=context['group'],key=key,tolerance=5,
                        display_label='Performance Summary · '+('All teams' if team=='__all__' else team),
                        force=force,**request)
                    entry.update(state='running',job_id=job)
                except (ValueError,OSError,RuntimeError) as exc:entry.update(state='failed',message=str(exc))
                self.save(manifest)
            if self.watch and not active and any(e['state'] in PENDING_STATES for e in entries.values()):
                threading.Thread(target=self.follow,args=(dict(context),manifest['id']),daemon=True,
                                 name='performance-'+manifest['id'][:8]).start()
            return manifest


def layout():
    return html.Section([
        dcc.Store(id='performance-context'),dcc.Store(id='performance-state'),dcc.Store(id='performance-rendered'),
        dcc.Store(id='performance-pages',data={},storage_type='session'),
        dcc.Interval(id='performance-poll',interval=1500,disabled=True),
        html.Section([
            html.Div('BACKTESTING',className='eyebrow accent'),html.H2('Performance Summary'),
            html.P('Saved backtests load automatically. NBA Game Outcome prefers a shared set of games for PACE and AODE comparisons. '
                   'Run missing simulations or rerun every available model with the selected settings.'),
            html.Div([
                field('Market group',dcc.Dropdown(id='performance-group',options=[dict(label=v,value=k) for k,v in GROUPS.items()],value='game-outcome',clearable=False)),
                field('Market type',dcc.Dropdown(id='performance-market',clearable=False)),
                field('Evaluation team',dcc.Dropdown(id='performance-team',options=[dict(label='All teams',value='__all__')],value='__all__',clearable=False)),
                field('Evaluation games',dcc.Input(id='performance-limit',type='text',value=NBA_EVALUATION_GAMES,debounce=True),
                      'Enter All or a number of recent games.'),
                field('Evaluation start (EDT)',dcc.DatePickerSingle(id='performance-start',display_format='MM/DD/YYYY',
                    placeholder='',clearable=True)),
                field('Evaluation end (EDT)',dcc.DatePickerSingle(id='performance-end',display_format='MM/DD/YYYY',
                    placeholder='',clearable=True)),
                field('Postseason',dcc.Dropdown(id='performance-playoffs',options=[dict(label='Regular season only',value='exclude'),dict(label='Include postseason',value='include')],value='include',clearable=False)),
                html.Div(field('Player reference line (optional)',dcc.Input(id='performance-line',type='number',step='any'),
                    'Required for Over accuracy, Brier score and log loss.'),id='performance-line-field',style={'display':'none'}),
                field('Error tolerance',dcc.Input(id='performance-tolerance',type='number',min=0,step='any',value=5)),
                field('Comparison sample',dcc.Dropdown(id='performance-basis',options=[dict(label='All evaluated observations per model',value='all'),
                    dict(label='Common evaluated observations',value='common')],value='all',clearable=False),
                    'The default matches each saved backtest. Common observations compares only games evaluated by every completed model.'),
            ],className='backtest-controls'),
            html.P(id='performance-input-status',className='backtest-status'),
            html.Button('Load performance / Run missing simulations',id='performance-load',n_clicks=0,className='apply-criteria-button'),
            html.Button('Rerun simulations',id='performance-rerun',n_clicks=0,className='export-button'),
        ],className='panel comparison-setup'),
        html.P(id='performance-status',className='backtest-status',role='status',**{'aria-live':'polite'}),
        html.Div(id='performance-results'),
    ],id='performance-summary-page',className='performance-summary-page',style={'display':'none'})


def evaluation_season(sport,day):
    # The 2019–20 NBA postseason extended into October, ahead of the December restart.
    if sport=='NBA' and date(2020,10,1)<=day<date(2020,12,22):
        return 2019
    return active_season(sport,day)


def rolling_coverage(rows,intervals,window,days,seasons):
    """Summarize the full sample before reducing the number of displayed points."""
    samples=list(accumulate((bounds is not None for bounds in intervals),initial=0))
    hits=list(accumulate((bounds is not None and bounds[0]<=row['actual']<=bounds[1]
                          for row,bounds in zip(rows,intervals)),initial=0))
    step=max(1,math.ceil(len(rows)/150))
    endpoints={days[end-1]:end for end in [*range(step,len(rows),step),len(rows)]}
    day_ends=dict(zip(days,range(1,len(rows)+1)))
    for previous,current in pairwise(day_ends):
        if seasons[previous]!=seasons[current]:
            endpoints[previous]=day_ends[previous]
            endpoints[current]=day_ends[current]
    for day,end in sorted(endpoints.items()):
        start=max(0,end-window)
        count=samples[end]-samples[start]
        covered=hits[end]-hits[start]
        yield day,covered/count if count else None,[covered,count,end-start]


def prediction_groups(rows):
    predicted=np.asarray([row['predicted'] for row in rows])
    actual=np.asarray([row['actual'] for row in rows])
    # Quantile boundaries keep dense regions readable without splitting tied forecasts.
    edges=np.unique(np.quantile(predicted,np.linspace(0,1,min(10,len(rows))+1)))
    bins=np.searchsorted(edges[1:-1],predicted,side='right')
    for index in np.unique(bins):
        mask=bins==index
        yield float(predicted[mask].mean()),float(actual[mask].mean()),int(mask.sum())


def comparison_charts(data,metrics,basis,sport):
    summary=list(metrics.values());records=data.get('records',{})
    if not any(row.get('compared') for row in summary):
        return html.P('No shared evaluated observations to plot. Choose All evaluated observations per model to inspect each saved sample.',className='backtest-status')
    labels=[row['method'] for row in summary]
    rates=[row['range_accuracy'] for row in summary]
    hover=[[row['label'],row['range_samples'],row['compared']] for row in summary]
    accuracy=figure('Coverage of 80% prediction intervals','Model','Actual outcomes inside interval')
    accuracy.add_trace(go.Bar(x=labels,y=rates,
        marker_color=['#57dbc4' if rate is not None and rate>=.8 else '#ffa3af' for rate in rates],
        texttemplate='%{y:.1%}',textposition='outside',customdata=hover,
        hovertemplate='%{customdata[0]}<br>Coverage: %{y:.1%}<br>Hits / valid intervals: %{customdata[1]}<br>Compared: %{customdata[2]}<extra></extra>'))
    accuracy.update_layout(bargap=.42)
    accuracy.update_yaxes(range=[0,1.12],tickformat='.0%')

    window=max(100,math.ceil(max((len(rows) for rows in records.values()),default=0)/100))
    trend=figure('Rolling 80% interval coverage','Evaluated game day (EDT)',f'Trailing {window:,} observations')
    days_by_method={key:[eastern_datetime(row['date']).date() for row in rows] for key,rows in records.items()}
    game_days=sorted({day for days in days_by_method.values() for day in days})
    day_positions={day:index for index,day in enumerate(game_days,1)}
    seasons={day:evaluation_season(sport,day) for day in game_days}
    parity=figure('Predicted vs. actual','Mean prediction','Mean actual')
    widths=figure('80% prediction interval widths','Model','Width in statistic units')
    colors=('#57dbc4','#8197ff','#f6c667','#ef96d0')
    dashes=('solid','dash','dot','dashdot')
    trend_values=[]
    parity_values=[]
    for index,(key,rows) in enumerate(records.items()):
        if not rows:continue
        color=colors[index%len(colors)]
        intervals=[valid_prediction_interval(row) for row in rows]
        days,coverage,counts=zip(*rolling_coverage(rows,intervals,window,days_by_method[key],seasons))
        valid_coverage=[value for value in coverage if value is not None]
        trend_values.extend(valid_coverage)
        if valid_coverage:
            trend.add_trace(go.Scatter(x=[day_positions[day] for day in days],y=coverage,name=key.upper(),
                mode='lines' if len(valid_coverage)>1 else 'markers',connectgaps=False,
                marker=dict(color=color,size=7),line=dict(color=color,width=2,dash=dashes[index%len(dashes)]),
                customdata=counts,text=[day.isoformat() for day in days],
                hovertemplate='%{text}<br>Coverage: %{y:.1%}<br>Hits / valid intervals: '
                '%{customdata[0]} / %{customdata[1]}<br>Observations in window: %{customdata[2]}<extra>%{fullData.name}</extra>'))

        predictions,actuals,counts=zip(*prediction_groups(rows))
        parity_values.extend([*predictions,*actuals])
        parity.add_trace(go.Scatter(x=predictions,y=actuals,name=key.upper(),mode='lines+markers',
            line=dict(color=color,dash=dashes[index%len(dashes)]),marker=dict(size=7),customdata=counts,
            hovertemplate='Mean prediction: %{x:.2f}<br>Mean actual: %{y:.2f}<br>Observations: %{customdata}<extra>%{fullData.name}</extra>'))

        span=[bounds[1]-bounds[0] for bounds in intervals if bounds is not None]
        if span:
            p05,q1,median,q3,p95=np.percentile(span,[5,25,50,75,95]).tolist()
            widths.add_trace(go.Box(x=[key.upper()],name=key.upper(),q1=[q1],median=[median],q3=[q3],
                lowerfence=[p05],upperfence=[p95],boxpoints=False,marker_color=color,showlegend=False))

    for chart in (accuracy,trend):
        chart.add_hline(y=.8,line_dash='dash',line_color='#f6c667',annotation_text='80% target')
    for chart,empty in ((accuracy,all(rate is None for rate in rates)),(trend,not trend_values),(widths,not widths.data)):
        if empty:
            chart.add_annotation(text='No valid 80% intervals in these saved results.',showarrow=False,x=.5,y=.5,xref='paper',yref='paper')
    if game_days:
        ticks=[game_days[i] for i in np.linspace(0,len(game_days)-1,min(7,len(game_days)),dtype=int)]
        trend.update_xaxes(type='linear',tickmode='array',tickvals=[day_positions[day] for day in ticks],
                           ticktext=[day.isoformat() for day in ticks])
        for previous,current in pairwise(game_days):
            if seasons[previous]!=seasons[current]:
                trend.add_vline(x=day_positions[current]-.5,line_color='#b7b6ff',line_width=2,layer='below')
    trend.update_yaxes(range=[max(0,min([.7,*trend_values])-.04),min(1.04,max([.9,*trend_values])+.04)],tickformat='.0%')
    if parity_values:
        low,high=min(parity_values),max(parity_values)
        pad=max(.5,(high-low)*.06)
        parity.add_shape(type='line',x0=low-pad,x1=high+pad,y0=low-pad,y1=high+pad,
                         line=dict(color='#a8b8cc',dash='dash',width=1),layer='below')
        parity.update_xaxes(range=[low-pad,high+pad])
        parity.update_yaxes(range=[low-pad,high+pad])
    widths.update_yaxes(rangemode='tozero')
    charts=[
        (accuracy,'Teal bars meet or exceed 80% coverage. Coral bars fall below it. Wider prediction intervals can increase coverage.',True),
        (trend,f'Coverage over up to {window:,} trailing evaluated observations. Purple lines mark season changes. '
         'Hover for dates and interval counts. '+
         ('Models use the same shared observations.' if basis=='common' else 'Each model uses its own evaluated observations.'),True),
        (parity,'Points group similar predictions. Above the diagonal, the model tended to underpredict. Below it, the model tended to overpredict.',False),
        (widths,'Boxes show the middle 50% of interval widths. Whiskers span the 5th to 95th percentiles. Read narrower intervals alongside coverage.',False),
    ]
    return html.Div([html.Div([dcc.Graph(figure=chart,config={'displaylogo':False}),
                              html.P(note,className='backtest-status backtest-chart-note')],
                              className='panel backtest-chart'+(' performance-chart-wide' if wide else ''))
                     for chart,note,wide in charts],className='performance-chart-grid')


def render(manager,manifest,market,tolerance,basis='all'):
    context=manifest['context'];reports=manager.reports(manifest)
    target='total' if market=='total' else 'margin'
    if basis not in {'common','all'}:raise ValueError('Choose a comparison sample.')
    data=compare_reports(context,reports,target,basis,tolerance) if reports else dict(summary=[],common=0,conflicting_actuals=0)
    metrics={r['method'].lower():r for r in data['summary']}
    for key,metric in metrics.items():metric.update(range_accuracy(data['records'][key]))
    nba_games=nba_game_comparison(context)
    mixed=False
    if nba_games and NBA_PACE_METHODS & reports.keys() and len(reports)>1 and not manifest.get('matched_nba_sample'):
        samples={nba_report_sample(report) for report in reports.values()}
        mixed=len(samples)>1 or None in samples
    probability=context['group']=='player-stats' or market!='total'
    columns=[('range_accuracy','Accuracy (80% range)'),('range_samples','80% range hits / samples'),
             ('compared','Compared'),('evaluated','Evaluated'),('skipped','Skipped'),('mae','MAE'),('rmse','RMSE'),('bias','Bias'),
             ('within_tolerance','Within tolerance'),('baseline_mae','Baseline MAE')]
    if probability:columns += [('accuracy','Over accuracy' if context['group']=='player-stats' else 'Winner accuracy'),
                              ('probability_samples','Probability samples'),('brier','Brier score'),('log_loss','Log loss')]
    rows=[]
    issues=[]
    for model in available_models(context['sport'],context['group']):
        entry=manifest['entries'].get(model.key,{})
        metric=metrics.get(model.key,{})
        report=reports.get(model.key)
        stamp=completed_timestamp(report) if report else None
        state=entry.get('state')
        status={'completed':'Completed','queued':'Running','running':'Running','pausing':'Pausing','paused':'Paused',
                'different sample':'Different sample'}.get(state,'')
        label=model_name(model,context['sport'])
        if state in {'failed','interrupted','unsupported'}:
            issues.append(html.Li(f"{label} · {entry.get('message') or state.capitalize()}"))
        elif report and not report['records']:
            reasons='; '.join(dict.fromkeys(r.get('reason','') for r in report.get('skipped',[])))[:500]
            issues.append(html.Li(f'{label} · {reasons or "No evaluated observations."}'))
        cells=[]
        for key,_ in columns:
            value=metric.get(key)
            if value is not None:value=f'{value:.1%}' if key in {'range_accuracy','accuracy','within_tolerance'} else f'{value:.3f}' if isinstance(value,float) else str(value)
            cells.append(html.Td(value if value is not None else '—'))
        saved=[html.A('Open results',href=summary_href(context,model.key,report['run_id'],target,basis,reports,tolerance)),
               html.Time(format_backtest_time(stamp),dateTime=stamp)] if stamp else None
        compared=data.get('records',{}).get(model.key,[])
        span=(f"{eastern_datetime(compared[0]['date']).date()} to {eastern_datetime(compared[-1]['date']).date()}"
              if nba_games and compared else '—')
        rows.append(html.Tr([html.Th(label,scope='row'),html.Td(status),*cells,*([html.Td(span)] if nba_games else []),
                             html.Td(saved,className='performance-saved-run')]))
    request=manifest['settings'];team=request.get('team_filter') or request['entity']
    scope=[context['sport'],market.removeprefix('player_').replace('_',' ').title(),
           'All teams' if team=='__all__' else team]
    if manifest.get('source')=='latest-saved' and not manifest.get('matched_nba_sample'):
        scope.append('Latest saved runs')
    else:
        if manifest.get('matched_nba_sample'):scope.append('Matched saved NBA sample')
        scope.extend([evaluation_sample(request['limit']),
                      'Regular season + postseason' if request['include_playoffs'] else 'Regular season'])
        if request['start']:
            scope.append(f"From {request['start']}")
        if request['end']:
            scope.append(f"Through {request['end']}")
    if context['group']=='player-stats' and request.get('line') is not None:
        scope.append(f"Reference line {request['line']:g}")
    scope.append(f"Shared sample ({data['common']:,})" if basis=='common' else 'Per-model samples')
    metric_note=('80% coverage = hits ÷ valid intervals. Bias = mean prediction error (predicted − actual). '
                 f'Within tolerance = share with absolute error ≤ {tolerance:g}.')
    if context['group']=='player-stats' and any(metric['interval_level']==.9 for metric in metrics.values()):
        metric_note+=' Rerun legacy 90% simulations for 80% coverage.'
    return html.Section([
        html.H3('Model accuracy'),html.P(' · '.join(scope),className='backtest-applied'),
        html.P(metric_note,className='backtest-status'),
        html.P('This comparison uses the forecasts saved with these runs. Replays on updated historical inputs can produce different estimates.',
               className='backtest-status') if manifest.get('matched_nba_sample') else None,
        html.P('The saved NBA runs use different game sets or forecast cutoffs. Choose Common evaluated observations to compare their overlap, '
               'or load one evaluation scope to run missing simulations.',className='backtest-status') if mixed else None,
        html.P(f"{data['conflicting_actuals']:,} conflicting outcomes excluded from the shared sample.",className='backtest-status') if data['conflicting_actuals'] else None,
        html.P(f"{data['conflicting_cutoffs']:,} games with different forecast cutoffs excluded from the shared sample.",
               className='backtest-status') if data.get('conflicting_cutoffs') else None,
        html.Div(html.Table([html.Thead(html.Tr([html.Th(label,scope='col') for label in
            ['Model','Status',*[label for _,label in columns],*(['Compared dates (ET)'] if nba_games else []),'Saved simulation']])),html.Tbody(rows)],className='mispricing-table'),className='mispricing-table-scroll'),
        html.Details([html.Summary('Simulation issues'),html.Ul(issues)],className='backtest-status performance-run-issues') if issues else None,
        comparison_charts(data,metrics,basis,context['sport']),
    ],className='panel comparison-summary')


def register(app,backtesting):
    manager=PerformanceSummaries(backtesting)
    selectors = vars(backtesting).get('selectors', backtesting)

    @scoped_callback(app,'backtesting',Output('performance-summary-page','style'),Output('performance-context','data'),Output('performance-line-field','style'),
                  Input('workspace-page','value'),Input('sport','value'),Input('market-url','hash'),Input('performance-group','value'),
                  State('performance-context','data'))
    def performance_context(page,sport,location_hash,group,current=False):
        active=page=='backtesting' and sport in SPORTS and location_hash==PERFORMANCE_ROUTE and group in GROUPS
        if not active and current is None:raise PreventUpdate
        return ({} if active else {'display':'none'},dict(sport=sport,group=group) if active else None,
                {} if group=='player-stats' else {'display':'none'})

    @app.callback(Output('performance-market','options'),Output('performance-market','value'),Output('performance-team','options'),
                  Output('performance-team','value'),Output('performance-input-status','children'),Input('performance-context','data'),
                  State('performance-market','value'),State('performance-team','value'))
    def performance_options(context,market,team):
        if not context:raise PreventUpdate
        player=context['group']=='player-stats';teams={};errors=[]
        for model in available_models(context['sport'],context['group']):
            for saved in backtesting.history(context['sport'],context['group'],model.key):
                name=saved.get('team_filter') if player else saved.get('entity')
                if name and name!='__all__':teams[name]=dict(label=name,value=name)
            if player and model.key!='whp':continue
            try:
                if player and selectors is not backtesting:
                    _,names=selectors.player_menu(context['sport'])
                else:
                    entities,_,frame=selectors.options(context['sport'],context['group'],model.key,'__all__')
                    names=frame.team.dropna().astype(str).unique() if player else [o['value'] for o in entities if o['value']!='__all__']
                for name in names:
                    teams[name]=dict(label=name,value=name)
            except (DataSourceError,OSError,ValueError,TypeError) as exc:errors.append(model.key.upper()+': '+str(exc))
        markets=([dict(label=m.removeprefix('player_').replace('_',' ').title(),value=m) for m in (NBA if context['sport']=='NBA' else FOOTBALL)] if player else GAME_MARKETS)
        options=[dict(label='All teams',value='__all__'),*[teams[k] for k in sorted(teams)]]
        return markets,market if market in {m['value'] for m in markets} else markets[0]['value'],options,team if team in teams else '__all__',(
            'Sport defaults and Model Default lookback. '+('NBA game runs download missing older history automatically. '
                if context['sport']=='NBA' and context['group']=='game-outcome' else 'Saved inputs only. ')+(' · '.join(errors) if errors else
            'NFL player markets evaluate regular contributors using strictly pregame workload from the prior 3 team games.'
            if player and context['sport']=='NFL' else 'Player markets evaluate all eligible players on the selected team(s).'))

    @app.callback(Output('performance-state','data'),Output('performance-status','children'),Output('performance-pages','data'),
                  Output('performance-limit','value'),Output('performance-start','date'),Output('performance-end','date'),
                  Output('performance-playoffs','value'),Output('performance-line','value'),
                  Input('performance-load','n_clicks'),Input('performance-context','data'),Input('performance-poll','n_intervals'),
                  Input('performance-market','value'),Input('performance-team','value'),State('performance-limit','value'),
                  State('performance-start','date'),State('performance-end','date'),State('performance-playoffs','value'),State('performance-line','value'),
                  State('performance-state','data'),State('performance-pages','data'),
                  Input('performance-rerun','n_clicks'),prevent_initial_call=True)
    def performance_load(clicks,context,tick,market,team,limit,start,end,playoffs,line,current,pages,reruns=0):
        unchanged=(no_update,)*5
        if not context:return no_update,no_update,no_update,*unchanged
        pages=dict(pages or {});page=context['sport']+'/'+context['group']
        fresh=ctx.triggered_id=='performance-context' and (not current or current.get('context')!=context)
        default=NBA_EVALUATION_GAMES if context['sport']=='NBA' else 'All'
        try:
            restore=False
            if ctx.triggered_id in {'performance-load','performance-rerun'}:
                force=ctx.triggered_id=='performance-rerun'
                if not (reruns if force else clicks):raise PreventUpdate
                request=settings(context,market,team,limit,start,end,playoffs,line)
                manifest=manager.ensure(context,request,team,force=force)
            elif ctx.triggered_id=='performance-poll':
                identity=pages.get(page)
                if not identity:raise PreventUpdate
                manifest=manager.refresh(context,identity)
                if not manifest:return None,'Saved performance summary is unavailable. Load performance to rebuild it.',no_update,*unchanged
            else:
                scope=settings(context,market,team,100)
                previous=manager.refresh(context,pages[page]) if pages.get(page) else None
                running=previous and any(e['state'] in PENDING_STATES for e in previous['entries'].values())
                manifest=(previous if running and all(previous['settings'].get(k)==scope[k] for k in ('entity','team_filter','market'))
                          else manager.latest(context,market,team))
                if not manifest:
                    return (None,'No saved backtests for this category, market and team. Use Load performance / Run missing simulations to create them.',
                            no_update,default if fresh else no_update,*unchanged[1:])
                restore=manifest.get('source')!='latest-saved' or manifest.get('matched_nba_sample') or parse_evaluation_limit(limit)!='all'
            if manifest.get('source')!='latest-saved':pages[page]=manifest['id']
            running=sum(e['state'] in {'queued','running'} for e in manifest['entries'].values())
            paused=sum(e['state'] in {'paused','pausing'} for e in manifest['entries'].values())
            complete=sum(e['state']=='completed' for e in manifest['entries'].values())
            reused=sum(e['state']=='completed' and e.get('reused',False) for e in manifest['entries'].values())
            status=(f'Latest saved backtests · {complete} models.'
                    if manifest.get('source')=='latest-saved' else
                    f'{complete} models completed'+(f' ({reused} loaded from saved runs)' if reused else '')+
                    f' · {running} running'+(f' · {paused} paused or pausing' if paused else '')+'.' +
                    (' Jobs continue while you visit another page.' if running else ''))
            if ctx.triggered_id=='performance-poll' and current==manifest:raise PreventUpdate
            if manifest.get('matched_nba_sample'):
                status=f'Matched saved NBA backtests · {complete} models used the same evaluation games.'
            stamps=[entry['completed_at'] for entry in manifest['entries'].values() if entry.get('completed_at')]
            if last:=manifest.get('last_completed_at'):stamps.append(last)
            if stamps:status+=f' Last run completed {format_backtest_time(max(stamps))}.'
            request=manifest['settings']
            controls=('All' if request['limit']=='all' else request['limit'],request['start'],request['end'],
                      'include' if request['include_playoffs'] else 'exclude',request['line']) if restore else unchanged
            if manifest.get('source')=='latest-saved' and (fresh or context['sport']=='NBA'):
                controls=(default if fresh else no_update,*controls[1:])
            return manifest,status,pages,*controls
        except (ValueError,TypeError,OSError,DataSourceError) as exc:
            return no_update,str(exc),no_update,default if fresh else no_update,*unchanged[1:]

    app.clientside_callback('''function(context,state){return !context||!state||state.context.sport!==context.sport||
        state.context.group!==context.group||!Object.values(state.entries).some(e=>['running','queued','paused','pausing'].includes(e.state));}''',
        Output('performance-poll','disabled'),Input('performance-context','data'),Input('performance-state','data'))

    @scoped_callback(app,'backtesting',Output('performance-results','children'),Output('performance-rendered','data'),Input('performance-state','data'),
                  Input('performance-context','data'),Input('performance-market','value'),Input('performance-team','value'),Input('performance-limit','value'),
                  Input('performance-start','date'),Input('performance-end','date'),Input('performance-playoffs','value'),Input('performance-line','value'),
                  Input('performance-tolerance','value'),State('performance-rendered','data'),Input('performance-basis','value'))
    def performance_results(manifest,context,market,team,limit,start,end,playoffs,line,tolerance,previous,basis='all'):
        if not context:raise PreventUpdate
        try:
            request=settings(context,market,team,limit,start,end,playoffs,line)
            if isinstance(tolerance,bool) or not isinstance(tolerance,(int,float)) or not math.isfinite(tolerance) or tolerance<0:raise ValueError('Choose a finite, nonnegative error tolerance.')
            applied=manifest['settings'] if manifest else {}
            latest=manifest and manifest.get('source')=='latest-saved'
            if latest and (request['limit']=='all' or context['sport']=='NBA' and request['limit']==NBA_EVALUATION_GAMES):
                matching=all(applied.get(key)==request[key] for key in ('entity','market','team_filter'))
            else:
                matching=({**applied,'lookback':None} if latest else applied)==request
            if not manifest or manifest['context']!=context or not matching:
                return html.P('Load performance to see results for these filters.',className='backtest-status'),None
            # Keep the live progress store up to date without reading all
            # completed reports and rebuilding four charts on every tick.
            signature=[manifest['id'],displayed_entries(manifest['entries']),market,tolerance,basis]
            if signature==previous:raise PreventUpdate
            return manager.presentation(manifest,market,tolerance,basis),signature
        except (ValueError,TypeError,OSError,DataSourceError) as exc:return html.P(str(exc),className='backtest-status'),None

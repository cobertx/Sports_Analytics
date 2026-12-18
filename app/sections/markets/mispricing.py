"""Rank saved game and player selections with the same probabilities as market tabs."""

import math
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from itertools import islice
from threading import Lock

from dash import dcc, html
from app.components.presentation import signed_state
from models.season_weights import POLICY_VERSION

from app.sections.markets.market_view import MARKET_NAMES, _line_values, criteria_match, player_probability_chart, probability_text, selection_text
from app.sections.markets import prop_probability, quick_methods, quick_visibility
from app.sections.market_structure.market_structure_link import line_actions
from app.sections.markets.quick_methods import GAME_METHODS,PLAYER_METHODS,game_methods as supported_game_methods,game_options,player_methods as supported_player_methods
from app.sections.markets.lazy_markets import markets as lazy_markets
from sports_analytics.filter_jobs import forecast_progress
from sports_analytics.history_freshness import ScanInputs, saved_nba_history


FILTER_CATEGORY = 'Mispricing'
ALL_PROBABILITIES = dict(probability=-1, edge=-2)
QUICK_DEFAULT_PROBABILITY = 80
QUICK_DEFAULT_EDGE = 5
METHOD_WORKERS=2
_method_workers=ThreadPoolExecutor(max_workers=METHOD_WORKERS,thread_name_prefix='market-filter')
_college_preparation=Lock()


def quick_controls(prefix, result_id, *, heading=True):
    return html.Section([
        dcc.Interval(id=prefix+'-quick-poll',interval=500,disabled=True),
        html.H3('Quick Filtering') if heading else None,
        html.P('Each selection must pass both thresholds under every assigned method.',className='ppp-comparison-note'),
        quick_methods.market_panel(prefix),
        html.Details([
            html.Summary('Settings for individual prompts'),
            html.P('Override a market’s settings for a particular player or team. Blank thresholds inherit the market’s values. '
                   'Clear a method list to skip that prompt.',className='ppp-comparison-note'),
            dcc.Loading(html.Div(id=prefix+'-quick-prompts'),delay_show=500,color='#57dbc4'),
        ],id=prefix+'-quick-prompts-panel',open=False,className='quick-prompt-panel'),
        quick_defaults(prefix,prefix+'-quick-filter','Quick Filtering'),
        quick_visibility.feedback(prefix,result_id,starting=quick_start_progress(prefix)),
    ], className='quick-filter-section')


def quick_defaults(prefix,button_id,button_text):
    def field(label, control):
        return html.Div([html.Label(label, htmlFor=control.id), control], className='field')
    return html.Section([
        html.H4('Defaults for all prompts'),
        html.Div([
            field('Game Outcome methods', dcc.Dropdown(id=prefix+'-quick-game-methods', multi=True,
                options=game_options('NBA'), value=list(supported_game_methods('NBA')), clearable=True)),
            field('Player Forecast methods', dcc.Dropdown(id=prefix+'-quick-player-methods', multi=True,
                options=quick_methods.player_options(detailed=prefix!='summary'),
                value=list(PLAYER_METHODS), clearable=True)),
        ], className='forecast-methods'),
        html.Div([
            field('Estimated Probability (%)', dcc.Input(id=prefix+'-quick-probability', type='number',
                value=QUICK_DEFAULT_PROBABILITY, min=0, max=100, step='any')),
            field('Edge (percentage points)', dcc.Input(id=prefix+'-quick-edge', type='number',
                value=QUICK_DEFAULT_EDGE, min=-100, max=100, step='any')),
        ], className='criteria-controls'),
        html.Div([
            dcc.Checklist(id=prefix+'-quick-all-defaults',options=[dict(label='Use defaults for every prompt',value='all')],
                          value=[],persistence=True,persistence_type='session'),
            html.Button(button_text,id=button_id,n_clicks=0,className='apply-criteria-button quick-filter-button'),
        ],className='quick-default-actions'),
    ],className='quick-defaults')


def selected_methods(game_methods, player_methods, sport=None):
    def validate(values, supported):
        if not isinstance(values, list) or not values or any(value not in supported for value in values):
            raise ValueError('Select at least one supported Game Outcome method and one Player Forecast method.')
        return list(dict.fromkeys(values))
    return validate(game_methods, supported_game_methods(sport)), validate(player_methods, supported_player_methods(sport))


def quick_progress(progress, prefix, *, job=None, run=None, **props):
    percent=progress['percent']
    return html.Div([
        html.Div([html.Strong('Quick Filtering'),html.Span(f'{percent}%',className='backtest-job-percent') if percent is not None else None],
                 className='backtest-job-heading'),
        quick_visibility.progress_meter(percent,'Quick Filtering calculation'),
        html.Small(html.Span(progress['message'],role='status'),className='backtest-job-message'),
    ],id=prefix+'-quick-progress',className='quick-filter-progress',
        **{'data-quick-job':quick_visibility.progress_key(job,run)}, **props)


def quick_start_progress(prefix):
    return quick_progress(dict(percent=None,message='Starting Quick Filtering…'),prefix+'-starting',
                          hidden=True,**{'data-quick-scope':None,'data-quick-starter':''})


def run_forecasts(tasks, sport, report=None, *, use_saved_history=False):
    inputs = ScanInputs() if use_saved_history and sport == 'NBA' else None

    def evaluate(task):
        if inputs is not None:
            with saved_nba_history(inputs):
                return task()
        return task()

    forecast_progress(report,0,len(tasks))
    values={}
    # College preparation writes shared historical files. Keep those fits serial.
    if sport == 'NCAAF':
        with _college_preparation:
            for key,task in tasks.items():
                values[key]=task()
                forecast_progress(report,len(values),len(tasks))
    else:
        # Keep later methods from one scan out of the shared queue until a slot
        # opens so another game's scan can use a worker without waiting for them.
        # Start long NBA league fits early so the second worker can finish
        # shorter methods during the scan. Return the requested order below.
        priority = {'PGE': 0, 'OAM': 1, 'ELO': 2}
        ordered = (sorted(tasks.items(), key=lambda item: priority.get(item[0], 3))
                   if use_saved_history and sport == 'NBA' else tasks.items())
        remaining = iter(ordered)
        pending = {_method_workers.submit(evaluate,task):key for key,task in islice(remaining,METHOD_WORKERS)}
        while pending:
            completed, _ = wait(pending, return_when=FIRST_COMPLETED)
            for future in completed:
                values[pending.pop(future)]=future.result()
                forecast_progress(report,len(values),len(tasks))
                next_method=next(remaining,None)
                if next_method:
                    key,task=next_method
                    pending[_method_workers.submit(evaluate,task)]=key
    return {key:values[key] for key in tasks}


def consensus_rankings(groups, criteria, selection_key):
    """Intersect available estimates within each market type, then apply strict criteria."""
    matches=[]; evaluated=unavailable=0
    for rankings in groups:
        if not rankings:continue
        indexed=[(method, {selection_key(item): item for item in ranked['matches']}) for method, ranked in rankings]
        available=set.intersection(*(set(items) for _, items in indexed))
        evaluated+=len(available)
        first=rankings[0][1]
        unavailable+=first['evaluated']+first['unavailable']-len(available)
        # Keep every method in the intersection and materialize display
        # details only for qualifying quotes. The final sort breaks all ties.
        for key in available:
            probability=min(items[key]['probability'] for _,items in indexed)
            edge=min(items[key]['edge'] for _,items in indexed)
            if criteria_match(probability, edge, criteria):
                estimates=[dict(method=method, probability=items[key]['probability'], edge=items[key]['edge']) for method, items in indexed]
                matches.append({**indexed[0][1][key], 'probability':probability, 'edge':edge,
                                'method':', '.join(method for method, _ in indexed), 'estimates':estimates})
    matches.sort(key=lambda item:(-item['edge'], -item['probability'], selection_key(item)))
    return dict(matches=matches, evaluated=evaluated, unavailable=unavailable, consensus=True)


def method_details(item):
    if 'estimates' not in item:return item['method']
    return [html.Div(f"{value['method']}: {probability_text(value['probability'])} / {100*value['edge']:+.2f} pp")
            for value in item['estimates']]


def criteria_values(probability, edge):
    if not (quick_methods.valid_threshold('probability',probability) and quick_methods.valid_threshold('edge',edge)):
        raise ValueError('Enter an Estimated Probability from 0 to 100 and an Edge from -100 to 100. Previous criteria remain applied.')
    return dict(probability=probability / 100, edge=edge / 100)


def quick_threshold_text(criteria,ranked):
    if ranked.get('custom_criteria'):
        return (f"Default thresholds are probability > {criteria['probability']*100:g}% and edge > {criteria['edge']*100:g} pp. "
                'Custom thresholds apply to their market or prompt.')
    return f"Estimated probability > {criteria['probability']*100:g}% and edge > {criteria['edge']*100:g} percentage points."


def filter_context(location_hash, selection, method, player_method, criteria):
    return dict(location=location_hash, snapshot=selection, game_method=method or 'PPP',
                player_method=player_method or 'WHP', criteria=criteria,weighting_policy=POLICY_VERSION)


def rank_markets(snapshot, game_forecast, player_forecast, criteria, method='PPP', player_method='WHP'):
    matches=[]
    evaluated=unavailable=0
    for index,row in enumerate(snapshot['rows']):
        player=row['market_key'].startswith('player_')
        forecast=player_forecast if player else game_forecast
        try:
            implied,estimate,edge=_line_values(row,forecast)
            probability=estimate.probability if estimate is not None else None
        except (TypeError,ValueError,OverflowError):
            implied=probability=edge=None
        if not all(isinstance(value,(int,float)) and math.isfinite(value) for value in (implied,probability,edge)):
            unavailable+=1
            continue
        if not (0<=implied<=1 and 0<=probability<=1):
            unavailable+=1
            continue
        evaluated+=1
        if criteria_match(probability,edge,criteria):
            matches.append(dict(index=index,row=row,probability=probability,implied=implied,edge=edge,
                                method=player_method if player else method))
    matches.sort(key=lambda item:(-item['edge'],-item['probability'],item['index']))
    # A duplicated provider quote should not occupy two of the top three slots.
    seen=set();unique=[]
    for item in matches:
        row=item['row']
        identity=(row['market_key'],row['subject'],row['selection'],row['line'])
        if identity in seen:continue
        seen.add(identity);unique.append(item)
    return dict(matches=unique,evaluated=evaluated,unavailable=unavailable,total=len(snapshot['rows']))


def results(snapshot, ranked, criteria, errors=(), *, player_forecasts=None):
    consensus=ranked.get('consensus',False)
    matches=ranked['matches']
    blocked=ranked['evaluated']==0 and ranked['unavailable']>0
    view = panel = None
    if player_forecasts and any(prop_probability.sportsbook_line(item['row']) for item in matches):
        view, panel = prop_probability.mount(lambda key, selection: player_probability_chart(
            snapshot, key, {method: player_forecasts[method] for method in selection['methods'] if method in player_forecasts}))

    def table_row(item, rank):
        methods = [estimate['method'] for estimate in item['estimates']] if 'estimates' in item else [item['method']]
        row = item['row']
        label, action = prop_probability.row_action(selection_text(row), prop_probability.sportsbook_line(row), view, methods=methods)
        return html.Tr([
            html.Td(rank),html.Td([label,*line_actions(snapshot,row,surface='quick-filter',grouped=True)]),
            html.Td(MARKET_NAMES.get(row['market_key'],(row['market'],))[0]),
            html.Td(method_details(item)),html.Td(f"{row['odds']:+g}"),
            html.Td(probability_text(item['implied'])),html.Td(probability_text(item['probability'])),
            html.Td(f"{item['edge']*100:+.2f}",className='mispricing-edge',**{'data-sign':signed_state(item['edge'])}),
        ], **action)

    def table(items,start):
        return html.Div(html.Table([
            html.Thead(html.Tr([html.Th(label,scope='col') for label in
                ['Rank','Selection','Market','Method (probability / edge)' if consensus else 'Method','Market odds','Market implied',
                 'Lowest probability' if consensus else 'Estimated probability','Lowest edge (pp)' if consensus else 'Edge (pp)']])),
            html.Tbody([table_row(item,i) for i,item in enumerate(items,start)] or [html.Tr(html.Td('No qualifying markets.',colSpan=8))]),
        ],className='mispricing-table'),className='mispricing-table-scroll',tabIndex=0,role='region',
            **{'aria-label':f'Filtered selections starting at rank {start}'})

    return html.Div([
        html.Div([
            html.Strong('No quotes could be evaluated.' if blocked else
                        f"Filtering complete. {len(matches)} qualifying selections across this game's saved markets."),
            html.Span(f" {quick_threshold_text(criteria,ranked)} "
                      f"{ranked['evaluated']} quotes evaluated; {ranked['unavailable']} unavailable quotes excluded."
                      +(f" {ranked['excluded']} quotes skipped by prompt selection." if ranked.get('excluded') else '')),
        ],className='criteria-evaluation'+(' criteria-evaluation-no-match' if not matches else ''),role='status'),
        html.P('Quick Filtering uses saved NBA history. Source refreshes run in the background.',
               className='ppp-comparison-note') if snapshot.get('sport')=='NBA' else None,
        *[html.P(error,className='ppp-comparison-note' if error.startswith('Game injuries:') else 'mispricing-error',role='status') for error in errors if error],
        html.Section([html.H3('Top 3 by edge'),table(matches[:3],1)],className='mispricing-top') if not blocked else None,
        html.Section([html.H3('Remaining qualifying markets'),
            lazy_markets.panel(lazy_markets.view(),0,lambda count:table(matches[3:3+count],4),
                               max(0,len(matches)-3),size=50)],className='mispricing-remaining') if not blocked else None,
        panel,
    ],className='mispricing-results')

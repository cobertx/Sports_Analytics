"""Rank saved quotes while preserving the underlying market-tab estimates."""

import math
from collections import Counter
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from itertools import islice
from threading import Lock

from dash import dcc, html
from app.components.presentation import signed_state
from models.season_weights import POLICY_VERSION
from models.Game_Outcome.PPP.PPP import fair_american_odds

from app.sections.markets.market_view import MARKET_NAMES, _line_values, criteria_match, player_probability_chart, probability_text, selection_text
from app.sections.markets import prop_probability, quick_methods, quick_visibility
from app.sections.market_structure.market_structure_link import line_actions
from app.sections.markets.quick_methods import GAME_METHODS,PLAYER_METHODS,game_methods as supported_game_methods,game_options,player_methods as supported_player_methods
from app.sections.markets.lazy_markets import markets as lazy_markets
from sports_analytics.filter_jobs import forecast_progress
from sports_analytics import nba_quick_probability
from app.sections.information.availability_view import injury_cards, line_impact
from sports_analytics.history_freshness import ScanInputs, saved_nba_history, shared_scan_inputs
from sports_analytics.nfl_markets import SPORTSBOOK_NAMES


FILTER_CATEGORY = 'Mispricing'
ALL_PROBABILITIES = dict(probability=-1, edge=-2)
QUICK_DEFAULT_PROBABILITY = 80
QUICK_DEFAULT_EDGE = 5
METHOD_WORKERS=2
_method_workers=ThreadPoolExecutor(max_workers=METHOD_WORKERS,thread_name_prefix='market-filter')
_college_preparation=Lock()


def chart_criteria_controls(prefix):
    """Local highlights on the displayed forecast, independent of Quick Filtering."""
    def field(label,key,value,minimum):
        name=prefix+'-chart-'+key
        return html.Div([html.Label(label,htmlFor=name),
                         dcc.Input(id=name,type='number',value=value,min=minimum,max=100,step='any')],className='field')
    return html.Section([
        dcc.Store(id=prefix+'-chart-criteria'),
        html.H3('Apply Criteria'),
        html.P('Highlight selections that exceed both thresholds with the selected forecast method.',
               className='ppp-comparison-note'),
        html.Div([
            field('Calculated probability above (%)','probability',75,0),
            field('Edge above (percentage points)','edge',5,-100),
            html.Button('Apply Criteria',id=prefix+'-chart-apply',n_clicks=0,className='apply-criteria-button'),
        ],className='criteria-controls'),
        html.Div(id=prefix+'-chart-criteria-status',role='status',className='criteria-status'),
    ],className='market-criteria summary-chart-criteria')


def quick_controls(prefix, result_id, *, heading=True):
    return html.Section([
        dcc.Interval(id=prefix+'-quick-poll',interval=500,disabled=True),
        html.H3('Quick Filtering') if heading else None,
        html.P('Each selection must pass both thresholds under every assigned method.',className='ppp-comparison-note'),
        quick_methods.market_panel(prefix),
        prompt_panel(prefix),
        quick_defaults(prefix,prefix+'-quick-filter','Quick Filtering'),
        quick_visibility.feedback(prefix,result_id,starting=quick_start_progress(prefix)),
    ], className='quick-filter-section')


def prompt_panel(prefix):
    return html.Details([
        html.Summary('Settings for individual prompts'),
        html.P('Override a market’s settings for a particular player or team. Blank thresholds inherit the market’s values. '
               'Clear a method list to skip that prompt.',className='ppp-comparison-note'),
        dcc.Loading(html.Div(id=prefix+'-quick-prompts'),delay_show=500,color='#57dbc4'),
    ],id=prefix+'-quick-prompts-panel',open=False,className='quick-prompt-panel')


def quick_defaults(prefix,button_id,button_text):
    def field(label, control):
        return html.Div([html.Label(label, htmlFor=control.id), control], className='field')
    return html.Section([
        html.H4('Defaults for all prompts'),
        html.Div([
            field('Game Outcome methods', dcc.Dropdown(id=prefix+'-quick-game-methods', multi=True,
                options=game_options('NBA'), value=list(supported_game_methods('NBA')), clearable=True)),
            field('Player Forecast methods', dcc.Dropdown(id=prefix+'-quick-player-methods', multi=True,
                options=quick_methods.player_options(detailed=True),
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
    inputs = ScanInputs() if use_saved_history and sport in {'NBA','NFL'} else None

    def evaluate(task):
        if inputs is not None:
            scope = saved_nba_history if sport=='NBA' else shared_scan_inputs
            with scope(inputs):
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
        available=set(indexed[0][1])
        for _,items in indexed[1:]:
            available.intersection_update(items)
        evaluated+=len(available)
        first=rankings[0][1]
        unavailable+=first['evaluated']+first['unavailable']-len(available)
        # Keep every method in the intersection and materialize display
        # details only for qualifying quotes. The final sort breaks all ties.
        for key in available:
            first_item=indexed[0][1][key]
            # Neither minimum can exceed the first estimate. Keep the exact
            # tolerance check below for any quote that can still qualify.
            if first_item['probability']<=criteria['probability'] or first_item['edge']<=criteria['edge']:
                continue
            probability=min(items[key]['probability'] for _,items in indexed)
            edge=min(items[key]['edge'] for _,items in indexed)
            if not criteria_match(probability, edge, criteria):
                continue
            item = {**first_item, 'probability':probability, 'edge':edge}
            item['method']=', '.join(method for method, _ in indexed)
            item['estimates']=[dict(method=method, probability=items[key]['probability'], edge=items[key]['edge'])
                               for method, items in indexed]
            matches.append(item)
    matches.sort(key=lambda item:(-item['edge'], -item['probability'], selection_key(item)))
    return dict(matches=matches, evaluated=evaluated, unavailable=unavailable, consensus=True)


def prior_band_text(band):
    lower = band['lower']
    games = band['games']
    return (f"{lower}–{lower+5}% estimates · {band['per_game']:.1%} hit rate across "
            f"{games} game{'s' if games != 1 else ''} ({band['lines']} lines, equal weight per game)")


def prioritize_probability(ranked, criteria):
    """Order NBA high-probability scans without changing eligibility or cached fits."""
    if criteria['probability'] < .8 or ranked.get('custom_criteria'):
        return
    # Stable sort keeps the existing edge and selection tie breakers.
    ranked['matches'].sort(key=lambda item: -item['probability'])
    ranked['probability_first'] = True


def method_details(item):
    if 'estimates' not in item:return item['method']
    return [html.Div(f"{value['method']}: {probability_text(value['probability'])} / {100*value['edge']:+.2f} pp")
            for value in item['estimates']]


def filter_probability(item):
    value = probability_text(item['probability'])
    minimum = item.get('raw_probability')
    if minimum is not None and minimum != item['probability']:
        fit = item.get('calibration')
        label = f"Calibrated on {fit['games']} games" if fit else 'Midpoint'
        value = [value, html.Small(f"{label} · lowest forecast {probability_text(minimum)}",
                                   className='filter-midpoint')]
    if item.get('prior_band'):
        return html.Div([html.Span(value), html.Small(prior_band_text(item['prior_band']), className='nba-band-rate')])
    return value


def ranking_table(items, start, selection, *, column, consensus=True, filter_labels=False, summary=False):
    """Use one set of values, labels and units for all Quick Filtering tables."""
    filter_labels = filter_labels or any(item.get('calibration') for item in items)
    headings = ['Rank', 'Selection', column, 'Method (probability / edge)' if consensus else 'Method',
                'Market odds', 'Market implied',
                'Filter probability' if filter_labels else 'Lowest probability' if consensus else 'Calculated probability',
                'Model fair odds', 'Edge (pp)' if filter_labels or not consensus else 'Lowest edge (pp)']

    def table_row(item, rank):
        label, controls, action, source, odds = selection(item)
        fair = fair_american_odds(item['probability'])
        model_odds = f'{fair:+.0f}' if fair is not None else '+∞' if item['probability']==0 else '−∞'
        impact = line_impact(item)
        title = html.Div([label,impact]) if impact is not None else label
        cells = [html.Td(rank), html.Th([title,*controls],scope='row'), html.Td(source),
                 html.Td(method_details(item),className='quick-method-values'), html.Td(odds),
                 html.Td(probability_text(item['implied'])), html.Td(filter_probability(item)),
                 html.Td(model_odds), html.Td(f"{100*item['edge']:+.2f}",className='mispricing-edge',
                                              **{'data-sign':signed_state(item['edge'])})]
        for cell,heading in zip(cells[3:],headings[3:]):
            setattr(cell,'data-label',heading)
        return html.Tr(cells,**action)

    rows = [table_row(item, rank) for rank,item in enumerate(items,start)]
    return html.Div(html.Table([
        html.Thead(html.Tr([html.Th(heading,scope='col') for heading in headings])),
        html.Tbody(rows or [html.Tr(html.Td('No qualifying markets.',colSpan=len(headings)))]),
    ], className='summary-quick-table quick-ranking' if summary else 'mispricing-table quick-ranking'),
        className='summary-table-scroll' if summary else 'mispricing-table-scroll',tabIndex=0,role='region',
        **{'aria-label':f'Filtered selections starting at rank {start}'})


def ranking_sections(ranked, table, *, summary=False, text_more=False):
    """Narrow the completed scan without a new fit, a new quote or a change in ordering."""
    matches=ranked['matches']
    for provider, counts in ranked.get('calibration_counts', {}).items():
        yield html.P(f"{provider} · Earlier results lowered confidence for {counts['checked']} selections. "
                     f"{counts['excluded']} fell below the filter requirements. "
                     "Method values and historical bands use the original forecasts.",
                     className='ppp-comparison-note')
    impacted=[m for m in matches if m.get('injury_impact')]
    view=lazy_markets.view()
    if impacted and len(impacted)==len(matches):
        yield html.P('All qualifying lines have injury context.',className='ppp-comparison-note')
    elif impacted:
        yield html.Details([
            html.Summary([
                html.Span(f'Show only injury-related lines ({len(impacted)} of {len(matches)})',className='injury-filter-on'),
                html.Span(f'Show all {len(matches)} qualifying lines',className='injury-filter-off'),
            ]),
            html.P('Listed players, teammate workload comparisons and recorded projection changes. '
                   'Ranks within this view follow the original order.',className='ppp-comparison-note'),
            lazy_markets.panel(view,1,lambda count:table(impacted[:count],1),
                               len(impacted),size=10,text_more=text_more)
        ],className='injury-filter')
    yield html.Section([html.H3('Top 3 by probability' if ranked.get('probability_first') else 'Top 3 by edge'),
                        table(matches[:3],1)],className='mispricing-top')
    yield html.Section([html.H3('Remaining qualifying quotes' if summary else 'Remaining qualifying markets'),
        lazy_markets.panel(view,0,lambda count:table(matches[3:3+count],4),
                           max(0,len(matches)-3),size=50,text_more=text_more)],className='mispricing-remaining')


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
    context = dict(location=location_hash, snapshot=selection, game_method=method or 'PPP',
                   player_method=player_method or 'WHP', criteria=criteria,weighting_policy=POLICY_VERSION)
    if (location_hash or '').startswith('#nba-'):
        context['probability_policy'] = nba_quick_probability.FORECAST_POLICY
    return context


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


def method_review(history):
    if not history.get('scores'):
        return None
    observed = history['per_game']
    return html.Details([
        html.Summary('Compare forecast accuracy'),
        html.Table([
            html.Thead(html.Tr([html.Th(name, scope='col') for name in ('Method', 'Mean', 'Gap', 'Brier')])),
            html.Tbody([html.Tr([
                html.Th(row['method'], scope='row'),
                html.Td(f"{row['probability']:.1%}"),
                html.Td(f"{100*(row['probability']-observed):+.1f}"),
                html.Td(f"{row['brier']:.3f}"),
            ]) for row in history['scores']]),
        ]),
        html.Small(f"Each game counts equally. Gap shows how many percentage points the mean forecast "
                   f"was above (+) or below (−) the {observed:.1%} hit rate. Lower Brier scores mean smaller "
                   "probability errors. Results cover only earlier saved selections."),
        *[html.Div([html.Strong(side['side']),
                    f" · {side['probability']:.1%} estimated · {side['hit']:.1%} hit "
                    f"({side['games']} game{'s' if side['games'] != 1 else ''})"])
          for side in history.get('sides', ())],
        html.Small('Calibration uses both sides together.') if history.get('sides') and history.get('calibration') else None,
    ], className='nba-method-review')


def nba_context(ranked):
    """Show dependence and observed outcomes without changing the ranked quotes."""
    groups = Counter()
    for item in ranked['matches']:
        row = item.get('target') or item.get('row') or {}
        market = row.get('market_key','')
        if market.startswith('player_'):
            groups['Player props', row['subject']] += 1
        elif market == 'team_totals':
            groups['Team totals',row['subject']] += 1
        elif market in ('alternate_totals', 'alternate_spreads'):
            groups['Totals' if market == 'alternate_totals' else 'Spreads', ''] += 1
    if not groups:
        return None
    messages = []
    for (group, player), count in groups.most_common():
        if count < 2:
            continue
        if group=='Team totals':
            messages.append(f'{count} lines depend on the {player} score.')
        elif player:
            messages.append(f'{count} props depend on {player}’s performance.')
        elif group == 'Totals':
            messages.append(f'{count} totals share one final score.')
        else:
            messages.append(f'{count} spreads share one final margin.')
    present = {group for group, _ in groups}
    prior = [item for item in ranked.get('prior_results', []) if item['group'] in present]
    return html.Section([
        html.P([html.Strong('Related lines. '), ' '.join(messages[:3])],
               className='nba-related-lines') if messages else None,
        html.Div([
            html.Div([
                html.Strong(' · '.join(filter(None,[item.get('provider'),item['group']]))),
                html.Small(item['methods']) if item.get('methods') else None,
                html.Span(f"{item['hits']}/{item['lines']} hit ({item['hits']/item['lines']:.1%})"),
                html.Small(f"{item['estimate']:.1%} average estimate · {item['games']} "
                           f"game{'s' if item['games'] != 1 else ''}"),
                html.Small(f"{item['per_game']:.1%} hit rate when each game counts equally"),
                method_review(item),
            ]) for item in prior
        ], className='nba-prior-rates') if prior else None,
        html.P('Earlier saved lines this season from the same source and methods, rescored at these thresholds. '
               'Earlier lines use their original forecasts. '
               'Each line counts once per method set. Below each estimate, the hit rate for its '
               '5-point probability range weights games equally. Small samples can swing sharply. '
               'Model inputs may have changed.' if prior else
               'No comparable record shown for these settings. '
               'Model estimates can differ from observed hit rates.', className='ppp-comparison-note'),
    ], className='nba-quick-history', **{'aria-label':'NBA forecast context'})


def results(snapshot, ranked, criteria, errors=(), *, player_forecasts=None):
    provider = SPORTSBOOK_NAMES.get(snapshot.get('bookmaker'), 'FanDuel')
    consensus=ranked.get('consensus',False)
    filter_labels = ranked.get('probability_policy') == nba_quick_probability.FORECAST_POLICY
    matches=ranked['matches']
    blocked=ranked['evaluated']==0 and ranked['unavailable']>0
    view = panel = None
    if player_forecasts and any(prop_probability.sportsbook_line(item['row']) for item in matches):
        view, panel = prop_probability.mount(lambda key, selection: player_probability_chart(
            snapshot, key, {method: player_forecasts[method] for method in selection['methods'] if method in player_forecasts}))

    def selection(item):
        methods = [estimate['method'] for estimate in item['estimates']] if 'estimates' in item else [item['method']]
        row = item['row']
        label, action = prop_probability.row_action(selection_text(row), prop_probability.sportsbook_line(row), view, methods=methods)
        controls = line_actions(snapshot,row,provider,surface='quick-filter',grouped=True)
        market = row['market'] if provider=='DraftKings' else MARKET_NAMES.get(row['market_key'],(row['market'],))[0]
        return label,controls,action,market,f"{row['odds']:+g}"

    def table(items,start):
        return ranking_table(items,start,selection,column='Market',consensus=consensus,filter_labels=filter_labels)

    return html.Div([
        html.Div([
            html.Strong('No quotes could be evaluated.' if blocked else
                        f"Filtering complete. {len(matches)} qualifying selections across this game's saved markets."),
            html.Span(f" {quick_threshold_text(criteria,ranked)} "
                      f"{ranked['evaluated']} quotes evaluated; {ranked['unavailable']} unavailable quotes excluded."
                      +(f" {ranked['excluded']} quotes skipped by prompt selection." if ranked.get('excluded') else '')),
        ],className='criteria-evaluation'+(' criteria-evaluation-no-match' if not matches else ''),role='status'),
        html.P(nba_quick_probability.EXPLANATION, className='ppp-comparison-note') if filter_labels else None,
        nba_context(ranked) if snapshot.get('sport') == 'NBA' and matches else None,
        html.P('Quick Filtering uses saved NBA history. Source refreshes run in the background.',
               className='ppp-comparison-note') if snapshot.get('sport')=='NBA' else None,
        *[html.P(error,className='ppp-comparison-note' if error.startswith('Game injuries:') else 'mispricing-error',role='status') for error in errors if error],
        injury_cards(ranked.get('injury_report'),matches=matches,sport=snapshot.get('sport')),
        *(ranking_sections(ranked,table) if not blocked else ()),
        panel,
    ],className='mispricing-results')

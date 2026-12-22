"""Button-triggered method consensus using each provider's settlement rules."""
import math
from threading import Lock

from models.Game_Outcome.PPP.PPP import fair_american_odds
from .filter_jobs import forecast_progress
from .kalshi_labels import selection as kalshi_selection
from .polymarket_labels import selection as polymarket_selection
from .history_freshness import current_analysis_snapshot
from .market_summary import calculate,prepare_forecast
from . import nba_quick_probability
from .injury_report import annotate, latest
from app.sections.markets import quick_methods
from app.sections.markets.market_view import criteria_match
from app.sections.markets.mispricing import prioritize_probability, run_forecasts
from app.sections.markets.prop_probability import stored_fit


def selection_key(row):return row['provider'],row['index'],row['side'] or ''


def calculate_filter(bundle,methods,player_methods,criteria,game_forecast,player_forecast,report=None,*,evaluate_method=None,
                     prompt_methods=None,prompt_criteria=None,use_current_history=True):
    values={};errors=[]
    rows,source=prepare_forecast(bundle)
    if use_current_history:source=current_analysis_snapshot(source)
    assignments=quick_methods.plan((row['target'] for row in rows if row['target']),methods,player_methods,prompt_methods)
    thresholds={prompt:quick_methods.criteria_for(prompt,criteria,prompt_criteria or {}) for prompt in assignments}
    needed={method for selected in assignments.values() for method in selected}
    games=[method for method in dict.fromkeys((*methods,*quick_methods.game_methods(bundle['sport']))) if method in needed]
    players=[method for method in dict.fromkeys((*player_methods,*quick_methods.player_methods(bundle['sport']))) if method in needed]
    # The joint forecasts still receive the full source. Only row pricing and
    # copying are restricted to the market family each method evaluates.
    by_kind={'game':[],'player':[]}
    for row in rows:
        target=row['target']
        if target:
            kind='player' if target['market_key'].startswith('player_') else 'game'
            by_kind[kind].append(row)
    total=len(games)+len(players)
    forecast_progress(report,0,total)
    progress_lock=Lock()
    completed=0

    def evaluate(kind,selected):
        nonlocal completed
        results=[]
        for method in selected:
            def price():
                return calculate(bundle,method if kind=='game' else methods[0],
                    method if kind=='player' else player_methods[0],game_forecast,player_forecast,
                    kinds=(kind,),prepared=(by_kind[kind],source),inline=True,include_distributions=kind=='player')
            result=price() if evaluate_method is None else evaluate_method(method,price,lambda record:
                all(error.startswith('Game injuries:') for error in record['errors'])
                and (not record.get('player_fit') or stored_fit(record['player_fit']) is not None))
            results.append((method,result))
            with progress_lock:
                completed+=1
                forecast_progress(report,completed,total)
        return results

    # One pool level. Within each family, preserve the selected method order.
    results=run_forecasts({'game':lambda:evaluate('game',games),'player':lambda:evaluate('player',players)},
                          bundle['sport'],use_saved_history=True)
    player_fits={};reports=[]
    for kind,ranked in results.items():
        for method,result in ranked:
            errors.extend(result['errors'])
            reports.append(result.get('injury_report'))
            values[kind,method]={selection_key(row):row for row in result['rows']}
            if result.get('player_fit'):player_fits[method]=result['player_fit']
    if report:report(85,'Applying thresholds and ranking selections')
    matches=[];evaluated=unavailable=excluded=0
    custom_criteria=False
    for row in rows:
        target=row['target']
        if target is None:
            unavailable+=1;continue
        if not row.get('tradable',True):
            unavailable+=1;continue
        prompt=quick_methods.prompt_key(target)
        selected=assignments[prompt]
        if not selected:
            excluded+=1;continue
        kind='player' if target['market_key'].startswith('player_') else 'game'
        applied=thresholds[prompt]
        custom_criteria=custom_criteria or applied!=criteria
        estimates=[values[kind,method].get(selection_key(row)) for method in selected]
        if any(not value or any(not isinstance(value.get(key),(int,float)) or
                not math.isfinite(value[key]) for key in ('probability','implied','edge')) for value in estimates):
            unavailable+=1;continue
        evaluated+=1
        if not all(criteria_match(value['probability'],value['edge'],applied) for value in estimates):continue
        probability=min(value['probability'] for value in estimates)
        item = {**row, 'probability':probability, 'edge':min(value['edge'] for value in estimates)}
        if row.get('side'):
            source_record=bundle['providers'][row['provider']]
            snapshot=source_record['snapshot']
            original=snapshot['rows'][row['index']]
            label=kalshi_selection if row['provider']=='Kalshi' else polymarket_selection
            item['selection']=label(original,row['side'],{**snapshot,'game':source_record.get('game')})[0]
        item['model_odds'] = fair_american_odds(item['probability'])
        item['method'] = ' / '.join(selected)
        item['estimates'] = [dict(method=method,probability=value['probability'],model_odds=value['model_odds'],edge=value['edge'])
                             for method,value in zip(selected,estimates)]
        matches.append(item)
    matches.sort(key=lambda row:(-row['edge'],-row['probability'],selection_key(row)))
    player_lines=[row for (kind,_),indexed in values.items() if kind=='player' for row in indexed.values()
                  if row['category']=='Player Props' and row.get('comparison')]
    ranked = dict(matches=matches,evaluated=evaluated,unavailable=unavailable,excluded=excluded,custom_criteria=custom_criteria,
                errors=list(dict.fromkeys(errors)),injury_report=latest(*reports),
                player_lines=player_lines,player_fits=player_fits)
    if bundle['sport']=='NBA':
        if any(row['provider']=='FanDuel' for row in rows):
            ranked['probability_policy'] = nba_quick_probability.FORECAST_POLICY
        prioritize_probability(ranked, criteria)
    annotate(ranked)
    return ranked

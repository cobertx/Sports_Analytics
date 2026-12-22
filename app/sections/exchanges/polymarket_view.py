"""Polymarket navigation using the shared exchange presentation."""
import re
from dash import Input, Output, State, html
from dash.exceptions import PreventUpdate

from app.sections.exchanges import kalshi_view as exchange
from app.sections.market_summary import summary_probability
from app.sections.markets import prop_probability
from sports_analytics import market_summary as analysis
from sports_analytics.filter_jobs import request_key
from sports_analytics.kalshi_analysis import implied, tradable
from app.sections.markets.market_view import criteria_match
from sports_analytics.polymarket import PolymarketService


def route(value):
    match=re.fullmatch(r'#(nba|nfl|ncaaf)-polymarket-(market|game-(\d+))',value or '')
    return (match[1].upper(),match[3]) if match else None


def href(sport, game_id=None):
    return f'#{sport.lower()}-polymarket-'+('game-'+game_id if game_id else 'market')


def layout():
    return exchange.layout('Polymarket')


def cards(catalog):
    return exchange.cards(catalog,'Polymarket',href)


def game_header(game):
    return exchange.game_header(game,'Polymarket',PolymarketService.url(game['slug']) if game else None)


def categories(game):
    return game.get('categories',[]) if game else []


def market_sections(snapshot):
    return exchange.market_sections(snapshot,'Polymarket')


def table(snapshot, include_rules=True):
    return exchange.table(snapshot,include_rules,'Polymarket')


def view_context(game, category, selected, method, player_method):
    return [game['sport'],game['id'],category,selected,method,player_method]


def matches_snapshot(snapshot, game, category, selected):
    return bool(snapshot and game and [snapshot.get('sport'),snapshot.get('game_id'),snapshot.get('category'),
        snapshot.get('selection',selected)]==[game['sport'],game['id'],category,selected])


def contract_signature(row):
    return request_key([row.get(key) for key in ('ticker','title','event_title','category','sports_market_type',
        'line','section','yes_label','no_label','rules_primary','rules_secondary','market_type','notional')])


def applied_criteria(game,applied):
    if applied and (applied.get('sport'),applied.get('game_id'))==(game['sport'],game['id']):
        return applied['criteria']


def decorate(snapshot,game,selected,method,player_method,models,applied=None):
    criteria=applied_criteria(game,applied)
    models=models or {}
    predictions=(models.get('predictions',{}) if models.get('context')==
        view_context(game,snapshot['category'],selected,method,player_method) else {})
    rows=[]
    for original in snapshot['rows']:
        estimate=predictions.get(original['ticker'],{})
        if estimate and estimate['signature']!=contract_signature(original):estimate={}
        row={**original,'model_method':estimate.get('method') or '',
             'model_detail':estimate.get('detail','Estimate unavailable for the current view.')}
        for side in ('yes','no'):
            price=implied(original,side)
            probability=estimate.get(side)
            edge=probability-price if probability is not None and price is not None else None
            row.update({side+'_implied':price,side+'_probability':probability,side+'_edge':edge,
                        side+'_match':tradable(original) and criteria_match(probability,edge,criteria)})
        rows.append(row)
    return {**snapshot,'rows':rows}


def register_distributions(app, tasks):
    app.clientside_callback("function(state,page,models){return page!=='polymarket'||!(state?.pending||models?.pending);}",
        Output('polymarket-model-poll','disabled'),Input('polymarket-distribution-state','data'),
        Input('workspace-page','value'),Input('polymarket-models','data'))
    @app.callback(Output('polymarket-game-distributions','children'),
        Output('polymarket-prop-result','children'),Output('polymarket-distribution-state','data'),
        Input('polymarket-quotes','data'),Input('polymarket-context','data'),Input('polymarket-category','value'),
        Input('polymarket-snapshot','value'),Input('polymarket-prop-request','data-selection'),
        State('workspace-page','value'),State('market-url','hash'),Input('polymarket-models','data'),
        State('polymarket-distribution-state','data'),Input('polymarket-game-method','value'),
        Input('polymarket-player-method','value'),Input('polymarket-chart-criteria','data'),prevent_initial_call=True)
    def polymarket_distributions(snapshot,game,category,selected,selection,page,location,models,previous,
                                 method='PPP',player_method='WHP',applied=None):
        if page!='polymarket':raise PreventUpdate
        if not game or route(location)!=(game['sport'],game['id']):
            return [],None,None
        context=[game['sport'],game['id'],category]
        if not snapshot or [snapshot.get('sport'),snapshot.get('game_id'),snapshot.get('category')]!=context or (
                snapshot.get('selection',selected)!=selected):
            return [],None,None
        game_lines=category=='Game Lines'
        if not game_lines and (not selection or selection.get('context')!=context or selection.get('snapshot')!=selected):
            return [],None,None
        bundle=analysis.exchange_bundle('Polymarket',game,snapshot)
        if bundle is None:
            return ([html.P('Team identities are needed to compare spreads and totals.',className='chart-note')]
                    if game_lines else []),None,None

        # The chart must use the same fit, cutoff and contract definitions as the quote table.
        models=models or {}
        current=models.get('context')==view_context(game,category,selected,method,player_method)
        key=None if game_lines else selection['key']
        predictions=models.get('predictions',{}) if current else {}
        rows=analysis.entries(bundle)
        if key:
            rows=[row for row in rows if prop_probability.matching_side(key,prop_probability.player_line(row['comparison']))]
        complete=current and bool(predictions)
        for row in rows:
            quote=snapshot['rows'][row['index']]
            prediction=predictions.get(quote['ticker'])
            if not prediction or prediction['signature']!=contract_signature(quote):
                complete=False
                continue
            probability=prediction[row['side']]
            row.update(method=prediction['method'],probability=probability)
            if probability is not None and row['implied'] is not None:
                row['edge']=probability-row['implied']
        pending=bool(current and models.get('pending'))
        cached=tasks.peek(models['job']) if complete and models.get('job') else None
        payloads=cached.get('game_distributions') if cached else None
        fitted=models.get('player_fit') if complete else None
        criteria=applied_criteria(game,applied)
        fingerprint=request_key([criteria,[(row['comparison'],row['implied'],row['probability'],row['tradable']) for row in rows],
                                 selection.get('click') if key else None, bool(payloads),fitted])
        state=dict(identity=context+[selected,method,player_method,key],job=models.get('job') if current else None,
                   fingerprint=fingerprint,pending=pending)
        if state==previous:raise PreventUpdate
        if game_lines:
            return html.Section([html.H2('Game outcome distributions'),
                *summary_probability.panel(bundle,rows,method,pending,distributions=payloads,criteria=criteria)],
                className='game-distribution-market'),None,state
        content=prop_probability.chart(key,rows,waiting=pending,fits={player_method:fitted})
        return [],prop_probability.clicked(content,selection),state

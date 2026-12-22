"""Session-local comparison of individual Kalshi asks. No order or parlay pricing."""
import json
import math
from dash import Input, Output, State, dcc, html

from app.sections.parlay.parlay_view import metric, probability
from sports_analytics.display_time import format_eastern
from sports_analytics.kalshi import parse_time, ticker
from sports_analytics.kalshi_analysis import tradable


def layout():
    return html.Div([
        dcc.Store(id='kalshi-slip-event'),
        dcc.Store(id='kalshi-slip-quotes',storage_type='session'),
        html.Details([
            html.Summary(id='kalshi-slip-heading',className='parlay-topbar'),
            html.Div([
                html.Div(id='kalshi-slip-lines',className='parlay-leg-list'),
                html.Div([
                    html.Button('Clear all',className='export-button',**{'data-remove-kalshi':'all'}),
                    html.P('One contract per selection at the saved ask, before fees. Prices and estimates stay fixed. '
                           'Each contract settles separately. No orders are placed.',className='parlay-assumption'),
                ],className='parlay-footer'),
            ],className='parlay-body')
        ],id='kalshi-slip',className='parlay-drawer',hidden=True)
    ])


def price(snapshot,row,side,label,text):
    """Capture exactly the side and price shown, even if the next poll races a click."""
    game=snapshot.get('game') or {}
    pick=dict(ticker=row['ticker'],side=side,ask=row[side+'_ask'],payout=row['notional'],
              label=label,game=game.get('matchup_title') or game.get('title') or snapshot['game_id'],
              model=row.get(side+'_probability'),method=row.get('model_method'))
    return html.Button(text,className='market-price kalshi-price market-price-button',
        title=f"{side.title()} · ${pick['ask']:.4f} per contract before fees · Add to or remove from selection slip",
        **{'aria-label':f"Compare {side.title()} on {label} at {text}",
           'data-kalshi-pick':json.dumps(pick,allow_nan=False,separators=(',',':'))})


def available(snapshot,row,market):
    return (snapshot and (row.get('quote_fetched_at') or snapshot.get('fetched_at'))
            and market is not None and tradable(row))


def clean(quotes):
    items={}
    for pick in quotes if isinstance(quotes,list) else []:
        if not isinstance(pick,dict) or not ticker(pick.get('ticker')) or pick.get('side') not in ('yes','no'):
            continue
        if not all(isinstance(pick.get(key),str) for key in ('game','label','stamp')) or not parse_time(pick['stamp']):
            continue
        ask,payout,model=pick.get('ask'),pick.get('payout'),pick.get('model')
        if not all(type(v) in (float,int) and math.isfinite(v) for v in (ask,payout)) or not 0<=ask<=payout or payout<=0:
            continue
        if model is not None and (type(model) not in (float,int) or not 0<=model<=1):
            continue
        items[pick['ticker']]=pick
    return list(items.values())


def render(quotes):
    items=clean(quotes)
    if not items:return True,[],[]
    total=sum(p['ask'] for p in items)
    title=[html.Strong('Kalshi selections'),html.Span(str(len(items)),className='parlay-count'),
           html.Span(f'Ask total ${total:.4f}',className='parlay-mini'),html.Span('⌃',className='parlay-chevron')]
    lines=[]
    for p in items:
        implied=p['ask']/p['payout']
        model=p['model']
        edge=f'{100*(model-implied):+.2f} pp' if model is not None else '—'
        lines.append(html.Div([
            html.Button('×',className='parlay-remove',**{'data-remove-kalshi':p['ticker'],'aria-label':'Remove '+p['label']}),
            html.Div([html.Strong(p['side'].title()+' · '+p['label']),
                      html.Span(p['game'],className='parlay-market-name'),
                      html.Small(format_eastern(p['stamp'])+' · '+p['ticker'],className='parlay-leg-source')],
                     className='parlay-selection-info'),
            metric('Ask',f"{100*p['ask']:.2f}¢",'parlay-market-odds'),
            metric('Implied',probability(implied)),
            metric(str(p.get('method') or 'Model'),probability(model),'parlay-model-value'),
            metric('Edge',edge),
        ],className='parlay-leg'))
    return False,title,lines


def register(app):
    app.clientside_callback("""function(action,quotes,board){
        if(!action)return window.dash_clientside.no_update;
        if(action.remove==='all')return [];
        const key=action.remove||action.pick.ticker;
        const next=(Array.isArray(quotes)?quotes:[]).filter(q=>q && q.ticker!==key);
        const old=Array.isArray(quotes)&&quotes.find(q=>q?.ticker===key);
        if(action.pick){
            // Price-only patches leave unchanged buttons mounted. Read the
            // timestamp of the matching quote at click time.
            const row=board?.rows?.find(r=>r.ticker===key);
            if(!row || row.quote_stale || row[action.pick.side+'_ask']!==action.pick.ask)
                return window.dash_clientside.no_update;
            const stamp=row.quote_fetched_at || board.fetched_at;
            if(!(old && old.side===action.pick.side && old.ask===action.pick.ask &&
                old.stamp===stamp && old.method===action.pick.method && old.model===action.pick.model))
                next.push({...action.pick,stamp});
        }
        return next;
    }""",Output('kalshi-slip-quotes','data'),Input('kalshi-slip-event','data'),
        State('kalshi-slip-quotes','data'),State('kalshi-quotes','data'),prevent_initial_call=True)
    app.callback(Output('kalshi-slip','hidden'),Output('kalshi-slip-heading','children'),
                 Output('kalshi-slip-lines','children'),Input('kalshi-slip-quotes','data'))(render)

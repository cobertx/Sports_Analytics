"""Shared market activity dialog; opening it never changes the current game."""
import json
from decimal import Decimal
from dash import ALL, Input, Output, State, ctx, dcc, html
from dash.exceptions import PreventUpdate

from sports_analytics.display_time import format_eastern
from app.sections.exchanges.kalshi_view import odds_text
from sports_analytics.market_structure import BOOK_DEPTH, validate, flow_summary
from sports_analytics.nfl_markets import SPORTSBOOKS
from app.components.presentation import PALETTE, chart_style


def layout():
    return html.Div([
        dcc.Store(id='structure-request'), dcc.Store(id='structure-data'),dcc.Store(id='structure-click'),
        dcc.Interval(id='structure-poll', interval=1500, disabled=True),
        html.Div([
            html.Button(id='structure-backdrop', className='structure-backdrop', n_clicks=0,
                        **{'aria-label':'Close Market Structure'}),
            html.Section([
                html.Div([html.Div([html.Small('ALL MARKET SOURCES'), html.H2('Market Structure', id='structure-title')]),
                    html.Button('Close ×', id='structure-close', n_clicks=0)], className='structure-heading'),
                html.P(id='structure-prompt'),
                html.Div([html.Button('Refresh activity', id='structure-refresh', n_clicks=0),
                    dcc.Dropdown(id='structure-window', options=[
                        dict(label='All available API history', value='all'),
                        dict(label='Last 7 days', value='7d'),
                        dict(label='Last 24 hours', value='24h')], value='all', clearable=False,
                        className='structure-window', searchable=False),
                    dcc.Checklist(id='structure-live', options=[dict(label='Auto-refresh', value='live')], value=['live'])],
                    className='structure-controls'),
                html.P('Read executed flow, traded prices and resting liquidity separately. '
                       'Exchange executions count fills, not unique bettors or sportsbook tickets. '
                       'Nearby lines and related contracts are shown separately.', className='structure-note'),
                html.Div(id='structure-content'),
            ], className='structure-dialog', role='dialog', tabIndex=-1,
               **{'aria-modal':'true', 'aria-labelledby':'structure-title'}),
        ], id='structure-modal', className='structure-modal', style={'display':'none'}),
    ])


def amount(value, money=False):
    if value is None:
        return 'Unavailable'
    if money and 0<value<.01:return '<$0.01'
    return f'${value:,.2f}' if money else f'{value:,.2f}'.rstrip('0').rstrip('.')


def stamp(value):
    return format_eastern(value) if value else 'Time unavailable'


def table(labels, metrics):
    return html.Div(html.Table([
        html.Thead(html.Tr([html.Th('Measure', scope='col'), *[html.Th(labels[side], scope='col') for side in ('yes','no')]])),
        html.Tbody([html.Tr([html.Th(label, scope='row'), *[html.Td(amount(values.get(side), money)) for side in ('yes','no')]])
                    for label, values, money in metrics]),
    ]), className='structure-table-scroll', tabIndex=0, role='region',
        **{'aria-label':'Market activity measures by outcome'})


def price(value):
    return 'Unavailable' if value is None else f'{value*100:,.2f}'.rstrip('0').rstrip('.')+'¢'


def best_quotes(bids, asks):
    return (max((row['price'] for row in bids), default=None),
            min((row['price'] for row in asks), default=None))


def quotes(book, provider):
    sides = {side:best_quotes(*order_levels(book, provider, side)) for side in ('yes','no')}
    return ({side:pair[0] for side,pair in sides.items()}, {side:pair[1] for side,pair in sides.items()})


def order_levels(book, provider, side):
    sides = (book or {}).get('sides', {})
    outcome = sides.get(side, {})
    bids = outcome.get('depth', outcome.get('levels', []))
    if provider == 'Kalshi':
        other = sides.get('no' if side == 'yes' else 'yes', {})
        asks = [dict(price=round(1-row['price'], 10), size=row.get('size'))
                for row in other.get('depth', other.get('levels', []))]
    else:
        asks = outcome.get('ask_depth', outcome.get('asks', []))
    return bids, asks


def depth_chart(book, provider, side, label):
    bids, asks = order_levels(book, provider, side)
    heading = html.H6(side.upper()+' · '+label)
    if not bids and not asks:
        return html.Section([heading,html.P('No resting orders were returned.',className='structure-note')])

    # A ladder gives each quoted price a row, including fractional-cent levels.
    prices = sorted({row['price'] for row in bids+asks})
    price_rows = {value:index for index,value in enumerate(prices)}
    best_bid, best_ask = best_quotes(bids, asks)
    current = None
    if best_bid is None:
        current = ('Best ask', best_ask, price_rows[best_ask])
    elif best_ask is None:
        current = ('Best bid', best_bid, price_rows[best_bid])
    elif best_bid <= best_ask:
        # The best bid and ask occupy adjacent rows when the book is uncrossed.
        current = ('Midpoint', (best_bid+best_ask)/2, (price_rows[best_bid]+price_rows[best_ask])/2)

    unit = 'contracts' if provider == 'Kalshi' else 'shares'
    books = []
    for name, levels, color, direction in (
        ('Bids', bids, PALETTE['positive'], -1),
        ('Asks', asks, PALETTE['negative'], 1),
    ):
        sizes = {}
        for level in levels:
            value = level['price']
            sizes[value] = sizes.get(value, Decimal(0)) + Decimal(str(level['size']))
        if sizes:
            books.append((name, sizes, color, direction))

    maximum = float(max(size for _,sizes,_,_ in books for size in sizes.values()))
    gutter = maximum*.26
    longest_bar_end = maximum+gutter
    extent = longest_bar_end+maximum*.06
    traces = []
    for name, sizes, color, direction in books:
        points = sorted(sizes.items())
        traces.append(dict(type='bar',orientation='h',name=name,base=direction*gutter,width=.72,
            x=[direction*float(size) for _,size in points],y=[price_rows[value] for value,_ in points],
            marker=dict(color=color),customdata=[[odds_text(value),price(value),amount(size)] for value,size in points],
            hovertemplate='%{customdata[0]} odds · %{customdata[1]}<br>%{customdata[2]} '+unit+'<extra>'+name+'</extra>'))

    # Keep the price labels centered in the gutter and legible in dense books.
    last_row = len(prices)-1
    intervals = min(last_row, 5)
    ticks = [round(last_row*i/intervals) for i in range(intervals+1)] if intervals else [0]
    if current:
        ticks = [index for index in ticks if abs(index-current[2]) >= len(prices)*.075]
    price_labels = [dict(xref='x',yref='y',x=0,y=index,text=odds_text(prices[index]),showarrow=False,
                         bgcolor=PALETTE['panel'],borderpad=2,font=dict(size=10)) for index in ticks]
    shapes = [dict(type='line',xref='x',yref='paper',x0=0,x1=0,y0=0,y1=1,
                   line=dict(color=PALETTE['line'],width=1),layer='below')]
    if current:
        kind, value, row = current
        odds = odds_text(value)
        highlight = PALETTE['warning']
        shapes.append(dict(type='line',xref='paper',yref='y',x0=0,x1=1,y0=row,y1=row,
                           line=dict(color=highlight,width=1.5,dash='dash')))
        price_labels.append(dict(xref='x',yref='y',x=0,y=row,text=odds,showarrow=False,bgcolor=PALETTE['panel'],
                                 bordercolor=highlight,borderwidth=1,borderpad=2,font=dict(size=11,color=highlight)))
        heading = html.Div([heading,html.Span(f'{kind} {odds}',title=price(value),className='structure-depth-current')],
                           className='structure-depth-heading')
    headings = [dict(xref='paper',yref='paper',x=x,y=1,yshift=8,text=name,showarrow=False,
                     xanchor='center',yanchor='bottom',font=dict(size=11,color=color))
                for x,name,color in ((.22,'Bids',PALETTE['positive']),(.5,'Odds',PALETTE['text']),
                                     (.78,'Asks',PALETTE['negative']))]
    figure = dict(data=traces,layout=chart_style(margin=dict(l=36,r=36,t=28,b=50),barmode='overlay',
        showlegend=False,hovermode='closest',annotations=headings+price_labels,shapes=shapes,
        xaxis=dict(title=dict(text='Resting size ('+unit+')'),range=[-extent,extent],fixedrange=True,
                   showgrid=False,zeroline=False,tickfont=dict(size=10),
                   tickmode='array',tickvals=[-longest_bar_end,-gutter,gutter,longest_bar_end],
                   ticktext=[amount(maximum),'0','0',amount(maximum)]),
        yaxis=dict(anchor='free',position=.5,range=[-.6,last_row+.6],fixedrange=True,
                   showticklabels=False,showgrid=False,zeroline=False)))
    return html.Section([heading,dcc.Graph(figure=figure,responsive=True,style={'height':'310px'},
        config=dict(displayModeBar=False,scrollZoom=False),className='structure-depth-chart'),
        html.P('Bid depth unavailable.' if not bids else 'Ask depth unavailable.',className='structure-note')
        if not bids or not asks else None],className='structure-depth-panel',role='group',
        **{'aria-label':'Bid and ask depth for '+label})


def price_history(trades, labels):
    rows = trades.get('price_history') or []
    if not rows:
        return html.P('Trade-price history unavailable for this snapshot.', className='structure-note')
    figure = dict(data=[dict(type='scatter',mode='markers',x=[r['time'] for r in rows],
        y=[r['yes_price']*100 for r in rows],marker=dict(color=PALETTE['probability'],size=5),
        customdata=[[stamp(r['time']),amount(r['contracts'])] for r in rows],
        hovertemplate='%{customdata[0]}<br>YES price: %{y:.2f}¢<br>%{customdata[1]} contracts<extra></extra>')],
        layout=chart_style(height=230,margin=dict(l=52,r=20,t=15,b=45),showlegend=False,
            xaxis=dict(title=dict(text='Trade time (UTC)'),type='date',gridcolor=PALETTE['line']),
            yaxis=dict(title=dict(text='YES price (¢)'),range=[0,100],gridcolor=PALETTE['line']),
            uirevision='structure-trade-prices'))
    total = trades.get('chart_executions', len(rows))
    sample = f'Chart shows {len(rows):,} of {total:,} executions. ' if len(rows) < total else ''
    return html.Div([
        html.H5('Executed YES prices · '+labels['yes']),
        html.P(sample+'First '+price(rows[0]['yes_price'])+' → latest '+price(rows[-1]['yes_price'])+
               '. Each dot is an execution.',className='structure-note'),
        dcc.Graph(figure=figure,responsive=True,style={'height':'260px'},
            config=dict(displayModeBar=False,scrollZoom=False),className='structure-price-chart'),
        html.Details([html.Summary('Trade-price table · latest 20 returned executions'),
            html.Div(html.Table([html.Thead(html.Tr([html.Th(x,scope='col') for x in ('Time','YES price','Contracts','Taker direction')])),
                html.Tbody([html.Tr([html.Td(stamp(r['time'])),html.Td(price(r['yes_price'])),
                    html.Td(amount(r['contracts'])),html.Td(r['side'].upper())]) for r in rows[-20:][::-1]])]),
                className='structure-table-scroll',tabIndex=0,role='region',**{'aria-label':'Returned trade prices'})])],className='structure-history')


def flow_pies(labels, sides, *, kalshi, complete):
    outcomes = ('yes','no')
    colors = [PALETTE['accent'],PALETTE['probability']]
    panels = []
    for field,title,money in [('buys','Trade count' if kalshi else 'Purchase count',False),
                             ('buy_dollars','Traded value (USD)' if kalshi else 'Purchase value (USD)',True)]:
        values = [sides[side][field] for side in outcomes]
        amounts = [amount(value,money) for value in values]
        rows = [html.Div([html.Span(className='structure-pie-swatch',style={'backgroundColor':color},
                                  **{'aria-hidden':'true'}),html.Span(labels[side]),html.Strong(formatted)],
                         className='structure-pie-legend-row')
                for side,color,formatted in zip(outcomes,colors,amounts)]
        if None in values:
            chart = html.P('No usable trade data',className='structure-note')
        elif not any(values):
            chart = html.P('Zero recorded in this window',className='structure-note')
        else:
            figure = dict(data=[dict(type='pie',labels=[labels[side] for side in outcomes],values=values,
                customdata=amounts,sort=False,marker=dict(colors=colors,line=dict(color=PALETTE['raised'],width=2)),
                textinfo='percent' if complete else 'none',textposition='inside',
                insidetextfont=dict(color=PALETTE['bg'],size=13),
                hovertemplate='%{label}<br>%{customdata}<extra></extra>')],
                layout=chart_style(paper_bgcolor=PALETTE['raised'],margin=dict(l=6,r=6,t=4,b=4),
                                   showlegend=False,uniformtext=dict(minsize=11,mode='hide')))
            chart = dcc.Graph(figure=figure,responsive=True,style={'height':'156px'},
                              config=dict(displayModeBar=False),className='structure-flow-pie')
        panels.append(html.Figure([
            html.Figcaption(title),html.Small('Complete API window' if complete else 'Returned sample only'),
            chart,html.Div(rows,className='structure-pie-legend'),
        ],className='structure-flow-chart',role='group',**{'aria-label':title+' by outcome','data-metric':field}))
    return html.Div(panels,className='structure-flow-charts')


def activity(market, provider):
    labels = market['labels'];trades = flow_summary(market.get('trades'),provider);book = market.get('book');holders = market.get('holders')
    match = market.get('match')
    badge = {'nearby':'Nearby traded line','closest':'Closest available line',
             'related':'Related contract','equivalent':'Equivalent contract'}.get(match,'Selected contract')
    identity = market['ticker']
    if market.get('url'):
        identity = html.A(identity+' ↗', href=market['url'], target='_blank', rel='noopener noreferrer',
                          title='Open this event on Kalshi')
    content = [html.Div([html.H4(market['title']),html.Span(badge,className='structure-badge')],className='structure-contract-heading'),
        html.Small(identity, className='structure-contract')]
    if match == 'closest':
        content.append(html.P('This Kalshi contract has a different threshold. The activity shown is for the line above.',
                              className='structure-note'))
    elif match == 'nearby':
        content.append(html.P('These executions are for the line shown here. Each line has its own prices and settlement threshold.',
                              className='structure-note'))
    elif match == 'related':
        content.append(html.P('Related contract · settlement or refund rules differ, or exact equivalence is unverified. '
            'Its activity is shown separately and is not combined with the selected contract.', className='structure-note'))
    if market.get('rules'):
        content.append(html.Details([html.Summary('Settlement rules'), html.P(market['rules'],className='structure-note')]))
    is_kalshi = provider == 'Kalshi'
    content += [html.Div([html.Div([html.Small(label),html.Strong(amount(value,money)),html.Span(unit)])
        for label,value,money,unit in [
            ('24h volume',market.get('volume_24h'),not is_kalshi,'contracts' if is_kalshi else 'USD turnover'),
            ('Lifetime volume',market.get('volume'),not is_kalshi,'contracts' if is_kalshi else 'USD turnover'),
            ('Open interest',market.get('open_interest') if is_kalshi else (market.get('interest') or {}).get('dollars'),
             not is_kalshi,'contracts outstanding' if is_kalshi else 'USD · gross priced interest')]],className='structure-kpis'),
        html.P('Volume snapshot: '+stamp(market.get('quote_time'))+
            ('' if is_kalshi else ' · Open interest: '+stamp((market.get('interest') or {}).get('fetched_at'))),className='structure-time')]
    details = []
    count_label = 'Taker executions by direction' if is_kalshi else 'Purchase count (taker executions)'
    value_label = 'Direction-priced traded value' if is_kalshi else 'Amount paid for this outcome'
    contract_label = 'Executed contracts' if is_kalshi else 'Purchased shares'
    window = market.get('window')
    window_labels = {'24h':'last 24 hours','7d':'last 7 days'}
    if window in window_labels and market.get('history_trades') and not (trades and trades['classified']):
        content.append(html.P('No usable executions in the '+window_labels[window]+
                              '. Showing all available API history for this contract.',className='structure-note'))
        if trades and trades.get('error'):
            content.append(html.P('Recent trade coverage: '+trades['error'],className='structure-error'))
        trades = flow_summary(market['history_trades'],provider)
        window = 'all'
    content.append(html.H5(('Executed directional flow' if is_kalshi else 'Purchases by outcome')+' · '+
                           window_labels.get(window,'available API history')))
    if trades:
        sides = trades['sides']
        def values(field):
            return {side:sides[side].get(field) for side in ('yes','no')}
        def percentages(field):
            if any(sides[side].get(field) is None for side in ('yes','no')):return dict(yes=None,no=None)
            total = sum(sides[side][field] for side in ('yes','no'))
            return {side:100*sides[side][field]/total if total else None for side in ('yes','no')}
        metrics = [(count_label, values('buys'), False),
                   (value_label, values('buy_dollars'), True),
                   (contract_label, values('buy_contracts'), False)]
        # A capped sample's percentages are not market-wide betting splits.
        if trades['complete'] and not (trades['invalid'] or trades['unclassified']):
            metrics.extend([('Share of taker executions (%)' if is_kalshi else 'Share of purchase count (%)', percentages('buys'), False),
                            ('Share of direction-priced value (%)' if is_kalshi else 'Share of amount paid (%)', percentages('buy_dollars'), False)])
        clean = trades['complete'] and not (trades['invalid'] or trades['unclassified'])
        content += [html.Div([html.Span('Complete API window' if clean else 'Partial sample',
                className='structure-badge '+('structure-badge--complete' if clean else 'structure-badge--partial')),
            html.Span(('Requested '+stamp(trades['start'])+' · ' if window in window_labels else '')+
                      'Through '+stamp(trades['end']),className='structure-time')],className='structure-coverage'),
            html.P('Fetched '+stamp(trades.get('fetched_at')),className='structure-time'),
            html.Div([html.Div([html.Small(side.upper()+' DIRECTION' if is_kalshi else side.upper()+' PURCHASES'),
                html.Strong(labels[side]),html.Div([html.B(amount(sides[side]['buys'])),html.Span('Trade count (executions)' if is_kalshi else 'Purchase count (executions)')]),
                html.Div([html.B(amount(sides[side]['buy_dollars'],True)),html.Span(value_label)]),
                html.P(amount(sides[side]['buy_contracts'])+
                       (' contracts' if is_kalshi else ' shares'))],className='structure-outcome structure-outcome--'+side)
                for side in ('yes','no')],className='structure-outcomes'),
            flow_pies(labels,sides,kalshi=is_kalshi,complete=clean)]
        if trades.get('first_trade'):
            content.append(html.P(f"{int(trades['classified']):,} returned executions · "
                f"First {stamp(trades['first_trade'])} · Latest {stamp(trades['last_trade'])}",
                className='structure-time'))
        if not trades['classified']:
            content.append(html.P('No executions were returned for this contract in the requested window.' if clean else
                'No usable executions were returned. Side counts and traded values are unavailable.',className='structure-note'))
        if not clean:
            content.append(html.P('Counts and values are lower bounds from the returned sample; market-wide shares are unavailable.',
                                  className='structure-note'))
        content.append(html.Details([html.Summary('Executed flow · full measures'),table(labels,metrics)]))
        if is_kalshi:
            content.append(html.P('Each trade is counted once by taker direction. YES exposure includes buying YES or selling NO; '
                'NO exposure includes buying NO or selling YES. Direction-priced value = contracts × outcome price '
                '(NO = $1 − YES price), before fees. It measures directional flow, not cash deposited, unique bets or holdings.',className='structure-note'))
            content.append(price_history(trades,labels))
        else:
            content.append(html.P('Polymarket counts taker BUY fills and their purchase value. SELL fills are excluded from these '
                'purchase totals and listed below. Purchases can include resales; this is not current money held.', className='structure-note'))
            details += [html.H5('Sell activity'), table(labels,[
                ('Taker SELL executions', values('sells'), False), ('Taker SELL turnover', values('sell_dollars'), True)])]
        if trades['invalid'] or trades['unclassified']:
            content.append(html.P(f"Excluded {trades['invalid']} invalid and {trades['unclassified']} unclassified records.", className='structure-note'))
        if trades.get('error'):
            content.append(html.P('Trade coverage: '+trades['error'], className='structure-error'))
    else:
        content += [html.P('Trade data unavailable. Refresh to retry.',className='structure-note'),table(labels,[
            (count_label,{},False),(value_label,{},True)])]
    if book:
        bid, ask = quotes(book,provider)
        content += [html.H5('Current bid / ask'),html.P('Order book fetched '+stamp(book['fetched_at']),className='structure-time'),
            html.Div([html.Div([html.Strong(side.upper()+' · '+labels[side]),html.P([
                html.Span('Bid '+price(bid[side])),html.Span('Ask '+price(ask[side])),
                html.Span('Spread '+price(round(ask[side]-bid[side],10)) if bid[side] is not None and ask[side] is not None else 'Spread unavailable')])],
                className='structure-quote') for side in ('yes','no')],className='structure-outcomes')]
        content += [html.P(f'Resting size at each price, up to {BOOK_DEPTH} American odds levels per side. '
                           'Bids extend left and asks extend right. The dashed line marks the bid–ask midpoint '
                           'or the best available quote when only one side has orders.',className='structure-note'),
                    html.Div([depth_chart(book,provider,side,labels[side]) for side in ('yes','no')],
                             className='structure-depth-charts')]
        if is_kalshi:
            content.append(html.P('Asks are derived from opposite-side bids: YES ask = $1 − best NO bid. '
                'Displayed prices are unfilled orders; the trade chart shows past executions.',className='structure-note'))
        details += [html.H5('Resting buy liquidity'), html.P('Fetched '+stamp(book['fetched_at']), className='structure-time'),
            table(labels, [('Available contracts / shares', {s:book['sides'][s]['contracts'] for s in ('yes','no')}, False),
                           ('Unfilled bid value', {s:book['sides'][s]['dollars'] for s in ('yes','no')}, True)]),
            html.P('Outstanding bids can be canceled. This is available liquidity, not money already bet.', className='structure-note')]
        details.append(html.Details([html.Summary('Order-book depth · best 10 bid levels'),
            html.Div([html.Div([html.Strong(labels[side]), html.Table([
                html.Thead(html.Tr([html.Th('Price'), html.Th('Size'), html.Th('Bid value')])),
                html.Tbody([html.Tr([html.Td(f"${level['price']:.4f}"), html.Td(amount(level['size'])),
                    html.Td(amount(level['price']*level['size'], True))]) for level in book['sides'][side]['levels']])])])
                for side in ('yes','no')], className='structure-depth')]))
    else:
        content += [html.H5('Current bid / ask'),html.P('Order book unavailable. Prices and depth are not inferred from past trades.',className='structure-note')]
    if holders:
        details += [html.H5('Current Polymarket holdings · returned wallets'),
            html.P(('All returned holder pages fit in this snapshot' if holders['complete'] else 'Partial snapshot · first 100 holders per outcome')+
                ' · '+stamp(holders['fetched_at']), className='structure-time'),
            table(labels, [(label, {s:(holders['sides'][s] or {}).get(field) for s in ('yes','no')}, money)
                for label,field,money in [('Wallets returned','wallets',False), ('Shares held','shares',False),
                                         ('Reported entry cost','entry_cost',True), ('Current position value','current_value',True)]]),
            html.P('Wallets are not unique people. A wallet can hold both outcomes. These are gross positions for the '
                'returned holders; a partial holder snapshot is not a market-wide money split.', className='structure-note')]
    if details:
        content.append(html.Details([html.Summary('Resting liquidity, depth and holdings'), *details]))
    content.extend(html.P(error, className='structure-error') for error in market.get('errors', []))
    return html.Section(content, className='structure-contract-detail')


def render(data):
    cards = []
    selected = data.get('request',{}).get('provider','Kalshi')
    primary = 'Kalshi' if selected=='FanDuel' else selected
    for provider in sorted(data['providers'],key=lambda p:p != primary):
        if selected == provider == 'FanDuel':
            continue
        sportsbook = provider in SPORTSBOOKS
        state = data['providers'][provider];record = state.get('data') or {}
        source_label = 'Activity for the FanDuel selection' if provider=='Kalshi' and selected=='FanDuel' else (
            'Selected source' if provider == selected else 'Other source')
        content = [html.Div([html.H3(provider),html.Span(source_label,className='structure-source-label')],className='structure-source-heading'), html.P(('Updating · saved snapshot shown' if record.get('fetched_at') else 'Loading activity…') if state.get('pending') else
            'Fetched '+stamp(record['fetched_at']) if record.get('fetched_at') else
            'Not supplied by the connected odds feed' if sportsbook else 'Data unavailable', className='structure-time')]
        if record.get('notice'):
            content.append(html.P(record['notice'], className='structure-note'))
        if state.get('error'):
            content.append(html.P(('Saved snapshot shown. ' if record else '')+state['error'], className='structure-error'))
        content.extend(activity(market, provider) for market in record.get('markets', []))
        if not record.get('markets') and record.get('game_url'):
            content.append(html.A('Open this matchup on Kalshi ↗', href=record['game_url'], target='_blank', rel='noopener noreferrer'))
        content.extend(html.P(notice, className='structure-note') for notice in record.get('notices', []))
        if sportsbook:
            content.extend([table(dict(yes='Selected outcome',no='Opposite outcome'),[
                ('Number of sportsbook tickets',{},False),('Total money wagered',{},True)]),
                html.P(f'{provider} prices supply odds and implied probability. Ticket counts and handle require a separate data source.',
                       className='structure-note')])
        if provider == 'FanDuel':
            content.extend([
                html.A('FanDuel Research', href='https://www.fanduel.com/research', target='_blank', rel='noopener noreferrer'),
                html.P('Additional sportsbook context (different sources; not FanDuel splits):'),
                html.A('VSiN · DraftKings / Circa', href='https://data.vsin.com/betting-splits/', target='_blank', rel='noopener noreferrer'),
                html.Span(' · '), html.A('Action Network · public betting', href='https://www.actionnetwork.com/public-betting',
                                        target='_blank', rel='noopener noreferrer')])
        elif not sportsbook:
            content.append(html.A('Official data documentation', href='https://docs.kalshi.com/api-reference/market/get-trades'
                if provider == 'Kalshi' else 'https://docs.polymarket.com/api-reference/feeds/list-trades',
                target='_blank', rel='noopener noreferrer'))
        cards.append(html.Article(content, className='structure-source'+(' structure-source--primary' if provider == primary else '')))
    return html.Div(cards, className='structure-sources')


def register(app, service):
    buttons = dict(type='market-structure-open', context=ALL, surface=ALL)

    @app.callback(Output('structure-request','data'), Output('structure-modal','style'), Output('structure-prompt','children'),
        Input(buttons,'n_clicks'), Input('structure-close','n_clicks'), Input('structure-backdrop','n_clicks'),
        Input('market-url','hash'), Input('sport','value'), Input('workspace-page','value'), State(buttons,'id'),
        Input('structure-click','data'),
        prevent_initial_call=True)
    def structure_open(clicks, close, backdrop, location, sport, page, identities, selection=None):
        triggered = ctx.triggered_id
        if isinstance(triggered, str) and triggered in {'structure-close','structure-backdrop','market-url','sport','workspace-page'}:
            return None, {'display':'none'}, ''
        if triggered=='structure-click':
            if not selection or page!='market-summary':raise PreventUpdate
            target=selection.get('context')
        else:
            if not isinstance(triggered, dict):raise PreventUpdate
            index = next((i for i,identity in enumerate(identities) if identity == triggered), None)
            if index is None or not clicks[index]:raise PreventUpdate
            target=triggered['context']
        try:
            request = validate(json.loads(target))
        except (ValueError, TypeError, KeyError):
            return None, {'display':'none'}, 'This market could not be identified.'
        label = request['game']['away']['name']+' at '+request['game']['home']['name']+' · '+request['label']
        return request, {}, label

    app.clientside_callback('''function(request,data,live,window){
        if(!request)return true;
        if((live||[]).includes('live'))return false;
        const target=Object.assign({},request,{window:window||'all'});
        return !!(data&&JSON.stringify(data.request)===JSON.stringify(target)&&
            Object.values(data.providers).every(p=>!p.pending));
    }''', Output('structure-poll','disabled'), Input('structure-request','data'), Input('structure-data','data'), Input('structure-live','value'), Input('structure-window','value'))

    @app.callback(Output('structure-data','data'), Output('structure-content','children'),
        Input('structure-request','data'), Input('structure-refresh','n_clicks'), Input('structure-poll','n_intervals'), Input('structure-window','value'),
        State('structure-data','data'), State('structure-live','value'), prevent_initial_call=True)
    def structure_load(request, refresh, tick, window, previous, live):
        if not request:
            return None, ''
        request = {**request, 'window':window or 'all'}
        if (ctx.triggered_id == 'structure-poll' and 'live' not in (live or []) and previous
                and previous.get('request') == request and all(not p['pending'] for p in previous['providers'].values())):
            raise PreventUpdate
        data = service.read(request, refresh=ctx.triggered_id == 'structure-refresh')
        if data == previous:
            raise PreventUpdate
        return data, render(data)

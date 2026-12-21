"""Forecast and quoted win probabilities across a player's alternate lines."""

from collections import OrderedDict, defaultdict
import json
import math
from threading import RLock
from uuid import uuid4

from dash import Input, MATCH, Output, State, dcc, html
from dash.exceptions import PreventUpdate
import plotly.graph_objects as go

from app.components.presentation import (PALETTE, PROBABILITY_FILLS, SPORTSBOOK_PROBABILITY_COLOR,
                                         probability_comparison_layout, signed_state)
from app.sections.markets.player_distribution import distribution, threshold_curve
from app.sections.markets.quick_visibility import slot


SOURCE_STYLES = {
    'FanDuel': ('#75baff', 'diamond', 'solid'),
    'DraftKings': ('#ffac74', 'triangle-down', 'dashdot'),
    'BetMGM': ('#f1d582', 'hexagon', 'longdash'),
    'Kalshi': ('#8debab', 'square', 'dash'),
    'Polymarket': ('#b7b6ff', 'triangle-up', 'dot'),
}
SHARED_VIEWS = {'market','summary','kalshi','polymarket'}
FORECAST_COLORS = (PALETTE['accent'], '#f599c9', '#94cda3', '#95d6e8', '#d6b1a1', '#c0a9eb')
_views = OrderedDict()
_fits = OrderedDict()
_lock = RLock()


def player_line(comparison):
    key = (comparison or {}).get('key', ())
    return key if len(key) == 6 and key[0] == 'Player Props' else None


def sportsbook_line(row):
    market, line, side = row['market_key'], row.get('line'), row['selection']
    if not market.startswith('player_'):
        return None
    if market == 'player_anytime_td' and side in {'Yes', 'No'}:
        line, side = .5, 'Over' if side == 'Yes' else 'Under'
    if side not in {'Over', 'Under'} or not isinstance(line, (int, float)) or not math.isfinite(line):
        return None
    return ['Player Props', market.removesuffix('_alternate'), ' '.join(row['subject'].casefold().split()),
            line, 'gt' if side == 'Over' else 'lt', float(line).is_integer()]


def row_action(label, key, view, **context):
    if key is None or view is None:
        return label, {}
    return html.Button(label, type='button', className='prop-chart-button',
                       **{'aria-label': f'Compare forecast and market probabilities for {label}'}), block_action(key, view, **context)


def block_action(key, view, **context):
    return {'data-prop-chart': json.dumps(dict(key=key, view=view, **context), separators=(',', ':'))} if key and view else {}


def remember_fit(forecast):
    if forecast is None:
        return None
    identity=uuid4().hex
    with _lock:
        _fits[identity]=forecast
        if len(_fits)>64:_fits.popitem(last=False)
    return identity


def stored_fit(identity):
    with _lock:return _fits.get(identity)


def player_payloads(key, forecasts):
    payloads={}
    for method, forecast in forecasts.items():
        if isinstance(forecast,str):forecast=stored_fit(forecast)
        for (subject, market), fitted in getattr(forecast,'forecasts',{}).items():
            if market.removesuffix('_alternate')==key[1] and ' '.join(subject.casefold().split())==key[2]:
                try:
                    payloads[method]=distribution(fitted,[key[3]])
                except (ValueError,TypeError,OverflowError,AttributeError):
                    pass
                break
    return payloads


def mount(render):
    """Keep full ladders server-side, including lines outside the displayed page."""
    view = uuid4().hex
    with _lock:
        _views[view] = render
        if len(_views) > 64:
            _views.popitem(last=False)
    return view, outlet(view)


def outlet(view):
    shared = view in SHARED_VIEWS
    request = f'{view}-prop-request' if shared else dict(type='prop-chart-request', view=view)
    result = f'{view}-prop-result' if shared else dict(type='prop-chart-result', view=view)
    data = {'data-selection': None}
    if view in {'kalshi','market'}:
        data['data-model-revision'] = None
    attributes = {'data-prop-chart-result': view}
    result_panel = slot('summary', result, **attributes) if view == 'summary' else html.Div(id=result, **attributes)
    return html.Div([
        html.Div(id=request, style={'display': 'none'}, **data),
        result_panel,
    ])


def register(app):
    @app.callback(Output(dict(type='prop-chart-result', view=MATCH), 'children'),
                  Input(dict(type='prop-chart-request', view=MATCH), 'data-selection'),
                  State(dict(type='prop-chart-request', view=MATCH), 'id'), prevent_initial_call=True)
    def prop_line_probabilities(selection, identity):
        if not selection:
            raise PreventUpdate
        view = identity['view']
        with _lock:
            render = _views.get(view)
            if render is not None:
                _views.move_to_end(view)
        if render is None:
            content = message('This market view expired. Reopen the category or rerun Quick Filtering.')
        else:
            content = render(selection['key'], selection)
        return clicked(content, selection)


def clicked(content, selection):
    # Acknowledge the specific click so fast consecutive selections focus the latest chart.
    setattr(content, 'data-prop-chart-click', str(selection['click']))
    return content


def message(text):
    return html.P(text, className='chart-note prop-chart-message', role='status', tabIndex=-1)


def matching_side(key, row_key):
    return row_key and row_key[:3] == key[:3] and row_key[4] == key[4]


def add_sportsbook_edge(figure, lines, prices, forecasts, method, selected, provider):
    comparisons = {}
    for line in lines:
        quote = prices.get(line)
        estimate = forecasts.get(line)
        if quote is None or estimate is None or quote[1] != estimate[1]:
            continue
        implied, probability = quote[0], estimate[0]
        edge = probability - implied
        comparisons[line] = (implied, probability, 0.0 if math.isclose(edge, 0, abs_tol=1e-12) else edge)

    band_x, band_y = [], []
    # Fill only between comparable quotes. End the band where the interpolated
    # probabilities meet, and leave a gap at each unavailable quote or estimate.
    for left, right in zip(lines, lines[1:]):
        if left not in comparisons or right not in comparisons:
            continue
        left_price, left_model, left_edge = comparisons[left]
        right_price, right_model, right_edge = comparisons[right]
        if max(left_edge, right_edge) <= 0:
            continue
        if min(left_edge, right_edge) < 0:
            fraction = left_edge / (left_edge - right_edge)
            crossing = left + fraction * (right - left)
            price = left_price + fraction * (right_price - left_price)
            if left_edge < 0:
                left, left_price, left_model = crossing, price, price
            else:
                right, right_price, right_model = crossing, price, price
        band_x.extend((left, right, right, left, None))
        band_y.extend((left_price, right_price, right_model, left_model, None))

    name = f'{method} positive edge'
    if band_x:
        figure.add_trace(go.Scatter(x=band_x, y=band_y, mode='none', fill='toself',
            fillcolor=PROBABILITY_FILLS['edge'], name=name, legendgroup=name, showlegend=False, hoverinfo='skip'))
    positive = [(line, model, price, 100 * edge)
                for line, (price, model, edge) in comparisons.items() if edge > 0]
    if positive:
        x, y, implied, edges = zip(*positive)
        figure.add_trace(go.Scatter(x=x, y=y, text=[f'{price:.2%}' for price in implied], customdata=edges,
            mode='markers', name=name, legendgroup=name, legendrank=1100,
            marker=dict(color=PALETTE['warning'], size=9, symbol='circle', line=dict(color=PALETTE['panel'], width=1)),
            hovertemplate='Model %{y:.2%}<br>'+provider+' %{text}<br>Edge +%{customdata:.2f} pp<extra>%{fullData.name}</extra>'))
    if selected in comparisons:
        return comparisons[selected][2]
    return None


def chart(key, rows, *, waiting=False, fits=None, ladder_provider=None):
    prices, forecasts = defaultdict(dict), defaultdict(dict)
    ladder_lines = set()
    title = None
    for row in rows:
        outcome = row.get('comparison')
        row_key = player_line(outcome)
        if not matching_side(key, row_key):
            continue
        title = title or outcome['group']
        line, push = row_key[3], row_key[5]
        provider, price = row['provider'], row.get('implied')
        if provider == ladder_provider:
            ladder_lines.add(line)
        if price is not None and price < prices[provider].get(line, (math.inf, False))[0]:
            prices[provider][line] = (price, push, row.get('odds'))
        method, probability = row.get('method'), row.get('probability')
        if method and probability is not None:
            # Across duplicate quotes keep the estimate tied to the best price.
            rank = price if price is not None else math.inf
            if line not in forecasts[method] or rank < forecasts[method][line][2]:
                forecasts[method][line] = (probability, push, rank)

    direction = 'Over' if key[4] == 'gt' else 'Under'
    selected = key[3]
    figure = go.Figure()
    values = []

    def add_trace(name, points, color, symbol, dash, *, size, connect, lines=None, fill=None, market=False):
        lines = sorted(points) if lines is None else lines
        quoted = [points.get(line, (None, False, None)) for line in lines]
        details = [f'Odds {extra:+.0f}' if market and extra is not None else
                   'Pushes excluded' if push else 'Full settlement probability' for _, push, extra in quoted]
        figure.add_trace(go.Scatter(x=lines, y=[point[0] for point in quoted], name=name,
            mode='lines+markers' if connect else 'markers', connectgaps=False,
            line=dict(color=color, dash=dash, width=2.5), marker=dict(symbol=symbol, size=size, color=color),
            fill='tozeroy' if fill and len(points)>1 else None, fillcolor=fill, customdata=details,
            hovertemplate=direction+' %{x:g}<br>%{y:.2%} · %{customdata}<extra>%{fullData.name}</extra>'))
        if selected in points:
            values.append(html.Li(f'{name} {points[selected][0]:.2%}'))

    ladder_lines = sorted(ladder_lines)
    payloads=player_payloads(key,fits or {})
    for index, method in enumerate(dict.fromkeys([*forecasts,*payloads])):
        color=FORECAST_COLORS[index % len(FORECAST_COLORS)]
        fill=PROBABILITY_FILLS['forecast'] if index==0 else None
        if method in payloads:
            x,y=threshold_curve(payloads[method],above=key[4]=='gt')
            figure.add_trace(go.Scatter(x=x,y=y,mode='lines',name=f'{method} calculated distribution',
                line=dict(color=color,width=2.5,shape='hvh'),
                fill='tozeroy' if fill and len(x)>1 else None, fillcolor=fill,
                hovertemplate=direction+' %{x:g}<br>%{y:.2%}<extra>%{fullData.name}</extra>'))
        if method in forecasts:
            add_trace(f'{method} forecast', forecasts[method], color, 'circle', 'solid', size=5,
                      connect=method not in payloads, fill=fill if method not in payloads else None)
    for provider, points in prices.items():
        color, symbol, dash = SOURCE_STYLES[provider]
        ladder = provider == ladder_provider
        add_trace(f'{provider} implied', points, SPORTSBOOK_PROBABILITY_COLOR if ladder else color, symbol, dash,
                  size=5 if ladder else 7, connect=ladder, lines=ladder_lines if ladder else None,
                  fill=PROBABILITY_FILLS['sportsbook'] if ladder else None, market=True)
    if ladder_lines and prices.get(ladder_provider):
        for method, estimates in forecasts.items():
            edge = add_sportsbook_edge(figure, ladder_lines, prices[ladder_provider], estimates, method, selected, ladder_provider)
            if edge is not None:
                values.append(html.Li(html.Span(f'{method} edge vs {ladder_provider} {100 * edge:+.2f} pp', className='market-edge',
                                               **{'data-sign':signed_state(edge)})))

    heading = f'{title or "Player prop"} · {direction} {selected:g}'
    figure.update_layout(**probability_comparison_layout(f'{direction} line'))
    figure.add_vline(x=selected, line_color=PALETTE['muted'], line_dash='dot', layer='below')
    return html.Section([
        html.Div(html.H3(heading), className='panel-heading'),
        html.P('Calculating the selected forecast…' if waiting else 'A forecast is unavailable for these lines.',
               className='chart-note', role='status') if not forecasts and not payloads else None,
        html.Ul(values, className='prop-chart-values', **{'aria-label': f'Probabilities at {direction} {selected:g}'}) if values else None,
        dcc.Graph(figure=figure, config={'displaylogo': False}, responsive=True, style={'height': '420px'})
            if figure.data else html.P('No quoted or forecast probabilities are available.', className='chart-note'),
        html.P('Market points mark quoted thresholds. Sportsbook prices include bookmaker margin, and exchange prices are before fees. '
               'Whole-number sportsbook forecasts exclude pushes. Each source shows its lowest implied probability at each line.'
               + (f' Gold marks positive edge over {ladder_provider}. Shading connects positive edge between comparable quotes.'
                  if ladder_lines else ''), className='chart-note') if figure.data else None,
    ], className='panel ppp-chart prop-probability-chart'+(' prop-quotes-only' if not forecasts and not payloads else ''), tabIndex=-1,
       **{'aria-label': heading+' probability comparison'})

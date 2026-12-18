"""Serve large saved simulations in bounded pieces without resampling predictions."""
from collections import OrderedDict
from dataclasses import dataclass
from math import ceil
from operator import eq, ge, gt, le, lt, ne
from threading import Lock
from uuid import uuid4

from dash import Input, MATCH, Output, State, dash_table, dcc, html
from dash.exceptions import PreventUpdate

from app.components.presentation import table_cell, table_header
from .backtesting_results import chart_grid, prediction_table, table_rows


CHARTS = {
    'timeline': 'Predicted vs. actual over time', 'parity': 'Prediction agreement',
    'residual': 'Forecast error distribution', 'rolling': 'Rolling absolute error',
    'calibration': 'Probability calibration', 'accuracy': 'Historical accuracy by game',
}
PAGE_SIZE = 12


def _predicate(node, fields, depth=0):
    """Evaluate Dash's parsed filter tree on the same formatted cells as the table."""
    if depth > 24 or not isinstance(node, dict):
        raise ValueError('Invalid table filter')
    left, right = node.get('left'), node.get('right')
    op = node.get('subType')
    if node.get('type') == 'logical-operator':
        a = _predicate(left, fields, depth+1)
        b = _predicate(right, fields, depth+1)
        if op == '&&':
            return lambda row: a(row) and b(row)
        if op == '||':
            return lambda row: a(row) or b(row)
    if node.get('type') == 'open-block':
        return _predicate(node.get('block'), fields, depth+1)
    field = (left or {}).get('value')
    if field not in fields:
        raise ValueError('Unknown column')
    if op in ('is nil', 'is blank'):
        return lambda row: row[field] is None or (op == 'is blank' and row[field] == '')
    value = (right or {}).get('value')
    if op == 'contains':
        return lambda row: row[field] is not None and str(value) in str(row[field])
    if op == 'datestartswith':
        return lambda row: str(row[field]).startswith(str(value))
    compare = {'=': eq, '!=': ne, '>': gt, '>=': ge, '<': lt, '<=': le}.get(op)
    if not compare:
        raise ValueError('Unknown filter operation')

    def matches(row):
        actual = row[field]
        if actual is None:
            return compare is ne
        try:
            return compare(float(actual), float(value))
        except (ValueError, TypeError):
            return compare(str(actual), str(value))
    return matches


def _skips(rows):
    return [dict(date=row['date'][:10], game=row['game_id'], reason=row['reason']) for row in rows]


@dataclass
class ReportView:
    result: dict
    target: str
    records: list
    metrics: dict
    coverage: dict

    def table(self, section, page, sort, filters):
        if section not in ('predictions', 'skipped'):
            raise PreventUpdate
        skipped = section == 'skipped'
        source = self.result['skipped'] if skipped else self.records
        project = _skips if skipped else table_rows
        offset = max(0, int(page or 0)) * PAGE_SIZE
        if not sort and not filters:
            return project(source[offset:offset+PAGE_SIZE]), ceil(len(source)/PAGE_SIZE)
        rows = project(source)
        if rows and filters:
            predicate = _predicate(filters, rows[0])
            rows = [row for row in rows if predicate(row)]
        for order in reversed(sort or []):
            field = order['column_id']
            if rows and field in rows[0]:
                rows.sort(key=lambda row: (row[field] is not None, row[field]), reverse=order['direction']=='desc')
        return rows[offset:offset+PAGE_SIZE], ceil(len(rows)/PAGE_SIZE)


class ReportPages:
    """Only opaque handles leave this app instance. An old view cannot update a new one."""
    def __init__(self):
        self._lock = Lock()
        self._views = OrderedDict()
        self._size = 0

    @staticmethod
    def large(result):
        return len(result['records']) + len(result.get('skipped', [])) > 512

    def _save(self, value, size):
        token = uuid4().hex
        with self._lock:
            while self._views and (len(self._views) >= 8 or self._size + size > 160000):
                _, (_, removed) = self._views.popitem(last=False)
                self._size -= removed
            self._views[token] = value, size
            self._size += size
        return token

    def _read(self, token):
        with self._lock:
            if isinstance(token, str) and token in self._views:
                self._views.move_to_end(token)
                return self._views[token][0]
        return None

    def reference(self, result):
        if not isinstance(result, dict) or not result.get('records') or not self.large(result):
            return result
        token = self._save(result, len(result['records']) + len(result.get('skipped', [])))
        return dict(report_token=token, run_id=result['run_id'],
                    context={key:result['context'][key] for key in ('sport','group','model')})

    def resolve(self, ref, context, service):
        if not ref or not context or any(ref.get('context', {}).get(k) != context.get(k)
                                         for k in ('sport','group','model')):
            return None
        if 'report_token' not in ref:
            return ref
        result = self._read(ref['report_token'])
        if result is None:
            result = service.saved(context['sport'], context['group'], context['model'], ref['run_id'])
        if (isinstance(result, dict) and result.get('run_id') == ref.get('run_id')
                and all(result['context'][key] == context[key] for key in ('sport','group','model'))):
            return result
        return None

    def details(self, result, target, records, metrics, coverage):
        view = ReportView(result, target, records, metrics, coverage)
        token = self._save(view, len(records) + len(result['skipped']))
        def identity(kind, section):
            return dict(type=kind, view=token, section=section)

        def options(section, count):
            return dict(id=identity('report-table', section), page_count=ceil(count / PAGE_SIZE),
                        page_current=0, page_action='custom', sort_action='custom', sort_by=[],
                        filter_action='custom', filter_query='')

        panels = [html.Div([
            html.Button('Show ' + title, id=identity('report-trigger', section), n_clicks=0,
                        className='report-chart-trigger export-button'),
            dcc.Loading(html.Div(id=identity('report-chart', section)), delay_show=150, color='#57dbc4'),
        ], className='backtest-chart report-chart-slot') for section, title in CHARTS.items()]
        skipped = result['skipped']
        reasons = dash_table.DataTable(data=_skips(skipped[:PAGE_SIZE]), page_size=PAGE_SIZE,
            columns=[dict(name=key.title(), id=key) for key in ('date', 'game', 'reason')],
            style_cell=table_cell(whiteSpace='normal', height='auto'), style_header=table_header(),
            style_table={'overflowX': 'auto'}, **options('skipped', len(skipped))) if skipped else None
        return [
            html.Div(panels, className='backtest-chart-grid'),
            prediction_table(table_rows(records[:PAGE_SIZE]), f'{records[0]["interval_level"]:.0%}',
                             **options('predictions', len(records))),
            html.Details([html.Summary(f'Skipped games and reasons ({len(skipped)})'), reasons],
                         className='panel backtest-skipped'),
        ]


def register(app):
    pages = app._report_pages = ReportPages()
    def pattern(kind):
        return dict(type=kind, view=MATCH, section=MATCH)

    @app.callback(Output(pattern('report-chart'), 'children'), Output(pattern('report-trigger'), 'style'),
                  Input(pattern('report-trigger'), 'n_clicks'), State(pattern('report-trigger'), 'id'),
                  prevent_initial_call=True)
    def report_chart(clicks, identity):
        if not clicks or identity['section'] not in CHARTS:
            raise PreventUpdate
        view = pages._read(identity['view'])
        if not isinstance(view, ReportView):
            return 'This view expired. Reopen the saved simulation to refresh the charts.', {'display':'none'}
        return chart_grid(view.records, view.result['context'], view.target, view.metrics,
                          view.coverage, identity['section']), {'display':'none'}

    table = pattern('report-table')
    @app.callback(Output(table,'data'), Output(table,'page_count'), Output(table,'page_current'),
                  Input(table,'page_current'), Input(table,'sort_by'), Input(table,'derived_filter_query_structure'),
                  State(table,'id'), prevent_initial_call=True)
    def report_table(page, sort, filters, identity):
        view = pages._read(identity['view'])
        if not isinstance(view, ReportView):
            return [dict(game='View expired. Reopen this simulation.')], 1, 0
        try:
            rows, count = view.table(identity['section'], page, sort, filters)
            if page and page >= count:
                rows, count = view.table(identity['section'], 0, sort, filters)
                page = 0
            return rows, count, page or 0
        except (KeyError, TypeError, ValueError, AttributeError):
            return [dict(game='Check the column filter.')], 1, 0

"""Shared dashboard form fields and KPI cards."""

from dash import html
from dash._utils import stringify_id


def field(label, component, hint=None, *, label_id=None):
    return html.Div([html.Label(label, htmlFor=stringify_id(component.id), **({'id': label_id} if label_id else {})), component,
                     html.Small(hint) if hint else None], className="field")

def kpi(label, value, detail):
    return html.Div([html.Span(label, className="eyebrow"), html.Strong(value),
                     html.Small(detail)], className="kpi")

"""Bind filter output to the game and snapshot that produced it."""

import json

from dash import Input, Output, html
from sports_analytics.nfl_markets import DEDICATED_SPORTSBOOKS


PROMPTS = {
    'market': 'Click Quick Filtering to show the top three selections and all remaining matches.',
    'kalshi': 'Click Quick Filtering to compare all selected methods and see the top three edges.',
    'polymarket': 'Live scans cover the whole game. Saved scans use the selected snapshot.',
    'summary': 'Choose methods and thresholds, then click Run Quick Filtering.',
}


def scoped(content, location, selection, sequence=None):
    setattr(content, 'data-quick-scope', json.dumps([location, None if selection is None else str(selection)],
                                                   separators=(',', ':'), ensure_ascii=False))
    if sequence is not None:
        setattr(content, 'data-quick-sequence', str(sequence))
    return content


def status(message, location, selection, sequence=None):
    return scoped(html.Span(message), location, selection, sequence) if message else ''


def progress_key(job, run):
    return f'{job}:{run}' if run is not None else None


def progress_meter(percent, label):
    style = {} if percent is None else dict(className='quick-progress-meter', style={'--quick-progress':f'{percent}%'})
    return html.Progress(value=percent, max=100, **style, **{'aria-label':label})


def summary_location(bundle, sport):
    mode = (bundle or {}).get('mode')
    suffix = f'{mode}-market' if mode in DEDICATED_SPORTSBOOKS else 'market-summary'
    return f'#{sport.lower()}-{suffix}'


def slot(provider, identifier, *, class_name='', **kwargs):
    return html.Div(id=identifier, className=f'quick-result-slot {class_name}'.strip(),
                    **{'data-quick-provider': provider}, **kwargs)


def feedback(provider, identifier, *, starting=None):
    return html.Div([
        *([slot(provider, f'{provider}-quick-start-slot', children=starting)] if starting is not None else []),
        slot(provider, f'{provider}-quick-status', class_name='criteria-status', role='status'),
        slot(provider, identifier, class_name='quick-filter-output'),
        html.P(PROMPTS[provider], className='saved-market-empty quick-filter-placeholder'),
    ], id=f'{provider}-quick-feedback', className='quick-filter-feedback', **{'data-quick-selection': None})


def register(app):
    for provider, control in [('market', 'market-snapshot'), ('kalshi', 'kalshi-snapshot'),
                              ('polymarket', 'polymarket-snapshot'), ('summary', 'summary-game')]:
        fallback = '"live"' if provider in {'kalshi','polymarket'} else 'null'
        app.clientside_callback(f'function(value){{return value==null?{fallback}:String(value);}}',
            Output(f'{provider}-quick-feedback', 'data-quick-selection'), Input(control, 'value'))

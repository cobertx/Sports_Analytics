"""Screenshot bet entry and settlement timestamp controls."""

import re

from dash import dcc, html

from app.components.controls import field
from app.sections.pnl import screenshot_entry
from sports_analytics import pnl


def timestamp(label, day, time):
    time = str(time or '').strip()
    if not day:
        if time:
            raise ValueError(f'Choose a date for the {label.lower()}.')
        return None
    if time and not re.fullmatch(r'\d{2}:\d{2}(?::\d{2})?(?:[+-]\d{2}:\d{2})?', time):
        raise ValueError(f'Use HH:MM or HH:MM:SS for the {label.lower()}.')
    return pnl.stamp(f'{day}T{time or "00:00"}', required=True)


def timestamp_field(label, prefix):
    return html.Div([
        field(label, dcc.DatePickerSingle(id=prefix+'-date', display_format='MMM D, YYYY',
                                         placeholder='Choose a date', clearable=True)),
        field('Local time', dcc.Input(id=prefix+'-time', type='text', placeholder='HH:MM', maxLength=14)),
    ], className='pnl-timestamp')


def layout():
    return html.Details([
        html.Summary('Manual Bet Entries'),
        screenshot_entry.layout(),
    ], className='panel pnl-form')

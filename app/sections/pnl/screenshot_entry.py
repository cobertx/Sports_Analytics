"""Review private screenshot drafts before any changes reach the ledger."""

from collections import defaultdict
from datetime import datetime
from pathlib import Path
import sqlite3
from uuid import uuid4

from dash import ALL, Input, Output, State, dcc, html, no_update
from dash.exceptions import PreventUpdate

from app.components.controls import field
from sports_analytics import fanduel_receipts, pnl


FIELDS = (
    ('description', 'Bet / selection', 'text'), ('market', 'Market', 'text'),
    ('sport', 'Sport', ['NBA', 'NFL', 'NCAAF', 'Other']), ('market_type', 'Market type', list(pnl.MARKET_TYPES)),
    ('status', 'Result', [dict(label=s.replace('_', ' ').title(), value=s) for s in pnl.STATUSES]),
    ('stake', 'Cash stake ($)', 'money'), ('american_odds', 'American odds', 'number'),
    ('return_amount', 'Return ($) or cash-out profit ($)', 'money'),
    ('placement_fees', 'Placement fees ($)', 'money'), ('fees', 'Settlement fees ($)', 'money'),
    ('placed_at', 'Execution timestamp', 'text'), ('settled_at', 'Settlement timestamp', 'text'),
    ('ticket_id', 'FanDuel bet ID', 'text'), ('legs', 'Parlay legs', 'legs'),
)


def layout():
    return html.Div([
        dcc.Store(id='pnl-screenshot-drafts'),
        dcc.Upload(id='pnl-screenshot-upload', children=html.Div([
            html.Strong('Drop FanDuel bet screenshots here'), html.Span('or choose PNG or JPEG files'),
        ]), accept='image/png,image/jpeg', multiple=True, max_size=fanduel_receipts.MAX_BYTES,
            className='pnl-screenshot-drop', className_active='pnl-screenshot-active',
            className_disabled='pnl-screenshot-disabled'),
        html.P('Upload up to five FanDuel My Bets screenshots. Review the extracted bets before saving.',
               className='chart-note'),
        html.Div(id='pnl-screenshot-status', className='load-status', role='status'),
        html.Div(id='pnl-screenshot-review', className='pnl-screenshot-review'),
        html.Button('Add reviewed bets', id='pnl-screenshot-save', n_clicks=0, disabled=True,
                    className='apply-criteria-button'),
        html.P(id='pnl-screenshot-save-status', className='load-status', role='status'),
    ], className='pnl-screenshot-entry')


def ticket_form(ticket, draft, duplicate):
    controls = []
    for key, label, kind in FIELDS:
        identity = dict(type='pnl-screenshot-field', ticket=ticket, field=key)
        value = draft.get(key)
        if isinstance(kind, list):
            control = dcc.Dropdown(id=identity, options=kind, value=value, placeholder='Choose')
        elif kind == 'legs':
            control = dcc.Textarea(id=identity, value=value, placeholder='One leg per line', maxLength=3000)
        elif kind == 'text':
            placeholder = 'YYYY-MM-DD or YYYY-MM-DDTHH:MM' if key.endswith('_at') else None
            control = dcc.Input(id=identity, type='text', value=value, placeholder=placeholder, maxLength=500)
        else:
            control = dcc.Input(id=identity, type='number', value=float(value) if value is not None else None,
                                step=.01 if kind == 'money' else 'any')
        controls.append(field(label, control))
    missing = []
    for name, label in [('description', 'selection'), ('market', 'market'), ('stake', 'stake'), ('status', 'result'),
                        ('placed_at', 'execution date')]:
        if draft.get(name) in (None, ''):
            missing.append(label)
    if draft.get('status') != 'open' and not draft.get('settled_at'):
        missing.append('settlement date if settled')
    if draft.get('status') in {'won', 'cashed_out', 'settled'} and draft.get('return_amount') in (None, ''):
        missing.append('return')
    return html.Fieldset([
        html.Legend(f'Bet {ticket + 1}'),
        dcc.Checklist(id=dict(type='pnl-screenshot-include', ticket=ticket),
                      options=[dict(label='Include this bet', value='include')], value=[]),
        html.P('Possible duplicate in Bet History. Compare the receipt before including.',
               className='pnl-screenshot-warning') if duplicate else None,
        html.P('Review missing fields including ' + ', '.join(missing) + '.',
               className='pnl-screenshot-warning') if missing else None,
        html.Div(controls, className='pnl-screenshot-fields'),
    ], className='pnl-screenshot-ticket')


def similar_bet(draft, records):
    day = (draft.get('placed_at') or '')[:10]
    if not day or draft.get('stake') is None:
        return False
    try:
        stake = pnl.money(draft['stake'])
    except ValueError:
        return False
    odds = (draft.get('american_odds') or '').lstrip('+')
    return any(datetime.fromisoformat(record['placed_at']).astimezone(pnl.ZONE).date().isoformat() == day
               and record['stake'] == stake
               and (not odds or record.get('american_odds') in {odds, None}) for record in records)


def register(app, ledger):
    @app.callback(Output('pnl-screenshot-review','children'), Output('pnl-screenshot-drafts','data'),
                  Output('pnl-screenshot-status','children'), Output('pnl-screenshot-save','disabled'),
                  Input('pnl-screenshot-upload','contents'), State('pnl-screenshot-upload','filename'),
                  State('sport','value'), prevent_initial_call=True,
                  running=[(Output('pnl-screenshot-upload','disabled'), True, False)])
    def pnl_read_screenshots(contents, filenames, tab):
        if tab != 'PNL' or not contents:
            raise PreventUpdate
        if not isinstance(contents, list) or len(contents) > fanduel_receipts.MAX_IMAGES:
            return [], None, 'Choose up to five screenshots at a time.', True
        try:
            existing = [bet for bet in ledger.records() if bet['record_type'] == 'bet' and bet['account_key'] == 'fanduel']
        except sqlite3.Error:
            return [], None, 'Bet History is unavailable. Try the upload again after it loads.', True
        seen = {bet['external_id'] for bet in existing}
        tickets, messages = [], []
        skipped = 0
        for index, file in enumerate(contents):
            name = Path(filenames[index]).name[:100] if filenames and index < len(filenames) else f'Image {index + 1}'
            try:
                drafts = fanduel_receipts.drafts(file)
            except ValueError as exc:
                messages.append(html.Li(f'{name} — {exc}'))
                continue
            if not drafts:
                messages.append(html.Li(f'{name} — No FanDuel bet cards were detected in this image.'))
            for draft in drafts:
                identity = 'fanduel-ticket-' + (draft['ticket_id'].lower() or draft['draft_id'])
                if identity in seen:
                    skipped += 1
                    continue
                seen.add(identity)
                tickets.append(draft)
        if len(tickets) > fanduel_receipts.MAX_TICKETS:
            return [], None, 'Review up to 40 bets at a time. Upload fewer screenshots.', True
        summary = [f'{len(tickets)} bets ready for review. {skipped} matching bet IDs skipped.']
        if tickets:
            summary.append(html.P('Verify the odds and amounts, enter missing dates, and select each bet to add. '
                                  'Date-only settlements use the end of that day.', className='chart-note'))
        if messages:
            summary.append(html.Ul(messages))
        cards = [ticket_form(i, draft, similar_bet(draft, existing)) for i, draft in enumerate(tickets)]
        return cards, [{'draft_id': draft['draft_id']} for draft in tickets], summary, not tickets

    @app.callback(Output('pnl-revision','data',allow_duplicate=True), Output('pnl-screenshot-save-status','children'),
                  Output('pnl-screenshot-review','children',allow_duplicate=True),
                  Output('pnl-screenshot-drafts','data',allow_duplicate=True),
                  Output('pnl-screenshot-status','children',allow_duplicate=True),
                  Output('pnl-screenshot-save','disabled',allow_duplicate=True),
                  Input('pnl-screenshot-save','n_clicks'), State('pnl-screenshot-drafts','data'),
                  State(dict(type='pnl-screenshot-include',ticket=ALL),'value'),
                  State(dict(type='pnl-screenshot-include',ticket=ALL),'id'),
                  State(dict(type='pnl-screenshot-field',ticket=ALL,field=ALL),'value'),
                  State(dict(type='pnl-screenshot-field',ticket=ALL,field=ALL),'id'),
                  State('pnl-token','data'), State('sport','value'), prevent_initial_call=True)
    def pnl_save_screenshots(clicks, drafts, included, include_ids, values, field_ids, token, tab):
        if tab != 'PNL' or not clicks or not drafts:
            raise PreventUpdate
        selected = [identity['ticket'] for identity, value in zip(include_ids, included)
                    if value == ['include'] and 0 <= identity['ticket'] < len(drafts)]
        fields = defaultdict(dict)
        for identity, value in zip(field_ids, values):
            fields[identity['ticket']][identity['field']] = value
        error = None
        if not selected:
            error = 'Select at least one reviewed bet to add.'
        records = []
        for ticket in selected:
            try:
                records.append(fanduel_receipts.import_row(drafts[ticket], fields[ticket]))
            except ValueError as exc:
                error = f'Bet {ticket + 1} — {exc}'
                break
        if not error:
            try:
                result = ledger.write('import', records, f'{token}:screenshots:{clicks}' if token else None)
                return uuid4().hex, result['message'], [], None, '', True
            except (ValueError, sqlite3.Error) as exc:
                error = str(exc)
        return no_update, error, no_update, no_update, no_update, no_update

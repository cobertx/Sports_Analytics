"""Same-position report coverage, filters and chart markers for a linked player prop."""
from collections import Counter
from html import escape

import plotly.graph_objects as go

from app.components.presentation import PALETTE
from app.sections.markets.prompt_history import outcomes
from sports_analytics.display_time import eastern_datetime
from sports_analytics.prop_availability import game_reports


def _summary(games, metric, target):
    result = outcomes(games, metric, target)
    hits, count = result.eq('Hit').sum(), result.notna().sum()
    if not count:
        return 'No recorded games'
    summary = f'{hits}/{count} hits · {games[metric].mean():.1f} average'
    if 'min' in games and games['min'].notna().any():
        summary += f" · {games['min'].mean():.1f} min"
    return summary


def _with_teammate(frame, history, teammate):
    """Only compare actual appearances together. Unreported games are not evidence of health."""
    rows = frame.loc[frame.entity_name.eq(teammate) & frame.team.isin(history.team.unique())]
    if rows.entity_id.nunique() != 1:
        return history.iloc[:0]
    if 'min' in rows:
        rows = rows[rows['min'].gt(0)]
    return history.merge(rows[['team', 'game_id']].drop_duplicates(), on=['team', 'game_id'])


def teammate_history(frame, history, metric, target, store, selection):
    reports, linked = game_reports(frame, history, target['sport'], store, target.get('as_of'))
    names = Counter(name for report in reports.values() for name in report.out)
    groups = {name: {game for game, r in reports.items() if name in r.out} for name in names}
    groups['any'] = {game for game, r in reports.items() if r.out}
    groups['linked'] = {game for game, r in reports.items() if set(linked).intersection(r.out)}
    options = []
    if groups['any']:
        options.append(dict(label=f"Any teammate out · {len(groups['any'])}", value='any'))
        if len(linked) > 1 and groups['linked']:
            options.append(dict(label=f"Also out for this matchup · {len(groups['linked'])}", value='linked'))
        for name in sorted(names, key=lambda n: (n not in linked, -names[n], n)):
            options.append(dict(label=f'{name} out · {names[name]}', value=name))
    # Never reuse a teammate left in the control by a different prop.
    active = selection if isinstance(selection, str) and any(item['value'] == selection for item in options) else None
    focus = active or ('linked' if groups['linked'] else 'any')
    subset = history[history.game_id.isin(groups[focus])]
    coverage = sum(report.retrieved is not None for report in reports.values())
    note = f'ESPN pregame reports matched {coverage}/{len(history)} prior games. '
    if not coverage:
        note += 'A saved report within 24 hours and a recorded position are needed.'
    elif not names:
        note += 'No same-position teammate was listed out in the matched games.'
    else:
        note += 'Diamonds mark same-position absences. Missing reports are unknown.'
    if linked:
        note += ' Latest report for this matchup lists ' + ', '.join(linked) + ' out.'
    label = {'any': 'Teammate out', 'linked': 'Matching this matchup'}.get(focus, f'{focus} out')
    baseline = f'All prior games · {_summary(history, metric, target)}'
    if focus in names:
        together = _with_teammate(frame, history, focus)
        if not together.empty:
            baseline = f'{focus} also played · {_summary(together, metric, target)}'
        overlap = set.intersection(*(set(reports[game].out) for game in groups[focus])) - {focus}
        if overlap:
            note = f"Every selected game also listed {', '.join(sorted(overlap))} out. " + note
    meta = dict(options=options, note=note, active=active,
                summary=f'{label} · {_summary(subset, metric, target)}' if names else 'Same-position injury history',
                baseline=baseline)
    return reports, meta, subset if active else history


def highlight(figure, games, metric, reports):
    markers = [(i, value, ', '.join(reports[game].out))
               for i, (game, value) in enumerate(zip(games.game_id, games[metric]), 1)
               if game in reports and reports[game].out]
    if not markers:
        return
    x, y, names = zip(*markers)
    figure.add_trace(go.Scatter(
        name='Teammate out', x=x, y=y, mode='markers', text=[escape(name) for name in names],
        marker=dict(symbol='diamond', size=11, color=PALETTE['warning'],
                    line=dict(width=1.5, color=PALETTE['bg'])),
        hovertemplate='Listed out · %{text}<extra></extra>'))


def report_columns(table, history, reports):
    labels, times = [], []
    for game in history.game_id:
        report = reports.get(game)
        if report and report.retrieved:
            times.append(eastern_datetime(report.retrieved).strftime('%b %d, %H:%M %Z'))
            labels.append('Out · ' + ', '.join(report.out) if report.out else 'None matched')
        else:
            times.append('—')
            labels.append('Unknown')
    table.insert(1, 'teammates_out', labels)
    if 'min' in history and 'min' not in table and history['min'].notna().any():
        table.insert(2, 'min', history['min'])
    table['pregame_report'] = times

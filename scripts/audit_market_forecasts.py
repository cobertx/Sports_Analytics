"""Offline walk-forward audit of the dashboard's available game and player methods.

Use a fresh --root for new data. Existing JSON reports in that root are checked
without refitting. No source refreshes or updates to the dashboard report list.
"""
import argparse
from datetime import datetime, timezone
import json
from math import isclose, isfinite, log, log1p, sqrt
from pathlib import Path
from statistics import fmean
import sys
from unittest.mock import patch

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.sections.backtesting.backtesting_view import available_models
from sports_analytics.backtesting_service import BacktestingService


SPORTS = ('NBA', 'NFL', 'NCAAF')
PLAYER_TARGETS = {
    'NBA': [('player_points', 14.5), ('player_rebounds', 5.5), ('player_assists', 3.5)],
    'football': [('player_pass_yds', 225.5), ('player_reception_yds', 39.5), ('player_rush_yds', 49.5)],
}


def check(ok, reason):
    if not ok:
        raise ValueError(reason)


def score(rows, line):
    """Derive the event from the observed value, independently of event_actual."""
    errors, brier, losses, correct, intervals, forecasts, events = [], [], [], [], [], [], []
    for row in rows:
        actual, mean, p = row['actual'], row['predicted'], row['probability']
        check(all(isfinite(x) for x in (actual, mean, p)) and 0 <= p <= 1, 'Invalid prediction')
        check(row['lower'] <= row['upper'], 'Invalid interval')
        intervals.append(row['lower'] <= actual <= row['upper'])
        errors.append(mean - actual)
        event = None if actual == line else int(actual > line)
        check(row['push'] == (event is None) and row['event_actual'] == event, 'Incorrect event or push')
        if event is None:
            continue
        forecasts.append(p)
        events.append(event)
        brier.append((event - p)**2)
        correct.append((p >= .5) == event)
        p = min(1 - 1e-12, max(1e-12, p))
        losses.append(-log(p) if event else -log1p(-p))
    check(bool(events), 'No settled observations')
    return dict(samples=len(rows), probability_samples=len(events), pushes=len(rows)-len(events),
                mae=fmean(map(abs, errors)), bias=fmean(errors), rmse=sqrt(fmean(e*e for e in errors)),
                coverage_80=fmean(intervals), brier=fmean(brier), log_loss=fmean(losses),
                accuracy=fmean(correct), forecast=fmean(forecasts), observed=fmean(events))


def verify(report, settings, as_of):
    """Validate saved observations, the score summary and calibration counts."""
    context = report['context']
    for key in ('sport', 'group', 'limit', 'market', 'line'):
        check(context[key] == settings.get(key), f'Wrong {key} in replay')
    check(context['model'] == settings['key'] and not context['include_playoffs'], 'Unexpected model or season scope')
    rows = report['records']
    check(report['attempted'] == len(rows)+len(report['skipped']), 'Unaccounted attempts')
    index = {}
    for row in rows:
        tip = pd.Timestamp(row['date'])
        check(tip < as_of, f'Future event {tip}')
        if row.get('latest_training'):
            check(pd.Timestamp(row['latest_training']).date() <= tip.date(), 'Future training date')
        for key in ('injury_report_at', 'lineup_scenarios_at'):
            if row.get(key):
                check(pd.Timestamp(row[key]) < tip, f'Late {key}')
        identity = (tip, row['game_id'], row.get('player_id'))
        check(identity not in index, f'Duplicate observation {identity}')
        if settings['group'] == 'game-outcome':
            check(row['actual'] == row['actual_margin'] and row['predicted'] == row['predicted_margin'],
                  'Wrong game target')
            check(all(isfinite(row[k]) for k in ('actual_total','predicted_total')), 'Invalid game total')
        index[identity] = row
    stats = score(rows, settings.get('line') or 0)
    for key, value in stats.items():
        if key not in ('forecast','observed'):
            check(isclose(value, report['metrics'][key], abs_tol=1e-10, rel_tol=1e-10), f'Incorrect {key}')
    bins = report['metrics']['reliability']
    check(sum(b['n'] for b in bins) == stats['probability_samples'], 'Wrong calibration sample count')
    for key in ('predicted','observed'):
        mean = sum(b[key]*b['n'] for b in bins)/stats['probability_samples']
        check(isclose(mean, stats['forecast' if key=='predicted' else 'observed'], abs_tol=1e-10),
              f'Incorrect calibration {key}')
    return index


def cohort(service, root, sport, group, limit, market, line, as_of, verify_only):
    """Run each method with the same target and compare only common observations."""
    indexes, skipped = {}, {}
    name = market or 'home_margin'
    for model in available_models(sport, group):
        key = model.key
        settings = dict(sport=sport, group=group, key=key, limit=limit, prepare_history=False)
        if market:
            settings.update(market=market, line=line)
        path = root / f'{sport}-{name}-{key}.json'
        if not path.is_file() and not verify_only:
            print('Replaying', path.name, flush=True)
            report = service.run(**settings)
            path.write_text(json.dumps(report, allow_nan=False), encoding='utf8')
        else:
            report = json.loads(path.read_text(encoding='utf8'))
        try:
            indexes[key] = verify(report, settings, as_of)
        except ValueError as exc:
            raise ValueError(f'{path.name} failed verification. {exc}') from exc
        skipped[key] = len(report['skipped'])
    common = sorted(set.intersection(*(set(index) for index in indexes.values())))
    check(bool(common), f'No common observations for {sport} {name}')
    for identity in common:
        actuals = {(index[identity]['actual'], index[identity].get('actual_total')) for index in indexes.values()}
        check(len(actuals) == 1, f'Different observed outcomes for {identity}')
    event = f"{name.removeprefix('player_').replace('_',' ')} over {line:g}" if market else 'home win'
    days = [identity[0].date() for identity in common]
    games = len({identity[1] for identity in common})
    lines = [f'### {sport} {event}', '',
             f'The shared sample covers {games} games from {min(days)} through {max(days)} UTC.', '',
             '| Method | Scored | Skipped | Settled in common | Correct | Brier | Log loss | Mean p | Observed | MAE | Bias | 80% covered |'
             + ('' if market else ' Total MAE |'),
             '|---'+'|---:'*(11 if market else 12)+'|']
    for key, index in indexes.items():
        rows = [index[identity] for identity in common]
        m = score(rows, line or 0)
        text = (f"| {key.upper()} | {len(index)} | {skipped[key]} | {m['probability_samples']} | "
                f"{m['accuracy']:.1%} | {m['brier']:.4f} | {m['log_loss']:.3f} | {m['forecast']:.1%} | "
                f"{m['observed']:.1%} | {m['mae']:.2f} | {m['bias']:+.2f} | {m['coverage_80']:.1%} |")
        if not market:
            total_mae = fmean(abs(row['predicted_total']-row['actual_total']) for row in rows)
            text += f" {total_mae:.2f} |"
        lines.append(text)
    if 'ila' in indexes:
        covered = [i for i in common if indexes['ila'][i].get('injury_report_at')]
        count = len(covered)
        lines.extend(['', f'ILA had timestamped injury reports on {count} of {len(common)} shared appearances.'])
        if covered and 'ptr' in indexes:
            lines.extend(['', 'On those appearances with a pregame report, the two rotation methods scored as follows.',
                          '', '| Method | Games | Appearances | Brier | Log loss | MAE |',
                          '|---|---:|---:|---:|---:|---:|'])
            for key in ('ptr', 'ila'):
                sub = score([indexes[key][i] for i in covered], line)
                games = len({i[1] for i in covered})
                lines.append(f"| {key.upper()} | {games} | {count} | {sub['brier']:.4f} | "
                             f"{sub['log_loss']:.3f} | {sub['mae']:.2f} |")
    return lines


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=Path('tmp/mkt-audit'))
    parser.add_argument('--as-of', help='Maximum date of games evaluated, as an ISO timestamp with timezone')
    parser.add_argument('--verify-only', action='store_true')
    args = parser.parse_args()
    root = args.root
    root.mkdir(parents=True, exist_ok=True)
    stamp = root/'as-of.txt'
    as_of = pd.Timestamp(args.as_of or (stamp.read_text().strip() if stamp.exists() else datetime.now(timezone.utc)))
    check(as_of.tzinfo is not None, 'Use a timestamp with timezone')
    if stamp.exists():
        check(pd.Timestamp(stamp.read_text().strip()) == as_of, 'Use a new root to change the evaluation date')
    else:
        stamp.write_text(as_of.isoformat(), encoding='utf8')
    service = BacktestingService(root=root/'work', publish_latest=False, now=lambda:as_of)
    lines = ['# Forecast accuracy by method', '',
             f'This replay uses saved regular-season data available locally for games before {as_of.isoformat()}.',
             'The dashboard selects up to 240 games for each game method. Player methods use 60 games for points '
             'and passing yards and 24 for the other targets. Player rows count eligible appearances. '
             'The player thresholds are fixed test lines. They are independent of any posted odds.', '',
             'Scored and skipped counts cover each method’s full sample. All other columns use the intersection '
             'of games or player appearances across the methods in each table. A probability of at least 50% '
             'predicts the home win or the Over. Ties and pushes count only for point and interval errors.', '',
             'Lower Brier scores and log loss are better. Mean p and Observed compare average event probability '
             'with the actual event rate. MAE is mean absolute error in the target units. Positive bias means '
             'overprediction. Game errors and 80% interval coverage use home margin. Total MAE uses combined points. '
             'The intended coverage is 80%, with discrete outcomes sometimes making the interval wider.', '']
    with patch('requests.sessions.Session.request', side_effect=AssertionError('Offline audit only')):
        for sport in SPORTS:
            lines.extend(cohort(service, root, sport, 'game-outcome', 240, None, None, as_of, args.verify_only))
            lines.append('')
        for sport in SPORTS:
            targets = PLAYER_TARGETS['NBA' if sport=='NBA' else 'football']
            for (market, line), limit in zip(targets, (60, 24, 24), strict=True):
                lines.extend(cohort(service, root, sport, 'player-stats', limit, market, line, as_of, args.verify_only))
                lines.append('')
    report = root/'accuracy.md'
    report.write_text('\n'.join(lines), encoding='utf8')
    print('Verified all cohorts and saved', report)


if __name__ == '__main__':
    main()

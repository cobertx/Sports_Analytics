"""Benchmark backtesting on saved inputs with HTTP disabled.

Example: python scripts/benchmark_backtesting.py --sport NFL --model ppp --games 20
Default mode compares game replay with and without run-local caching.
Use --full-run to time input loading, predictions, scoring and temporary
report exports together. Dashboard rendering and worker startup are excluded.
Use --sport NBA --performance-summary to measure the six-method rerun
controller, worker startup, checkpoints and exports, then time chart building.
"""
import argparse
from functools import partial
from hashlib import sha256
import json
from pathlib import Path
from statistics import median
import sys
from tempfile import TemporaryDirectory
from time import perf_counter, sleep
from types import SimpleNamespace
from unittest.mock import patch

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from sports_analytics.backtesting_service import BacktestingService, eligible_pairs, game_model, valid_report_page


def performance_summary(args, now):
    """Run the dashboard controller with fresh reports and saved sources only."""
    from app.sections.backtesting.performance_summary import PerformanceSummaries, settings
    from sports_analytics.service import DataService
    context = dict(sport='NBA', group='game-outcome')
    request = settings(context, 'margin', '__all__', args.games)
    durations, reference = [], None
    for trial in range(1, args.repeat + 1):
        with TemporaryDirectory() as directory:
            service = BacktestingService(directory, data=DataService(Path(directory)/'cache.sqlite3'),
                                         isolated=True, now=lambda: now, publish_latest=False)
            # Disable source downloads inside the child processes too.
            service.start = partial(service.start, prepare_history=False)
            manager = PerformanceSummaries(service, watch=False)
            start = perf_counter()
            manifest = manager.ensure(context, request, '__all__', force=True)
            finished = set()
            while True:
                manifest = manager.refresh(context, manifest['id'])
                entries = manifest['entries']
                for key, entry in entries.items():
                    if entry['state'] == 'completed' and key not in finished:
                        finished.add(key)
                        print(f'Trial {trial} {key} finished at {perf_counter()-start:.3f}s', flush=True)
                if not service.active_jobs():
                    manifest = manager.refresh(context, manifest['id'])
                    break
                sleep(.25)
            durations.append(perf_counter()-start)
            failed = {key: entry.get('message', entry['state']) for key, entry in manifest['entries'].items()
                      if entry['state'] != 'completed'}
            if failed:
                raise RuntimeError(f'Summary requires saved inputs for all methods. {failed}')
            render_start = perf_counter()
            manager.presentation(manifest, 'margin', 5)
            print(f'Replay {durations[-1]:.3f}s, presentation {perf_counter()-render_start:.3f}s')
            fields = ('config', 'context', 'coverage', 'records', 'skipped', 'metrics', 'attempted')
            outputs = {key: {field: report[field] for field in fields}
                       for key, report in manager.reports(manifest).items()}
            if not outputs or outputs.keys() != manifest['entries'].keys():
                raise RuntimeError('A completed report could not be read.')
            digest = sha256(json.dumps(outputs, sort_keys=True, allow_nan=False).encode()).hexdigest()
            if reference is not None and reference != digest:
                raise RuntimeError('Performance Summary outputs differ across repetitions.')
            reference = digest
    print(f'Median {median(durations):.3f}s, output SHA-256 {reference}')


def full_run(args, group, now):
    """Use a new report directory each time so no trial can load saved results."""
    durations = []
    reference = None
    for trial in range(1, args.repeat + 1):
        with TemporaryDirectory() as directory:
            service = BacktestingService(directory, now=lambda: now, publish_latest=False)
            start = perf_counter()
            report = service.run(args.sport, group, args.model, market=args.market,
                                 limit=args.games, lookback=args.lookback)
            durations.append(perf_counter() - start)
        # Compare all model outputs while excluding code-dependent run IDs,
        # export paths and wall-clock timestamps.
        outputs = {k: report[k] for k in ('config', 'context', 'coverage', 'records', 'skipped', 'metrics')}
        digest = sha256(json.dumps(outputs, sort_keys=True).encode()).hexdigest()
        if reference is not None and digest != reference:
            raise RuntimeError('Backtest outputs differ across repetitions.')
        reference = digest
        print(f'Trial {trial} took {durations[-1]:.3f}s with {len(report["records"])} evaluated '
              f'and {len(report["skipped"])} skipped', flush=True)
    print(f'Median {median(durations):.3f}s, output SHA-256 {reference}')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--sport', choices=['NBA', 'NFL', 'NCAAF'], default='NFL')
    parser.add_argument('--model', default='ppp')
    parser.add_argument('--games', type=int, default=10)
    parser.add_argument('--lookback', type=int)
    parser.add_argument('--full-run', action='store_true', help='Include data preparation, scoring and temporary exports.')
    parser.add_argument('--performance-summary', action='store_true', help='Run all NBA game methods with isolated workers.')
    parser.add_argument('--as-of', help='Fixed timezone-aware evaluation time for reproducible saved-data runs.')
    parser.add_argument('--market', help='Player statistic for a full run, e.g. player_points.')
    parser.add_argument('--repeat', type=int, default=1, help='Number of full runs with independent report directories.')
    args = parser.parse_args()
    if args.games < 1 or (args.lookback is not None and args.lookback < 2):
        parser.error('Games must be positive and lookback must be at least 2.')
    group = 'player-stats' if args.market else 'game-outcome'
    if not valid_report_page(args.sport, group, args.model):
        parser.error('Choose a model for this sport and provide --market for player models.')
    if args.performance_summary and (args.sport != 'NBA' or args.market or args.lookback or args.full_run):
        parser.error('Use --performance-summary with --sport NBA and the default game settings.')
    if args.repeat < 1 or (not (args.full_run or args.performance_summary) and (args.market or args.repeat != 1)):
        parser.error('Use a full run or a Performance Summary for repetitions. Repeat must be positive.')
    now = pd.Timestamp(args.as_of) if args.as_of else pd.Timestamp.now(tz='UTC')
    if now.tzinfo is None:
        parser.error('--as-of must include a timezone.')
    now = now.tz_convert('UTC')
    with patch('requests.sessions.Session.request', side_effect=RuntimeError('Benchmark is offline')):
        if args.performance_summary:
            return performance_summary(args, now)
        if args.full_run:
            return full_run(args, group, now)
        service = BacktestingService(publish_latest=False)
        frame, dataset = service.game_inputs(args.sport, args.model)
        frame = frame[frame.season_type.eq('regular')]
        games = eligible_pairs(frame, '__all__', pd.Timestamp('1900-01-01', tz='UTC'), now, now, limit=args.games)
        if not games: parser.error('No saved regular-season game pairs are available.')
        results, timings = [], []
        for label, replay in [('Uncached', BacktestingService._games.__wrapped__),
                              ('Run-local cache', BacktestingService._games)]:
            result = dict(context=dict(sport=args.sport, lookback=args.lookback), records=[], skipped=[])
            model = game_model(args.sport, args.model)
            if label == 'Uncached':
                model = SimpleNamespace(predict=model.predict)
            start = perf_counter()
            replay(service, result, model, frame, dataset, games)
            timings.append(perf_counter()-start); results.append(result)
            print(f'{label}: {timings[-1]:.3f}s; {len(result["records"])} evaluated, {len(result["skipped"])} skipped', flush=True)
        if results[0] != results[1]: raise RuntimeError('Replay results differ.')
        if not results[0]['records']: raise RuntimeError('No predictions were evaluated; choose a different saved cohort.')
        print(f'Identical results. Reuse speedup: {timings[0]/timings[1]:.2f}x')


if __name__ == '__main__': main()

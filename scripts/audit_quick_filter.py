"""Score archived NBA Quick Filtering selections against local regular-season boxes.

Use --season YEAR (season start) and optional Quick Filtering percentages.
Only saved pregame selections can be scored. No downloads or new predictions.
"""
import argparse
from datetime import date
from pathlib import Path
import sys

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from models.selection_calibration import replay
from sports_analytics.nba_quick_audit import calibration_sample, load, replay_adjustment, replay_forecasts, select
from sports_analytics.nba_quick_probability import REFERENCE


def calibration_report(graded, day=None, csv=None):
    """Score the original and corrected estimates on exactly the same lines."""
    if graded.empty:
        print('No saved scans.')
        return
    sample = calibration_sample(replay_forecasts(graded), before=pd.Timestamp.now(tz='UTC'))
    results = []
    for _, part in sample.groupby(['family', 'methods']):
        scored = replay(part, simulate_filter=True)
        if day:
            scored = scored[scored.start.dt.tz_convert('America/New_York').dt.date.eq(day)]
        if not scored.empty:
            results.append(scored)
    if not results:
        print('No settled reference selections.')
        return
    records = pd.concat(results, ignore_index=True)
    records['changed'] = records.calibrated.ne(records.probability)
    records['retained'] = ((records.calibrated - REFERENCE['probability'] > 1e-12) &
                           (records.calibrated - records.implied - REFERENCE['edge'] > 1e-12))
    for name, column in [('raw', 'probability'), ('filter', 'calibrated'), ('quote', 'implied')]:
        p = records[column].clip(1e-9, 1-1e-9)
        records[name+'_brier'] = (records[column]-records.won)**2
        records[name+'_log'] = -np.where(records.won, np.log(p), np.log1p(-p))
    if csv:
        records.to_csv(csv, index=False)
    print('Original probabilities > 75% with edge > 1 pp. Equal game weights within each family and method set.')
    print('Each correction uses only finals published before its quote. Includes lines subsequently removed.')
    keys = ['family', 'methods']
    metrics = ['probability', 'calibrated', 'won', 'implied', 'raw_brier', 'filter_brier',
               'quote_brier', 'raw_log', 'filter_log', 'quote_log']
    for label, frame in [('All reference lines', records), ('Adjusted lines', records[records.changed]),
                         ('Adjusted lines still qualifying', records[records.changed & records.retained])]:
        print(label)
        if frame.empty:
            print('None')
            continue
        games = frame.groupby(keys + ['game'])[metrics].mean()
        print(games.groupby(keys).mean().assign(games=games.groupby(keys).size(),
              lines=frame.groupby(keys).size()).round(4).to_string())
    print('Individual raw methods on the same saved selections, weighted equally by game')
    methods = []
    for (family, method_set), part in records.groupby(keys):
        forecasts = pd.DataFrame(part.forecasts.tolist(), index=part.index)
        for method, p in forecasts.items():
            frame = part.assign(estimate=p, loss=(p-part.won)**2)
            games = frame.groupby('game')[['estimate', 'won', 'loss']].mean()
            methods.append(dict(family=family, panel=method_set, method=method, games=len(games),
                                estimate=games.estimate.mean(), hit_rate=games.won.mean(), brier=games.loss.mean()))
    if methods:
        print(pd.DataFrame(methods).round(4).to_string(index=False))
    sides = records[records.side.isin(['Yes', 'No', 'Over', 'Under'])]
    if not sides.empty:
        print('Original selections by direction, equal weights within each side')
        by_side = keys + ['side']
        games = sides.groupby(by_side + ['game'])[metrics].mean()
        print(games.groupby(by_side).mean().assign(games=games.groupby(by_side).size(),
              lines=sides.groupby(by_side).size()).round(4).to_string())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--season', type=int, required=True)
    parser.add_argument('--provider', choices=('FanDuel', 'DraftKings', 'BetMGM', 'Kalshi', 'Polymarket'),
                        default='FanDuel', help='Include standalone and Market Summary selections for this source')
    parser.add_argument('--cache', type=Path, default=ROOT / 'data/cache')
    parser.add_argument('--probability', type=float, help='Strict minimum probability in percent')
    parser.add_argument('--edge', type=float, help='Strict minimum edge in percentage points')
    parser.add_argument('--date', type=date.fromisoformat, help='Eastern game date YYYY-MM-DD')
    parser.add_argument('--csv', type=Path, help='Save the settled selections as CSV')
    replay = parser.add_mutually_exclusive_group()
    replay.add_argument('--adjust', action='store_true', help='Replay the legacy FanDuel midpoint rule')
    replay.add_argument('--forecast', action='store_true', help='Use original estimates, including calibration exclusions')
    replay.add_argument('--calibration', action='store_true', help='Walk forward using the fixed high-confidence reference sample')
    args = parser.parse_args()
    if args.probability is not None and not 0 <= args.probability <= 100:
        parser.error('Probability must be between 0 and 100.')
    if args.edge is not None and not -100 <= args.edge <= 100:
        parser.error('Edge must be between -100 and 100.')
    if args.adjust and args.provider != 'FanDuel':
        parser.error('The NBA midpoint adjustment applies only to FanDuel.')
    cache = args.cache.resolve()
    if args.calibration and (args.provider not in {'FanDuel','Kalshi'} or
                             args.probability is not None or args.edge is not None):
        parser.error('Calibration uses fixed FanDuel or Kalshi thresholds. Omit --probability and --edge.')
    history = load(cache/'filtered_results.sqlite3', cache/'sports.sqlite3', args.season, provider=args.provider,
                   include_screened=args.calibration or args.forecast)
    if args.calibration:
        return calibration_report(history[0], args.date, args.csv)
    if args.adjust:
        history = replay_adjustment(history[0]), history[1]
        print('Replaying the legacy midpoint on saved selections only. Missing quotes cannot be reconstructed.')
    elif args.forecast:
        history = replay_forecasts(history[0]), history[1]
        print('Using original forecasts on saved selections only. Missing quotes cannot be reconstructed.')
    records, counts = select(*history, day=args.date,
                             probability=None if args.probability is None else args.probability/100,
                             edge=None if args.edge is None else args.edge/100)
    if args.csv:
        records.to_csv(args.csv, index=False)
    print(dict(counts))
    if records.empty:
        print('No settled selections matched.')
        return
    print(f"{len(records)} selections in {records.game.nunique()} games. "
          "Related lines from the same game are correlated.")
    # Many alternate lines can settle together. Show the sensitivity to giving
    # each game the same weight within its category before pooling all lines.
    metrics = ['won', 'probability', 'implied', 'brier', 'implied_brier']
    per_game = records.groupby(['category', 'game'])[metrics].mean()
    print('Equal weight per game within each category')
    print(per_game.groupby(level='category').mean().rename(
        columns={'won': 'hit_rate', 'probability': 'mean_estimate'}).round(4).to_string())
    print('Equal weight per selection')
    # Keep missing/single-method estimates out of the disagreement comparison.
    records['method_gap'] = pd.cut(records.gap, [-1, .10, 2], right=False, labels=['<10 pp', '>=10 pp'])
    records['period'] = records.start.dt.tz_convert('America/New_York').dt.strftime('%Y-%m')
    groups = ['category', 'market', ['category', 'method_gap'], ['period', 'category', 'method_gap']]
    if args.date:
        groups = [['matchup', 'category'], 'market']
    for grouping in groups:
        print(records.groupby(grouping, observed=True).agg(
            lines=('won', 'size'), games=('game', 'nunique'), wins=('won', 'sum'),
            hit_rate=('won', 'mean'), mean_estimate=('probability', 'mean'), brier=('brier', 'mean'),
            implied=('implied', 'mean'), implied_brier=('implied_brier', 'mean')
        ).round(4).to_string())


if __name__ == '__main__':
    main()

"""Score archived NBA FanDuel selections against local regular-season boxes.

Use --season YEAR (season start) and optional Quick Filtering percentages.
Only saved pregame selections can be scored. No downloads or new predictions.
"""
import argparse
from datetime import date
from pathlib import Path
import sys

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from sports_analytics.nba_quick_audit import load, replay_adjustment, select


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--season', type=int, required=True)
    parser.add_argument('--cache', type=Path, default=ROOT / 'data/cache')
    parser.add_argument('--probability', type=float, help='Strict minimum probability in percent')
    parser.add_argument('--edge', type=float, help='Strict minimum edge in percentage points')
    parser.add_argument('--date', type=date.fromisoformat, help='Eastern game date YYYY-MM-DD')
    parser.add_argument('--csv', type=Path, help='Save the settled selections as CSV')
    parser.add_argument('--adjust', action='store_true',
                        help='Replay the NBA price adjustment on older saved lines before applying thresholds')
    args = parser.parse_args()
    if args.probability is not None and not 0 <= args.probability <= 100:
        parser.error('Probability must be between 0 and 100.')
    if args.edge is not None and not -100 <= args.edge <= 100:
        parser.error('Edge must be between -100 and 100.')
    cache = args.cache.resolve()
    history = load(cache/'filtered_results.sqlite3', cache/'sports.sqlite3', args.season)
    if args.adjust:
        history = replay_adjustment(history[0]), history[1]
        print('Replaying the current adjustment on saved selections only. Missing quotes cannot be reconstructed.')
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

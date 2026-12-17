"""Score archived NBA FanDuel quick selections against local regular-season boxes.

Run with --season YEAR (the season start year). No downloads, new predictions,
or report writes. This only measures selections that passed the user's filters.
"""
import argparse
from collections import Counter, defaultdict
from contextlib import closing
import json
import math
from pathlib import Path
import re
import sqlite3
import sys

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from models.Player_Stats.Weighted_Historical_Performance.historical_data import identity_name
from models.season_weights import POLICY_VERSION
from sports_analytics.data import Query
from sports_analytics.service import DataService


STATS = {'Points': 'pts', 'Rebounds': 'reb', 'Assists': 'ast', 'Threes': 'fg3m'}


def settle(match, teams, players):
    """Only score unambiguous half-point game lines and N+ player milestones."""
    text = match['selection']
    if match['market'] == 'Alternate points total':
        parsed = re.fullmatch(r'(Under|Over) (\d+\.5) Points', text)
        if parsed:
            return (sum(teams.values()) > float(parsed[2])) == (parsed[1] == 'Over')
    elif match['market'] == 'Alternate spreads':
        parsed = re.fullmatch(r'(.+) ([+-]\d+\.5)', text)
        if parsed and parsed[1] in teams:
            return 2 * teams[parsed[1]] + float(parsed[2]) > sum(teams.values())
    elif match['category'] == 'Player Props':
        parsed = re.fullmatch(r'(.+) (\d+)\+ (.+)', text)
        if not parsed or match.get('direction', 'Over') != 'Over':
            return None
        rows = players.get(identity_name(parsed[1]), [])
        fields = [STATS.get(name) for name in parsed[3].split(' + ')]
        if len(rows) != 1 or None in fields:
            return None
        minutes = rows[0].get('min')
        if pd.isna(minutes) or not minutes > 0:
            return None
        stats = [rows[0].get(field) for field in fields]
        if all(pd.notna(x) and math.isfinite(x) for x in stats):
            return sum(stats) >= int(parsed[2])
    return None


def boxes(db, season, kind):
    key = DataService.key(Query('NBA', season, kind, 'regular'))
    row = db.execute('SELECT payload FROM datasets WHERE key = ?', (key,)).fetchone()
    if row is None:
        raise ValueError(f'No saved NBA {kind} boxes for {season}.')
    frame = DataService._decode(row[0])
    return {str(key).removeprefix('espn:'): group for key, group in frame.groupby('game_id')}


def score(runs, teams, players):
    seen = set()
    counts = Counter()
    records = []
    for run in runs:
        game = run['game_id']
        if run.get('weighting_policy') != POLICY_VERSION or game not in teams:
            continue
        frame = teams[game]
        if len(frame) != 2 or frame.pts.isna().any() or frame.event_date.isna().any():
            continue
        start = min(pd.Timestamp(run['start']), frame.event_date.min())
        if not pd.Timestamp(run.get('quote_time')) <= pd.Timestamp(run['saved_at']) < start:
            continue
        scores = dict(zip(frame.entity_name, frame.pts))
        if len(scores) != 2 or set(run['matchup'].split(' at ')) != set(scores):
            continue
        roster = defaultdict(list)
        if game in players:
            for row in players[game].to_dict('records'):
                roster[identity_name(row['entity_name'])].append(row)
        counts['eligible_runs'] += 1
        for match in run['matches']:
            key = (game, match['market'], match['selection'])
            if key in seen:
                counts['repeat'] += 1
                continue
            seen.add(key)
            won = settle(match, scores, roster)
            if won is None:
                counts['unresolved'] += 1
                continue
            probability = match['probability']
            estimates = [item['probability'] for item in match.get('estimates', [])]
            gap = max(estimates) - min(estimates) if len(estimates) > 1 else None
            records.append(dict(game=game, start=start, category=match['category'], market=match['market'],
                                won=int(won), probability=probability, gap=gap, brier=(probability-won)**2))
    return pd.DataFrame(records), counts


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--season', type=int, required=True)
    parser.add_argument('--cache', type=Path, default=ROOT / 'data/cache')
    args = parser.parse_args()
    cache = args.cache.resolve()
    with closing(sqlite3.connect((cache/'filtered_results.sqlite3').as_uri()+'?mode=ro', uri=True)) as db:
        runs = [json.loads(row[0]) for row in db.execute("""
            SELECT payload FROM quick_runs
            WHERE provider='FanDuel' AND sport='NBA' AND completed<starts
            ORDER BY completed, rowid""")]
    with closing(sqlite3.connect((cache/'sports.sqlite3').as_uri()+'?mode=ro', uri=True)) as db:
        records, counts = score(runs, boxes(db, args.season, 'team'), boxes(db, args.season, 'player'))
    print(dict(counts))
    if records.empty:
        print('No settled selections for this season.')
        return
    print(f"{len(records)} selections in {records.game.nunique()} games. "
          "Related lines from the same game are correlated.")
    # Many alternate lines can settle together. Show the sensitivity to giving
    # each game the same weight within its category before pooling all lines.
    metrics = ['won', 'probability', 'brier']
    per_game = records.groupby(['category', 'game'])[metrics].mean()
    print('Equal weight per game within each category')
    print(per_game.groupby(level='category').mean().rename(
        columns={'won': 'hit_rate', 'probability': 'mean_lowest'}).round(4).to_string())
    print('Equal weight per selection')
    # Keep missing/single-method estimates out of the disagreement comparison.
    records['method_gap'] = pd.cut(records.gap, [-1, .10, 2], right=False, labels=['<10 pp', '>=10 pp'])
    records['period'] = records.start.dt.strftime('%Y-%m')
    for grouping in ['category', 'market', ['category', 'method_gap'], ['period', 'category', 'method_gap']]:
        print(records.groupby(grouping, observed=True).agg(
            lines=('won', 'size'), games=('game', 'nunique'), wins=('won', 'sum'),
            hit_rate=('won', 'mean'), mean_lowest=('probability', 'mean'), brier=('brier', 'mean')
        ).round(4).to_string())


if __name__ == '__main__':
    main()

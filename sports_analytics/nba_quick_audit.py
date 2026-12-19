"""Read-only calibration checks for archived NBA FanDuel selections."""
from collections import Counter, defaultdict
from contextlib import closing
from functools import lru_cache
import json
import math
import re
import sqlite3

import pandas as pd

from models.Player_Stats.Weighted_Historical_Performance.historical_data import identity_name
from models.season_weights import POLICY_VERSION
from sports_analytics.data import Query
from sports_analytics.service import DataService
from sports_analytics import nba_quick_probability


STATS = {'Points': 'pts', 'Rebounds': 'reb', 'Assists': 'ast', 'Threes': 'fg3m',
         'Steals': 'stl', 'Blocks': 'blk', 'Turnovers': 'tov'}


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
        if pd.isna(minutes) or not math.isfinite(minutes) or minutes <= 0:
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


def grade(runs, teams, players):
    """Keep every pregame occurrence. Thresholds must be applied before deduplication."""
    counts = Counter()
    games = {}
    records = []
    for run in runs:
        game = run['game_id']
        if run.get('weighting_policy') != POLICY_VERSION or game not in teams:
            continue
        if game not in games:
            frame = teams[game]
            if len(frame) != 2 or frame.pts.isna().any() or frame.event_date.isna().any():
                continue
            scores = dict(zip(frame.entity_name, frame.pts))
            if len(scores) != 2 or len(set(scores.values())) != 2:
                continue
            roster = defaultdict(list)
            if game in players:
                for row in players[game].to_dict('records'):
                    roster[identity_name(row['entity_name'])].append(row)
            published = frame.available_at.max(skipna=False) if 'available_at' in frame else pd.NaT
            games[game] = frame.event_date.min(), scores, roster, published
        tip, scores, roster, published = games[game]
        start = min(pd.Timestamp(run['start']), tip)
        if not pd.Timestamp(run.get('quote_time')) <= pd.Timestamp(run['saved_at']) < start:
            continue
        if set(run['matchup'].split(' at ')) != set(scores):
            continue
        counts['eligible_runs'] += 1
        for match in run['matches']:
            won = settle(match, scores, roster)
            probability = match['probability']
            estimates = match.get('estimates', [])
            values = [item['probability'] for item in estimates]
            gap = max(values) - min(values) if len(values) > 1 else None
            implied = match.get('implied')
            available = published
            if match['category'] == 'Player Props':
                name = identity_name(re.split(r' \d+\+ ', match['selection'])[0])
                player = roster.get(name, [])
                observed = player[0].get('available_at') if len(player) == 1 else None
                available = max(published, observed) if pd.notna(published) and pd.notna(observed) else pd.NaT
            records.append(dict(game=game, start=start, available=available, matchup=run['matchup'],
                                category=match['category'], market=match['market'], selection=match['selection'],
                                methods=', '.join(sorted(item.get('method', '') for item in estimates)),
                                probability=probability, implied=implied, edge=match.get('edge'), gap=gap,
                                policy=match.get('probability_policy', 'original'),
                                won=int(won) if won is not None else None))
    return pd.DataFrame(records), counts


def select(graded, counts, *, probability=None, edge=None, before=None, day=None, methods=None,
           separate_methods=False):
    """Select the first qualifying report per game and line, in archive order."""
    rows = graded
    counts = counts.copy()
    if rows.empty:
        return rows, counts
    if before is not None:
        rows = rows[rows.start.lt(before) & pd.to_datetime(rows.available, utc=True).lt(before)]
    if day is not None:
        rows = rows[rows.start.dt.tz_convert('America/New_York').dt.date.eq(day)]
    if methods is not None:
        rows = rows[rows.methods.isin(methods)]
    for key, threshold in [('probability', probability), ('edge', edge)]:
        if threshold is not None:
            values = pd.to_numeric(rows[key], errors='coerce')
            rows = rows[values.gt(threshold) & values.sub(threshold).gt(1e-12)]
    identity = ['game', 'market', 'selection']
    if separate_methods:
        identity.append('methods')
    unique = rows.drop_duplicates(identity)
    if len(unique) < len(rows):
        counts['repeat'] = len(rows) - len(unique)
    settled = unique.dropna(subset=['won']).copy()
    if len(settled) < len(unique):
        counts['unresolved'] = len(unique) - len(settled)
    settled['won'] = settled.won.astype(int)
    settled['brier'] = (settled.probability - settled.won)**2
    settled['implied_brier'] = (pd.to_numeric(settled.implied, errors='coerce') - settled.won)**2
    return settled, counts


def score(runs, teams, players, **filters):
    return select(*grade(runs, teams, players), **filters)


def read_only(path):
    return closing(sqlite3.connect(path.resolve().as_uri()+'?mode=ro', uri=True, timeout=1))


def load(reports, history, season, last_row=None):
    with read_only(reports) as db:
        runs = [json.loads(row[0]) for row in db.execute("""
            SELECT payload FROM quick_runs
            WHERE provider='FanDuel' AND sport='NBA' AND completed<starts
              AND (? IS NULL OR rowid<=?)
            ORDER BY completed, rowid""", (last_row, last_row))]
    with read_only(history) as db:
        return grade(runs, boxes(db, season, 'team'), boxes(db, season, 'player'))


def replay_adjustment(graded):
    """Reprice previously saved eligible lines once, never change original reports."""
    if graded.empty:
        return graded
    rows = graded.copy()
    implied = pd.to_numeric(rows.implied, errors='coerce')
    eligible = rows.policy.eq('original') & rows.won.notna() & implied.between(0, 1)
    positive = eligible & rows.probability.gt(implied)
    rows.loc[positive, 'probability'] = (rows.loc[positive, 'probability'] + implied[positive])/2
    rows.loc[eligible, 'edge'] = rows.loc[eligible, 'probability'] - implied[eligible]
    rows.loc[eligible, 'policy'] = nba_quick_probability.POLICY
    return rows


@lru_cache(maxsize=3)
def _cached(reports, history, season, last_row, revision, policy):
    # Reports are append-only. A new upcoming scan cannot change past outcomes.
    graded, counts = load(reports, history, season, last_row)
    if not graded.empty:
        if policy == nba_quick_probability.POLICY:
            graded = replay_adjustment(graded)
        groups = graded.market.replace({'Alternate spreads':'Spreads', 'Alternate points total':'Totals'})
        graded['group'] = groups.mask(graded.category.eq('Player Props'), 'Player props')
    return graded, counts


def probability_band(probability):
    """Lower endpoint in percentage points. The last band includes 100%."""
    return min(95, 5 * math.floor(20 * probability))


def comparable_band(item, history):
    """Use only the line's own methods, market family and probability range."""
    if not history or not item.get('estimates'):
        return None
    key = item['row']['market_key']
    group = 'Player props' if key.startswith('player_') else {
        'alternate_totals':'Totals', 'alternate_spreads':'Spreads'}.get(key)
    methods = ', '.join(sorted(e['method'] for e in item['estimates']))
    lower = probability_band(item['probability'])
    for entry in history:
        if entry['group'] == group and entry.get('methods') == methods:
            return entry['bands'].get(lower)
    return None


def _bands(part):
    # Count alternate lines together within a game. A large ladder contributes
    # one game average, with counts retained to show how much data supports it.
    buckets = defaultdict(lambda: defaultdict(list))
    for game, probability, won in zip(part.game, part.probability, part.won):
        buckets[probability_band(probability)][game].append(won)
    return {lower: dict(lower=lower, games=len(games), lines=sum(map(len, games.values())),
                        per_game=math.fsum(sum(vals)/len(vals) for vals in games.values())/len(games))
            for lower, games in buckets.items()}


def prior_results(reports, history, cutoff, criteria, methods, *, policy=None):
    """Previous estimates for the same method set and market family, known at cutoff."""
    if not reports.is_file() or not history.is_file():
        return []
    before = pd.Timestamp(cutoff)
    with read_only(reports) as db:
        last = db.execute("""SELECT max(rowid) FROM quick_runs WHERE sport='NBA'
            AND provider='FanDuel' AND completed<starts AND starts<?""", (before.timestamp(),)).fetchone()[0]
    if last is None:
        return []
    season = before.year - int(before.month < 10)
    revision = DataService(history).cache_revision()
    graded, counts = _cached(reports, history, season, last, revision, policy)
    if graded.empty:
        return []
    # Match a method set only within its own market family. Apply the cutoff,
    # thresholds and first-observation rule once across all selected families.
    applicable = [choice in methods.get(group, ()) for group, choice in zip(graded.group, graded.methods)]
    settled, _ = select(graded.loc[applicable], counts, before=before, separate_methods=True, **criteria)
    result = []
    for (name, method_set), part in settled.groupby(['group', 'methods']):
        result.append(dict(group=name, methods=method_set, bands=_bands(part),
                           games=part.game.nunique(), lines=len(part), hits=int(part.won.sum()),
                           estimate=part.probability.mean(), per_game=part.groupby('game').won.mean().mean()))
    return result

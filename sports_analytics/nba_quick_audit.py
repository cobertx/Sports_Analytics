"""Read-only calibration checks for archived NBA selections, isolated by source."""
from collections import Counter, defaultdict
from contextlib import closing
from functools import lru_cache
import json
import math
import re
import sqlite3

import pandas as pd

from models.Player_Stats.Weighted_Historical_Performance.historical_data import identity_name
from models.Player_Stats.Weighted_Historical_Performance.markets import stat_spec
from models.season_weights import POLICY_VERSION
from sports_analytics.data import Query
from sports_analytics.service import DataService
from sports_analytics import nba_quick_probability


STATS = {'Points': 'pts', 'Rebounds': 'reb', 'Assists': 'ast', 'Threes': 'fg3m',
         'Steals': 'stl', 'Blocks': 'blk', 'Turnovers': 'tov'}


def market_group(target):
    key = target.get('market_key', '')
    if key.startswith('player_'):
        return 'Player props'
    return {'alternate_totals':'Totals', 'alternate_spreads':'Spreads', 'team_totals':'Team totals'}.get(key)


def report_group(match, target):
    """Recognize older book labels when the normalized target wasn't saved."""
    if target:
        return market_group(target)
    if match['category'] == 'Player Props':
        return 'Player props'
    return {'Alternate spreads': 'Spreads', 'Alternate points total': 'Totals'}.get(match['market'])


def team_name(name):
    from app.sections.exchanges.kalshi_view import team_identity
    return team_identity(name,'NBA')['name']


def settle_target(target, teams, players):
    """Settle the same normalized full-game event used by the pricing adapter."""
    key, line, subject = (target.get(field) for field in ('market_key','line','subject'))
    if not isinstance(line,(int,float)) or not math.isfinite(line) or not subject:
        return None
    direction = target.get('selection')
    if key == 'alternate_totals':
        observed = sum(teams.values())
    elif key in {'alternate_spreads','team_totals'}:
        name = team_name(subject)
        if name not in teams:
            return None
        observed = teams[name]
        if key == 'alternate_spreads':
            observed = 2 * observed - sum(teams.values())
            line, direction = -line, 'Over'
    elif key and key.startswith('player_'):
        rows = players.get(identity_name(subject), [])
        spec = stat_spec('NBA', key)
        if not spec or len(rows) != 1:
            return None
        minutes = rows[0].get('min')
        values = [rows[0].get(field) for field in spec.fields]
        if (pd.isna(minutes) or not math.isfinite(minutes) or minutes <= 0 or
                not all(pd.notna(x) and math.isfinite(x) for x in values)):
            return None
        observed = sum(values)
    else:
        return None
    # Binary thresholds have already been converted to half steps by the adapter.
    # Leave sportsbook pushes and any unresolved equality out of the denominator.
    if direction not in {'Over','Under'} or observed == line:
        return None
    won = observed > line if direction == 'Over' else observed < line
    return bool(won) != bool(target.get('opposite'))


def archived_kalshi_target(match, teams):
    """Older scans saved full contract titles and explicit Yes/No sides, but no normalized event."""
    side=match.get('direction')
    if side not in {'Yes','No'}:
        return None
    text,separator,subtitle=match['selection'].partition(' — ')
    market=match['market'].rsplit(': ',1)[-1]
    def target(key,subject,line):
        return dict(market_key=key,subject=subject,line=line,selection='Over',opposite=side=='No')
    if match['category']=='Player Props' and market in STATS:
        parsed=re.fullmatch(r'([^:]+): ([1-9]\d*)\+ '+re.escape(market.lower()),text)
        if parsed and (not separator or subtitle==f'{parsed[1]}: {parsed[2]}+'):
            return target('player_'+market.lower(),parsed[1],int(parsed[2])-.5)
    if match['category']!='Game Lines':
        return None
    if market=='Total Points':
        parsed=re.fullmatch(r'Full Game: Over (\d+\.5) points scored',text)
        if parsed and (not separator or subtitle==f'Over {parsed[1]} points'):
            return target('alternate_totals','Over',float(parsed[1]))
    if market in {'Spread','Team Total'}:
        spread=market=='Spread'
        parsed=re.fullmatch(r'(.+) wins by over (\d+\.5) points' if spread else
                            r'(.+) over (\d+\.5) points scored',text)
        if parsed and (not separator or subtitle==text):
            names=[name for name in teams if name==parsed[1] or name.startswith(parsed[1]+' ')]
            if len(names)==1:
                return target('alternate_spreads' if spread else 'team_totals',names[0],
                              float(parsed[2])*(-1 if spread else 1))
    return None


def settle(match, teams, players):
    """Support older reports with unambiguous FanDuel labels as well."""
    if match.get('target'):
        return settle_target(match['target'], teams, players)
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
    by_matchup = None
    for run in runs:
        game = run['game_id']
        if run.get('weighting_policy') != POLICY_VERSION:
            continue
        names = frozenset(team_name(name) for name in run['matchup'].split(' at '))
        if run.get('provider') in {'Kalshi','Polymarket'}:
            # Native exchange IDs are unrelated to the ESPN box-score ID.
            if by_matchup is None:
                by_matchup = defaultdict(list)
                for key, box in teams.items():
                    if len(box)==2 and box.entity_name.notna().all():
                        by_matchup[frozenset(team_name(name) for name in box.entity_name)].append((key,box.event_date.min()))
            candidates = [key for key,tip in by_matchup[names] if
                          abs(pd.Timestamp(run['start'])-tip) <= pd.Timedelta(minutes=90)]
            if len(candidates) != 1:
                continue
            game = candidates[0]
        if game not in teams:
            continue
        if game not in games:
            frame = teams[game]
            if len(frame) != 2 or frame.pts.isna().any() or frame.event_date.isna().any():
                continue
            scores = {team_name(name):points for name,points in zip(frame.entity_name, frame.pts)}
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
        if not pd.Timestamp(run['saved_at']) < start:
            continue
        if names != set(scores):
            continue
        matches = [m for m in run['matches'] if
                   pd.Timestamp(m.get('quote_time') or run.get('quote_time')) <= pd.Timestamp(run['saved_at'])]
        if not matches and run['matches']:
            continue
        counts['eligible_runs'] += 1
        for match in matches:
            target = match.get('target') or {}
            if not target and match.get('provider',run.get('provider'))=='Kalshi':
                target = archived_kalshi_target(match, scores) or {}
                won = settle_target(target, scores, roster) if target else None
                if target:
                    # Repeated subtitles are display metadata, not a second contract.
                    match = dict(match, selection=match['selection'].partition(' — ')[0])
            else:
                won = settle(match, scores, roster)
            probability = match['probability']
            estimates = match.get('estimates', [])
            values = [item['probability'] for item in estimates]
            gap = max(values) - min(values) if len(values) > 1 else None
            implied = match.get('implied')
            available = published
            if match['category'] == 'Player Props' or market_group(target)=='Player props':
                name = identity_name(target.get('subject') or re.split(r' \d+\+ ', match['selection'])[0])
                player = roster.get(name, [])
                observed = player[0].get('available_at') if len(player) == 1 else None
                available = max(published, observed) if pd.notna(published) and pd.notna(observed) else pd.NaT
            records.append(dict(game=game, start=start, available=available, matchup=run['matchup'],
                                quote=pd.Timestamp(match.get('quote_time') or run['quote_time']),
                                family=report_group(match, target), side=match.get('direction',''),
                                adjustable=match.get('provider',run.get('provider','FanDuel'))=='FanDuel' and
                                    (not target or nba_quick_probability.supported(target)),
                                category=match['category'], market=match['market'], selection=match['selection'],
                                methods=', '.join(sorted(item.get('method', '') for item in estimates)),
                                forecasts={item['method']: item['probability'] for item in estimates if item.get('method')},
                                probability=probability, implied=implied, edge=match.get('edge'), gap=gap,
                                raw_probability=match.get('raw_probability', min(values, default=None)),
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
    if 'side' in rows:
        identity.append('side')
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


def load(reports, history, season, last_row=None, *, provider='FanDuel', include_screened=False):
    with read_only(reports) as db:
        runs = [json.loads(row[0]) for row in db.execute("""
            SELECT payload FROM quick_runs
            WHERE provider IN (?, 'Market Summary') AND sport='NBA' AND completed<starts
              AND (? IS NULL OR rowid<=?)
            ORDER BY completed, rowid""", (provider, last_row, last_row))]
    for run in runs:
        if include_screened:
            # Keep learning from the full set of raw qualifiers, even after
            # the calibration check starts removing lines from the UI.
            run['matches'].extend(run.get('calibration_excluded', ()))
        if run['provider']=='Market Summary':
            run['matches']=[m for m in run['matches'] if m.get('provider')==provider]
    with read_only(history) as db:
        return grade(runs, boxes(db, season, 'team'), boxes(db, season, 'player'))


def replay_forecasts(graded):
    """Restore saved method minima for historical comparison without editing the archive."""
    if graded.empty:
        return graded
    rows = graded.copy()
    legacy = rows.policy.isin([nba_quick_probability.POLICY, nba_quick_probability.CALIBRATED])
    raw = pd.to_numeric(rows.raw_probability, errors='coerce')
    implied = pd.to_numeric(rows.implied, errors='coerce')
    # A missing forecast cannot be reliably reconstructed from the price.
    valid = raw.between(0, 1) & implied.between(0, 1)
    restore = legacy & valid
    rows.loc[restore, 'probability'] = raw[restore]
    rows.loc[restore, 'edge'] = raw[restore] - implied[restore]
    rows.loc[restore, 'policy'] = 'original'
    return rows.loc[~legacy | valid]


def replay_adjustment(graded):
    """Reprice previously saved eligible lines once, never change original reports."""
    if graded.empty:
        return graded
    rows = graded.copy()
    implied = pd.to_numeric(rows.implied, errors='coerce')
    eligible = rows.policy.eq('original') & rows.won.notna() & implied.between(0, 1)
    if 'adjustable' in rows:
        eligible &= rows.adjustable
    positive = eligible & rows.probability.gt(implied)
    rows.loc[positive, 'probability'] = (rows.loc[positive, 'probability'] + implied[positive])/2
    rows.loc[eligible, 'edge'] = rows.loc[eligible, 'probability'] - implied[eligible]
    rows.loc[eligible, 'policy'] = nba_quick_probability.POLICY
    return rows


@lru_cache(maxsize=8)
def _cached(reports, history, season, last_row, revision, policy, provider):
    # Reports are append-only. A new upcoming scan cannot change past outcomes.
    graded, counts = load(reports, history, season, last_row, provider=provider,
                          include_screened=policy != nba_quick_probability.POLICY)
    if not graded.empty:
        if provider=='FanDuel' and policy == nba_quick_probability.POLICY:
            graded = replay_adjustment(graded)
        else:
            graded = replay_forecasts(graded)
        graded['group'] = graded.family
    return graded, counts


def probability_band(probability):
    """Lower endpoint in percentage points. The last band includes 100%."""
    return min(95, 5 * math.floor(20 * probability))


def comparable_band(item, history):
    """Use only the line's own methods, market family and probability range."""
    if not history or not item.get('estimates'):
        return None
    group = market_group(item.get('target') or item.get('row') or {})
    methods = ', '.join(sorted(e['method'] for e in item['estimates']))
    lower = probability_band(item.get('raw_probability', item['probability'])
                             if item.get('probability_policy') == nba_quick_probability.CALIBRATED
                             else item['probability'])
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


def method_scores(part):
    """Compare methods and quotes on exactly the same observations and weights."""
    values = pd.DataFrame(part.forecasts.tolist(), index=part.index, dtype=float)
    if values.empty or values.isna().any().any():
        return []
    values['Lowest'] = values.min(axis=1)
    price = pd.to_numeric(part.implied, errors='coerce')
    if price.between(0, 1).all():
        values['Quote'] = price
    if not ((values >= 0) & (values <= 1)).all().all():
        return []
    estimates = values.groupby(part.game).mean().mean()
    brier = values.sub(part.won, axis=0).pow(2).groupby(part.game).mean().mean()
    return [dict(method=key, probability=float(estimates[key]), brier=float(brier[key])) for key in values]


def side_scores(part):
    """Separate binary directions for review without fitting to tiny subgroups."""
    if not set(part.side) <= {'Yes', 'No', 'Over', 'Under'} or part.side.nunique() < 2:
        return []
    games = part.groupby(['side', 'game'])[['probability', 'won']].mean()
    return [dict(side=side, games=len(group), probability=float(group.probability.mean()),
                 hit=float(group.won.mean())) for side, group in games.groupby(level='side')]


def prior_results(reports, history, cutoff, criteria, methods, *, policy=None, provider='FanDuel'):
    """Previous estimates for the same method set and market family, known at cutoff."""
    if not reports.is_file() or not history.is_file():
        return []
    before = pd.Timestamp(cutoff)
    with read_only(reports) as db:
        last = db.execute("""SELECT max(rowid) FROM quick_runs WHERE sport='NBA'
            AND provider IN (?, 'Market Summary') AND completed<starts AND starts<?""",
            (provider,before.timestamp())).fetchone()[0]
    if last is None:
        return []
    season = before.year - int(before.month < 10)
    revision = DataService(history).cache_revision()
    graded, counts = _cached(reports, history, season, last, revision, policy, provider)
    if graded.empty:
        return []
    # Match a method set only within its own market family. Apply the cutoff,
    # thresholds and first-observation rule once across all selected families.
    applicable = [choice in methods.get(group, ()) for group, choice in zip(graded.group, graded.methods)]
    eligible = graded.loc[applicable]
    settled, _ = select(eligible, counts, before=before, separate_methods=True, **criteria)
    fits = {}
    if (provider in {'FanDuel', 'Kalshi'} and policy != nba_quick_probability.POLICY
            and nba_quick_probability.in_scope(criteria) and not eligible.empty):
        fits = calibration_fits(eligible, before)
    result = []
    for (name, method_set), part in settled.groupby(['group', 'methods']):
        result.append(dict(group=name, methods=method_set, bands=_bands(part), scores=method_scores(part),
                           sides=side_scores(part),
                           games=part.game.nunique(), lines=len(part), hits=int(part.won.sum()),
                           estimate=part.probability.mean(), per_game=part.groupby('game').won.mean().mean()))
        if (name, method_set) in fits:
            result[-1]['calibration'] = fits.pop((name, method_set))
    # Tighter display cutoffs can leave no band to display. A validated fit
    # from the fixed reference sample should still apply to that panel.
    for (name, method_set), fit in fits.items():
        result.append(dict(group=name, methods=method_set, bands={}, calibration=fit))
    return result


def calibration_sample(graded, before):
    """The reference cohort is fixed even when the user asks for higher cutoffs."""
    published = pd.to_datetime(graded.available, utc=True, errors='coerce')
    valid = published.gt(graded.start) & graded.quote.lt(graded.start)
    price = pd.to_numeric(graded.implied, errors='coerce')
    edge = pd.to_numeric(graded.edge, errors='coerce')
    valid &= graded.probability.between(0, 1) & price.between(0, 1)
    valid &= (graded.probability - price - edge).abs().le(1e-12)
    # Older reports can still supply descriptive history even if their
    # individual estimates cannot be verified. Exclude those from fitting.
    panels = [bool(panel) and ', '.join(sorted(panel)) == methods
              and all(0 <= p <= 1 for p in panel.values())
              and math.isclose(min(panel.values()), raw, abs_tol=1e-12, rel_tol=0)
              for panel, methods, raw in zip(graded.forecasts, graded.methods, graded.probability)]
    valid &= pd.Series(panels, index=graded.index, dtype=bool)
    eligible = graded[valid]
    return select(eligible, Counter(), before=before, separate_methods=True,
                  **nba_quick_probability.REFERENCE)[0]


def calibration_fits(graded, before):
    from models.selection_calibration import validated_fit
    sample = calibration_sample(graded, before)
    fits = {}
    for key, part in sample.groupby(['family', 'methods']):
        fit = validated_fit(part)
        if fit:
            fits[key] = fit
    return fits

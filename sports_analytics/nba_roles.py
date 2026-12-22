"""Pregame eligibility checks shared by the dashboard's NBA player methods."""
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
import re
from statistics import median
from threading import Lock

import pandas as pd

from models.Player_Stats.Weighted_Historical_Performance.historical_data import identity_name, seasons_for
from .availability import OUT, nba_reports, nba_still_out, nba_team_code
from .data import DataSourceError
from .information import timestamp
from .nba_espn import ESPN_API
from .nba_markets import NBA_TEAM_CODES

POSITIONS = ('pg', 'sg', 'sf', 'pf', 'c')
INACTIVE = OUT | {'inactive', 'waived', 'released', 'assigned to g league', 'g league - on assignment'}


def _athletes(rows):
    players = {}
    ids = set()
    for row in rows:
        name = identity_name(row['displayName'])
        if not name or not row['id'] or name in players or row['id'] in ids:
            raise ValueError('Ambiguous roster')
        ids.add(row['id'])
        players[name] = row
    return players


def _parse(data, club, source, now):
    if source.startswith('summary'):
        event = data['header']['competitions'][0]
        if (source != 'summary?event=' + event['id']
                or event['status']['type']['name'] != 'STATUS_FINAL'):
            raise ValueError('Unverified game')
        side, = [side for side in data['boxscore']['players']
                 if nba_team_code(side['team']['abbreviation']) == club]
        starters = _athletes([row['athlete'] for row in side['statistics'][0]['athletes']
                              if row['starter'] is True and row['didNotPlay'] is False])
        if len(starters) != 5:
            raise ValueError('Incomplete starting lineup')
        return set(starters)
    published = timestamp(data.get('timestamp'))
    if (data.get('status') != 'success' or nba_team_code(data['team']['abbreviation']) != club
            or not published or not timedelta() <= now - published <= timedelta(hours=1)):
        raise ValueError('Stale or mismatched roster')
    if source == 'roster':
        rows = _athletes(data['athletes'])
        if len(rows) < 12:
            raise ValueError('Incomplete roster')
        return {name: row['status']['name'].casefold() for name, row in rows.items()}
    positions = data['depthchart'][0]['positions']
    depth = [list(_athletes(positions[pos]['athletes'])) for pos in POSITIONS]
    if any(not group for group in depth):
        raise ValueError('Incomplete depth chart')
    return depth


class RosterStore:
    """One bounded refresh per club per five-minute forecast cache interval."""
    def __init__(self, store):
        self.store = store
        self.cache = {}
        self.locks = {team: Lock() for team in NBA_TEAM_CODES.values()}

    def _fetch(self, club, source):
        try:
            path = source if source.startswith('summary') else f'teams/{club.lower()}/{source}'
            data = self.store.fetch(ESPN_API + path)
            return _parse(data, club, source, self.store.now())
        except (DataSourceError, OSError, KeyError, ValueError, TypeError, IndexError, AttributeError):
            return None

    def _club(self, club, game):
        with self.locks[club]:
            key = int(self.store.now().timestamp() // 300), game
            if self.cache.get(club, (None,))[0] != key:
                sources = ['roster', 'depthcharts']
                if game:
                    sources.append('summary?event=' + game)
                with ThreadPoolExecutor(3) as pool:
                    roster, depth, *lineup = pool.map(lambda source: self._fetch(club, source), sources)
                self.cache[club] = key, dict(roster=roster, depth=depth, starters=lineup[0] if lineup else None,
                                             fetched_at=self.store.now().isoformat())
            return self.cache[club][1]

    def load(self, clubs, history):
        teams = sorted(self.locks.keys() & clubs)
        latest = {}
        if history is not None and not history[1].empty:
            games = history[1].sort_values(['event_date', 'game_id']).drop_duplicates('team', keep='last')
            for row in games.itertuples():
                match = re.fullmatch(r'espn:(\d+)', row.game_id)
                if match and row.team in clubs:
                    latest[row.team] = match[1]
        with ThreadPoolExecutor(2) as pool:
            return dict(zip(teams, pool.map(self._club, teams, map(latest.get, teams))))


def _reserve(depth, name, unavailable):
    """First available at any listed position takes precedence over backup listings."""
    groups = [group for group in depth or [] if name in group]
    return bool(groups) and all(any(other not in unavailable for other in group[:group.index(name)])
                                for group in groups)


def _rotation_reason(minutes, reserve):
    # An appearance-conditioned prop cannot price the risk of missing a game.
    if len(minutes) >= 2 and max(minutes[-2:]) == 0:
        return 'No minutes in the last two complete team games.'
    if len(minutes) == 5 and minutes[-1] == 0 and minutes.count(0) >= 3:
        return 'Missed the latest game and at least three of the last five complete team games.'
    if len(minutes) >= 2 and max(minutes[-2:]) < 10:
        return 'Under 10 minutes in each of the last two complete team games.'
    if reserve and len(minutes) == 5:
        usual = median(minutes[:-1])
        last = minutes[-1]
        if usual - last >= 8 and last <= usual * 2 / 3:
            return (f'ESPN depth chart lists a reserve role. Latest minutes fell to {last:g} '
                    f'from a median of {usual:g} over the prior four team games.')
    return None


def _roles(snapshot, subjects, history, feeds, statuses):
    players, games, ledger = history
    if players.empty:
        return {}
    season = seasons_for('NBA', snapshot['commence_time'])[-1]
    recent = {}
    if not games.empty and not ledger.empty:
        for team in feeds:
            rows = games.loc[games.team.eq(team) & games.season.eq(season)]
            recent[team] = rows.sort_values(['event_date', 'game_id']).tail(5)
    reasons = {}
    for name, rows in players.loc[players['_name'].isin(subjects)].groupby('_name'):
        if rows.entity_id.nunique() != 1:
            continue
        rows = rows.sort_values(['event_date', 'game_id'])
        team = rows.iloc[-1].team
        if team not in feeds:
            continue
        roster, depth = feeds[team]['roster'], feeds[team]['depth']
        if roster and name not in roster:
            reasons[name] = f'Could not verify this player on the current ESPN {team} roster.'
            continue
        if roster and roster[name] in INACTIVE:
            reasons[name] = f'ESPN {team} roster status is {roster[name]}.'
            continue
        window = recent.get(team)
        if window is None or window.empty:
            continue
        # Start at the first appearance of this stint. Do not infer a DNP
        # from an incomplete box, an earlier club or a game before a trade.
        other = rows.loc[rows.team.ne(team)]
        if not other.empty:
            rows = rows.loc[rows.event_date.gt(other.iloc[-1].event_date)]
        rows = rows.loc[rows.season.eq(season)]
        if rows.empty or rows.iloc[-1].event_date > window.iloc[-1].event_date:
            continue
        window = window.loc[window.event_date.ge(rows.iloc[0].event_date)]
        observed = rows.set_index('game_id')['min'].reindex(window.game_id, fill_value=0)
        if observed.isna().any():
            continue
        unavailable = {player for (club, player), status in (statuses or {}).items()
                       if club == team and status in INACTIVE | {'doubtful'}}
        unavailable.update(player for player, status in (roster or {}).items() if status in INACTIVE)
        reserve = _reserve(depth, name, unavailable)
        reason = _rotation_reason(observed.astype(float).tolist(), reserve)
        starters = feeds[team].get('starters')
        if reserve and starters and name in starters and roster and statuses is not None:
            # A temporary starter may lose the spot before the first shorter
            # appearance. Require an active first choice outside the last starting five.
            if any(name in group and group[0] not in starters and roster.get(group[0]) == 'active'
                   and statuses.get((team, group[0]), 'active') in {'active', 'healthy', 'available'}
                   for group in depth):
                reason = 'Started the last game. ESPN now lists a reserve role behind an active teammate who did not start.'
        if reason:
            reasons[name] = reason
    return reasons


def screen(snapshot, result, packet, feeds, history):
    """Filter a private forecast copy. Preserve conditional prices for eligible players."""
    subjects = {identity_name(subject) for subject, _ in result.forecasts}
    statuses = {}
    for row in nba_reports(packet, set(feeds)) if packet else []:
        status = row['status'].casefold()
        if status in OUT and not nba_still_out(row, snapshot['commence_time']):
            continue
        statuses[row['team_code'], identity_name(row['player'])] = status
    reasons = _roles(snapshot, subjects, history, feeds, statuses if packet else None) if history is not None else {}
    for (team, name), status in statuses.items():
        if status in INACTIVE or status == 'doubtful':
            reasons[name] = f'ESPN lists this player as {status} for {team}.'
    withheld = {}
    for key, fitted in list(result.forecasts.items()):
        subject = key[0]
        reason = reasons.get(identity_name(subject))
        play = fitted.diagnostics.get('play_probability')
        if not reason and play is not None and play < .5:
            reason = f'Played in only {play:.0%} of simulated rotations.'
        if reason:
            withheld[subject] = reason
            del result.forecasts[key]
            result.errors[key] = reason + ' Prop withheld. Nonparticipation can void either side.'
    missing = [f'{club} {source}' for club, feed in feeds.items()
               for key, source in [('roster', 'roster'), ('depth', 'depth chart'), ('starters', 'last starting lineup')]
               if feed.get(key) is None]
    if history is None or history[1].empty or history[2].empty:
        missing.append('recent participation')
    if not packet:
        missing.append('injury report')
    return dict(withheld=withheld, missing=missing,
                fetched_at=max((f['fetched_at'] for f in feeds.values()), default=None))

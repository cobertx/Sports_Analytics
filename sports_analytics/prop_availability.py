"""Descriptive teammate availability for historical prop games, using local reports only."""
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from functools import lru_cache
import re

import pandas as pd

from .availability import AvailabilityStore, nba_reports
from .availability_adjustment import club
from .display_time import EASTERN
from .historical_links import normalized_name
from .information import timestamp


@dataclass(frozen=True)
class GameReport:
    retrieved: datetime | None = None
    out: tuple[str, ...] = ()


@lru_cache(maxsize=128)
def _read(path, sport, modified, size):
    """Cache compact out lists by file revision; never mutate the source packet."""
    packet = AvailabilityStore.read(path)
    if not packet or packet.get('sport') != sport:
        return None
    retrieved = timestamp(packet['fetched_at'])
    # Retain the source spelling for team report displays. Identity matching
    # and set membership still use the normalized keys.
    out = defaultdict(dict)
    reports = nba_reports(packet) if sport == 'NBA' else packet['reports']
    for report in reports:
        if not isinstance(report, dict):
            continue
        player = report.get('player')
        team = report.get('team_code') or report.get('team')
        published = timestamp(report.get('reported_at'))
        if not (isinstance(player, str) and isinstance(team, str) and published and published <= retrieved):
            continue
        if str(report.get('status')).strip().casefold() in {'out', 'ir', 'injured reserve', 'physically unable to perform'}:
            out[club(team, sport)][normalized_name(player)] = player
    return retrieved, out


def _packet(path, sport):
    try:
        info = path.stat()
        return _read(path, sport, info.st_mtime_ns, info.st_size)
    except OSError:
        return None


class PregameReports:
    """Find the latest saved report within 24 hours before each game."""

    def __init__(self, store, sport):
        self.sport = sport
        self.archive = store.directory / 'archive' / sport.lower()
        self.current = _packet(store.directory / (sport.lower() + '.json'), sport)
        self.days = {}

    def before(self, cutoff):
        # Archive names use the UTC retrieval time, not the publication time.
        # Seek from the closest snapshot, then verify the timestamp inside it.
        start = cutoff - timedelta(days=1)
        latest = self.current if self.current and start <= self.current[0] <= cutoff else None
        for day in (cutoff.date(), start.date()):
            if day not in self.days:
                folder = self.archive / day.isoformat()
                self.days[day] = sorted(folder.glob('*.json'), reverse=True)
            for path in self.days[day]:
                if re.fullmatch(r'\d{12}_[a-f0-9]{12}\.json', path.name):
                    if day == cutoff.date() and path.name[:12] > cutoff.strftime('%H%M%S%f'):
                        continue
                    if day == start.date() and path.name[:12] < start.strftime('%H%M%S%f'):
                        break
                packet = _packet(path, self.sport)
                if packet and start <= packet[0] <= cutoff:
                    if not latest or packet[0] > latest[0]:
                        latest = packet
                    if path.name.startswith(packet[0].strftime('%H%M%S%f') + '_'):
                        return latest
        return latest


def _positions(value, sport):
    if pd.isna(value):
        return set()
    position = str(value).strip().upper()
    if sport == 'NBA':
        groups = {'G': {'PG', 'SG'}, 'GUARD': {'PG', 'SG'}, 'F': {'SF', 'PF'},
                  'FORWARD': {'SF', 'PF'}, 'CENTER': {'C'}}
        roles = set()
        for code in re.split(r'[-/]', position):
            roles.update(groups.get(code, {code}))
        return roles & {'PG', 'SG', 'SF', 'PF', 'C'}
    return {position} if position and position not in {'UNKNOWN', 'N/A', 'NA', '-'} else set()


def _tipoff(game):
    start = pd.Timestamp(game.event_date)
    if start.tzinfo is None:
        start = start.tz_localize('UTC')
    if start == start.normalize() and not str(game.game_id).startswith('espn:'):
        # Date-only boxes do not establish a kickoff. Use the beginning of
        # that game day rather than risking a postgame report.
        start = start.tz_localize(None).tz_localize(EASTERN)
    return start.tz_convert('UTC').to_pydatetime()


def team_reports(games, sport, store):
    """Share the same pregame snapshot between participation splits and the chart."""
    if sport not in {'NBA', 'NFL'} or games.empty:
        return {}
    archive = PregameReports(store, sport)
    result = {}
    for game in games.itertuples():
        if pd.notna(game.event_date):
            report = archive.before(_tipoff(game))
            if report:
                result[str(game.game_id)] = report
    return result


def game_reports(frame, history, sport, store, as_of=None):
    """Match only unique same-team identities with known roles as of that game."""
    if sport not in {'NBA', 'NFL'} or history.empty or 'position' not in frame:
        return {}, ()
    reports = PregameReports(store, sport)
    result = {}
    last_game = history.iloc[-1]
    linked = ()
    for team, games in history.groupby('team'):
        roster = frame[frame.team.eq(team)].sort_values('event_date')
        positions, names = {}, defaultdict(dict)
        played = defaultdict(set)
        # Track prior positions when an archive records only the starters' roles.
        schedule = defaultdict(list)
        for player in roster.itertuples():
            schedule[player.game_id].append(player)
            minutes = getattr(player, 'min', 1)
            if pd.isna(minutes) or minutes > 0:
                played[player.game_id].add(player.entity_id)
        selected = games.iloc[0].entity_id
        team_code = club(team, sport)

        def matching(packet, present):
            if not packet or not positions.get(selected):
                return GameReport()
            retrieved, by_team = packet
            matches = []
            for key in by_team.get(team_code, ()):
                candidates = names.get(key, {})
                if len(candidates) != 1:
                    continue
                identity, name = next(iter(candidates.items()))
                if identity != selected and identity not in present and positions[selected] & positions.get(identity, set()):
                    matches.append(name)
            return GameReport(retrieved, tuple(sorted(matches)))

        eligible = set(games.game_id)
        for game_id, players in schedule.items():
            game = players[0]
            if pd.isna(game.event_date) or game.event_date > last_game.event_date:
                continue
            for player in players:
                names[normalized_name(player.entity_name)][player.entity_id] = player.entity_name
                roles = _positions(player.position, sport)
                if roles:
                    positions[player.entity_id] = roles
            if game_id in eligible:
                result[game_id] = matching(reports.before(_tipoff(game)), played[game_id])
        start = timestamp(as_of)
        if start and team == last_game.team:
            now = store.now().astimezone(timezone.utc)
            if start <= now + timedelta(days=2 if sport == 'NBA' else 7):
                linked = matching(reports.before(min(start, now)), set()).out
    return result, linked

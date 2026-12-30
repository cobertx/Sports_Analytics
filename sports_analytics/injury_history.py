"""Descriptive, pre-quote with/without splits for saved Quick Filtering lines."""
from contextlib import closing
from functools import lru_cache
from pathlib import Path
import sqlite3
import zlib

import numpy as np
import pandas as pd

from models.Player_Stats.Weighted_Historical_Performance.historical_data import identity_name, model_frame, seasons_for
from models.Player_Stats.Weighted_Historical_Performance.markets import stat_spec
from .availability_adjustment import club, inputs
from .data import Query
from .information import timestamp
from .injury_report import projection_label
from .service import DataService


def _stamp(path):
    if path.exists():
        stat = path.stat()
        return stat.st_mtime_ns, stat.st_size


@lru_cache(maxsize=4)
def _season(path, sport, season, snaps_path, revision):
    """Reuse the participation checks. Gate each whole box on its last available row."""
    frames = []
    with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True, timeout=.2)) as db:
        for kind in ('player', 'team'):
            key = DataService.key(Query(sport, season, kind, 'regular'))
            row = db.execute('SELECT payload FROM datasets WHERE key=?', (key,)).fetchone()
            if not row:
                return None
            frames.append(DataService._decode(row[0]))
    snaps = (pd.read_csv(snaps_path, dtype={'game_id': str, 'pfr_player_id': str})
             if sport == 'NFL' else None)
    players, games, ledger = inputs(*frames, sport, pd.Timestamp.max.tz_localize('UTC'), snaps,
                                    include_partial_boxes=True)
    if games.empty or ledger.empty:
        return None
    # Include opponent scores even if that side lacks a complete participation ledger.
    ready = pd.concat([frame[['game_id','available_at']] for frame in (players, model_frame(frames[1]))])
    ready['game_id'] = ready.game_id.astype(str)
    ready = ready.groupby('game_id').available_at.max()
    games = games.assign(ready=games.game_id.map(ready))
    return games, ledger, players


def _stint(ledger, name, teams):
    """Do not treat games before joining the club as absences."""
    rows = ledger[ledger['_name'].eq(name) & ledger.played].sort_values('event_date')
    if rows.empty or rows.entity_id.nunique() != 1:
        return None
    team = rows.iloc[-1].team
    if team not in teams:
        return None
    other = rows[rows.team.ne(team)]
    if not other.empty:
        rows = rows[rows.event_date.gt(other.event_date.max())]
    if rows.empty:
        return None
    return team, rows.event_date.min(), set(rows.game_id)


def nba_participation(path, season, team, cutoff):
    """Positive minutes prove a player appeared. Only a verified team box can prove a DNP."""
    if not isinstance(path, (Path, str)):
        return {}
    path = Path(path).resolve()
    try:
        if not path.is_file():
            return {}
        revision = (_stamp(path), _stamp(Path(str(path)+'-wal')), None)
        history = _season(path, 'NBA', season, None, revision)
        if history is None:
            return {}
        games, _, players = history
        verified = games.loc[games.verified & games.team.eq(team) & games.ready.lt(cutoff) & games.event_date.lt(cutoff)]
        rows = players.loc[players.available_at.lt(cutoff) & players.event_date.lt(cutoff)
                           & players['min'].gt(0)].sort_values(['event_date','game_id'])
        roster = {}
        candidates = rows.loc[rows.team.eq(team), '_name'].unique()
        for key, group in rows.loc[rows['_name'].isin(candidates)].groupby('_name'):
            if not key or group.entity_id.nunique()!=1 or group.iloc[-1].team!=team:
                continue
            other = group.loc[group.team.ne(team)]
            if not other.empty:
                group = group.loc[group.event_date.gt(other.iloc[-1].event_date)]
            if group.empty or group.game_id.duplicated().any():
                continue
            played = dict(zip(group.game_id,group['min']))
            complete = verified.loc[verified.event_date.ge(group.event_date.min())]
            roster[key] = dict(name=group.iloc[-1].entity_name, points=float(group.pts.mean()),
                               played=played, missed=set(complete.game_id)-played.keys())
        return roster
    except (OSError, sqlite3.Error, ValueError, KeyError, TypeError, zlib.error):
        return {}


def _means(data):
    return dict(n=len(data), **{col:float(data[col].mean()) for col in data})


def comparisons(history, sport, teams, market, subject, absences, cutoff):
    """Compare all named players present vs all absent, plus individual splits by club."""
    games, ledger, players = history
    games = games[games.ready.lt(cutoff) & games.event_date.lt(cutoff)]
    if 'verified' in games:
        if market.startswith('player_'):
            games = games[games.verified]
        else:
            # Use explicit minutes for team-market appearances, including
            # partial boxes. Nonparticipation still requires a complete box.
            ledger = players[['_name','entity_id','team','game_id','event_date','min']].copy()
            ledger['played'] = ledger['min'].gt(0)
    ledger = ledger[ledger.game_id.isin(games.game_id) & ledger.event_date.lt(cutoff)]
    spec = stat_spec(sport, market)
    name = identity_name(subject)
    if market.startswith('player_'):
        stint = _stint(ledger, name, teams)
        if not spec or not stint or not set(spec.fields) <= set(players):
            return []
        team, _, appearances = stint
        own = players[players.game_id.isin(appearances) & players.team.eq(team) & players['_name'].eq(name)]
        if own.entity_id.nunique() != 1 or own.game_id.duplicated().any():
            return []
        fields = own.set_index('game_id')[list(spec.fields)].apply(pd.to_numeric, errors='coerce')
        production = fields.sum(axis=1, min_count=len(spec.fields))
        teams = [team]
    elif market not in {'alternate_spreads','alternate_totals','team_totals'}:
        return []

    by_team = {}
    for expected, player in absences:
        key = identity_name(player)
        if not key or (spec and key == name):
            continue
        stint = _stint(ledger, key, teams)
        if stint and (not expected or stint[0] == expected):
            by_team.setdefault(stint[0], {})[key] = (player, *stint[1:])

    result = []
    for team, roster in by_team.items():
        boxes = games[games.team.eq(team)].set_index('game_id')
        if spec:
            values = production.reindex(boxes.index).to_frame('stat')
            label = projection_label(market.removesuffix('_alternate'))
        else:
            values = pd.DataFrame(dict(win=boxes.won, margin=boxes.points-boxes.points_allowed,
                                       total=boxes.points+boxes.points_allowed, points=boxes.points))
            label = 'total' if market == 'alternate_totals' else 'points' if market == 'team_totals' else 'margin'
        values = values.replace([np.inf, -np.inf], np.nan).dropna()
        groups = [[entry] for entry in roster.values()]
        if len(groups) > 1:
            groups.insert(0, list(roster.values()))
        for group in groups:
            start = max(entry[1] for entry in group)
            eligible = values.loc[boxes.event_date.reindex(values.index).ge(start)]
            with_all = set.intersection(*(entry[2] for entry in group))
            with_any = set.union(*(entry[2] for entry in group))
            present = eligible[eligible.index.isin(with_all)]
            absent = eligible[~eligible.index.isin(with_any)]
            if 'verified' in boxes:
                absent = absent.loc[boxes.verified.reindex(absent.index)]
            if len(present) and len(absent):
                result.append(dict(team=team, names=[entry[0] for entry in group], label=label,
                                   playing=_means(present), missing=_means(absent)))
    # Favor the selected team, then joint cases and the better-supported individual splits.
    return sorted(result, key=lambda r: (r['team'] != club(subject,sport), -len(r['names']),
                                         -min(r['playing']['n'],r['missing']['n'])))


@lru_cache(maxsize=512)
def _splits(path, sport, season, snaps, revision, teams, market, subject, absences, cutoff):
    history = _season(path, sport, season, snaps, revision)
    return comparisons(history, sport, teams, market, subject, absences, cutoff) if history else []


def attach(records, history_path):
    """Read local boxes only. Older scans may only have names from recorded adjustments."""
    path = Path(history_path).resolve()
    revisions = {}
    for row in records:
        sport = row['sport']
        context = row.get('injury_impact') or {}
        target = row.get('target') or {}
        if sport not in ('NBA','NFL') or not target:
            continue
        names = dict.fromkeys(n for change in context.get('changes',[]) for n in change.get('absences',[]))
        saved = row.get('absences',[])
        # A team line can have an adjustment on only one side. The historical
        # comparison must still show confirmed absences on the other side.
        absences = [(team, player) for team,player in saved if not names or player in names
                    or not target.get('market_key','').startswith('player_')]
        if not saved:
            absences = [('', n) for n in names]
        if not absences:
            continue
        row['injury_history'] = []
        try:
            start, quote = timestamp(row['start']), timestamp(row['quote_time'])
            if not start or not quote or not path.is_file():
                continue
            season = seasons_for(sport, start)[-1]
            teams = tuple(club(team, sport) for team in row['matchup'].split(' at '))
            market, subject = target['market_key'], target.get('subject') or ''
            if (sport, season) not in revisions:
                snaps = path.parent.parent/'modeling'/'nfl'/'raw'/f'snap_counts_{season}.csv' if sport=='NFL' else None
                revision = (_stamp(path), _stamp(Path(str(path)+'-wal')), _stamp(snaps) if sport=='NFL' else None)
                revisions[sport, season] = snaps, revision
            snaps, revision = revisions[sport, season]
            row['injury_history'] = _splits(path, sport, season, snaps, revision, teams, market, subject,
                                            tuple(absences), min(start,quote))
        except (OSError, sqlite3.Error, ValueError, KeyError, TypeError, zlib.error):
            # Optional history cannot prevent reading a saved selection.
            continue

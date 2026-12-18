"""Small, rebuildable report directories for the dashboard only.

The replay engine's source fingerprint and the original reports stay untouched.
Each method has one compressed index. The files on disk, including independent
archive copies, remain authoritative after restart and external writes.
"""
import json
from hashlib import sha256
import os
from pathlib import Path
import re
import tempfile
import threading
import zlib

import pandas as pd

from .backtesting_service import (
    BacktestingService, FOOTBALL, NBA_PACE_INPUT_METHODS, NFL_PRIMARY_USAGE, report_summary, valid_report_page,
)
from .cache_refresh import RefreshQueue
from .frame_cache import FrameCache
from .service import DataService


def _files(directory):
    try:
        with os.scandir(directory) as entries:
            for entry in entries:
                if re.fullmatch(r'[0-9a-f]{64}\.json', entry.name) and entry.is_file():
                    yield entry.name, entry
    except FileNotFoundError:
        pass
    try:
        with os.scandir(directory / 'runs') as entries:
            for entry in entries:
                if entry.is_dir():
                    yield 'runs/' + entry.name + '/report.json', Path(entry.path) / 'report.json'
    except FileNotFoundError:
        pass


def _read_index(path):
    try:
        data = json.loads(zlib.decompress(path.read_bytes()))
        if data.get('version') == 1 and isinstance(data.get('entries'), dict):
            return data['entries']
    except (AttributeError, OSError, ValueError, zlib.error):
        pass
    return {}


def publish_compressed(path, payload, limit=None):
    """Replace one derived file atomically. The source always remains usable."""
    temporary = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        compressed = zlib.compress(payload, level=3)
        if limit and len(compressed) > limit:
            return
        with tempfile.NamedTemporaryFile(dir=path.parent, suffix='.tmp', delete=False) as file:
            temporary = Path(file.name)
            file.write(compressed)
        os.replace(temporary, path)
    except OSError:
        # A read-only archive or a sync collision must not hide valid reports.
        if temporary:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass


class _SelectionInputs(BacktestingService):
    """Shared, byte-bounded inputs for options and counts only, never for replay."""

    def __init__(self, service):
        super().__init__(root=service.root, data=service.data, now=service.now, publish_latest=False)
        # Parse the saved files once, including observations with a future
        # publication date. Apply the real cutoff on EACH selector read below.
        self._source = BacktestingService(root=service.root, data=service.data, publish_latest=False,
                                          now=lambda: pd.Timestamp.max.tz_localize('UTC'))
        self._frames = FrameCache(self._parse, maxsize=4, maxbytes=96*1024*1024)
        self._warm = RefreshQueue(workers=1)

    def _revision(self, sport, method):
        if sport not in {'NBA', 'NFL', 'NCAAF'}:
            raise ValueError('Invalid sport.')
        directory = self.input_root / 'data/modeling' / sport.lower()
        paths = set(directory.glob('team_games_*.csv'))
        if sport == 'NFL':
            paths.add(directory / 'raw/games.csv')
        if sport == 'NCAAF':
            paths.update((directory / 'raw').glob('games_*.json'))
        if method is None:
            paths.add(directory.parent / 'player_stats/whp/imports' / f'{sport.lower()}.csv')
            if sport == 'NCAAF':
                paths.update(directory.glob('player_games_*.csv'))
            else:
                paths.update([self.data.path, Path(str(self.data.path) + '-wal')])
        elif sport == 'NBA' and method == 'epa':
            paths.update((directory / 'epa').glob('team_games_*.csv'))
            paths.update((directory / 'epa').glob('state_statistics_*.npz'))
        elif sport == 'NBA' and method in NBA_PACE_INPUT_METHODS:
            paths.update((directory / 'pace').glob('team_games_*.csv'))
        stamps = []
        for path in sorted(paths):
            try:
                stat = path.stat()
            except FileNotFoundError:
                continue
            stamps.append((path, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns, stat.st_ino))
        return sport, method, tuple(stamps)

    def _parse(self, revision):
        sport, method, _ = revision
        if method is None:
            frame = self._source.player_inputs(sport)
            if sport == 'NFL':
                # A full NFL box score has 150+ columns. Keep only identity,
                # eligibility and market fields for the two backtest controls.
                fields = {'entity_id', 'entity_name', 'game_id', 'position', 'team', 'season', 'season_type',
                          'event_date', 'available_at', 'offense_snaps', 'did_not_play', 'participation_status'}
                for spec in FOOTBALL.values():
                    fields.update(spec.fields)
                for rules in NFL_PRIMARY_USAGE.values():
                    for columns, _, _ in rules.values():
                        fields.update(columns)
                frame = frame.loc[:, frame.columns.isin(fields)].copy()
            return frame
        return self._source.game_inputs(sport, method)[0]

    def player_menu(self, sport):
        """Reuse the small identity list while the full inputs are decoded."""
        revision = self._revision(sport, None)
        path = self.root / '.dashboard' / f'{sport}.menu'
        stamp = sha256(repr((1, revision)).encode()).hexdigest()
        now = pd.Timestamp(self.now())
        try:
            menu = json.loads(zlib.decompress(path.read_bytes()))
            if (menu['stamp'] == stamp and menu['from'] <= now.value <= menu['through']
                    and isinstance(menu['options'], list) and isinstance(menu['teams'], list)
                    and all(isinstance(row, dict) and 'label' in row and 'value' in row for row in menu['options'])):
                return menu['options'], menu['teams']
        except (KeyError, OSError, TypeError, ValueError, zlib.error):
            pass
        raw = self._frames(revision)
        options, _, frame = self.options(sport, 'player-stats', 'whp')
        teams = sorted(frame.team.dropna().astype(str).unique().tolist())
        # The original controls use a strict cutoff on both timestamps. Do not
        # let a restart hide a newly eligible player or show a future appearance.
        upcoming = [series[series.ge(now)].min() for series in (raw.event_date, raw.available_at)]
        through = min((date.value for date in upcoming if pd.notna(date)), default=pd.Timestamp.max.value)
        if pd.Timestamp(self.now()).value <= through and self._revision(sport, None) == revision:
            menu = {'stamp':stamp, 'from':now.value, 'through':through, 'options':options, 'teams':teams}
            publish_compressed(path, json.dumps(menu, separators=(',', ':')).encode(), limit=128*1024)
        return options, teams

    def player_inputs(self, sport):
        frame = self._frames(self._revision(sport, None))
        now = self.now()
        return frame.loc[frame.available_at.lt(now) & frame.event_date.lt(now)].copy()

    def game_inputs(self, sport, key):
        # The controls need only the box scores, never the EPA fit matrices.
        frame = self._frames(self._revision(sport, key))
        return frame.copy(), None

    def warm(self, sport, group, key):
        if not valid_report_page(sport, group, key):
            return
        method = None if group == 'player-stats' else (
            'ppp' if sport == 'NBA' and key in NBA_PACE_INPUT_METHODS else key)
        revision = self._revision(sport, method)
        self._warm.request(revision, lambda: self._frames(revision))


class DashboardBacktestingService(BacktestingService):
    def __init__(self, *args, **kwargs):
        self._index_locks = {}
        self._indexes = {}
        super().__init__(*args, **kwargs)
        self.selectors = _SelectionInputs(self) if isinstance(self.data, DataService) else self

    def report_revisions(self, sport, group, keys):
        """Include both storage locations even if a primary copy is missing."""
        revisions = []
        for key in keys:
            if not valid_report_page(sport, group, key):
                raise ValueError('Invalid saved report scope.')
            revisions.append(key)
            for name, file in sorted(_files(self.root / sport.lower() / group / key)):
                try:
                    stat = file.stat()
                except FileNotFoundError:
                    continue
                revisions.append((name,stat.st_size,stat.st_mtime_ns,stat.st_ctime_ns,stat.st_ino))
        return revisions

    def history(self, sport, group, key):
        if not valid_report_page(sport, group, key):
            return []
        directory = self.root / sport.lower() / group / key
        index = self.root / '.dashboard' / f'{sport}-{group}-{key}.idx'
        with self._index_locks.setdefault(index, threading.Lock()):
            previous = self._indexes.get(index)
            if previous is None:
                previous = _read_index(index)
            entries = {}
            reports = {}
            for name, file in sorted(_files(directory)):
                try:
                    stat = file.stat()
                except OSError:
                    continue
                revision = [stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns, stat.st_ino]
                cached = previous.get(name)
                if (isinstance(cached, list) and len(cached) == 2 and cached[0] == revision
                        and isinstance(cached[1], dict) and 'run_id' in cached[1] and 'created_at' in cached[1]):
                    summary = cached[1]
                else:
                    summary = report_summary(str(directory / name), stat.st_size, tuple(revision), sport, group, key)
                if summary:
                    entries[name] = [revision, summary]
                    reports.setdefault(summary['run_id'], dict(summary))
            if entries != previous:
                payload = json.dumps(dict(version=1, entries=entries), separators=(',', ':')).encode()
                publish_compressed(index, payload)
            self._indexes[index] = entries
        return sorted(reports.values(), key=lambda row: (row['created_at'], row['run_id']), reverse=True)

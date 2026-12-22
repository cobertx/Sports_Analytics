"""Atomic SQLite cache shared by the dashboard and command line importer."""

from dataclasses import dataclass, replace
from contextlib import contextmanager
from datetime import date, datetime, timezone
from functools import lru_cache
import hashlib
from io import StringIO
import json
import os
from pathlib import Path
import sqlite3
import zlib
from threading import Lock

import pandas as pd

from .data import DataSourceError, Query, SOURCES, fetch
from .cache_refresh import RefreshQueue
from .frame_cache import FrameCache
from .history_freshness import ACTIVE_REFRESH_SECONDS, active_season, using_saved_nba_history

ROOT = Path(__file__).resolve().parent.parent
CACHE_VERSION = 1


@dataclass
class Dataset:
    key: str
    frame: pd.DataFrame
    source: str
    fetched_at: str
    status: str
    notice: str = ""
    revision: str = ""


class DataService:
    def __init__(self, path=None, ttl_hours=24):
        self.path = Path(path or os.environ.get("SPORTS_CACHE_PATH") or ROOT / "data/cache/sports.sqlite3")
        self.ttl_hours = ttl_hours
        self._load_guard=Lock()
        self._load_locks={}
        self._refresh=RefreshQueue(workers=1)

    @contextmanager
    def connect(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(self.path, timeout=30)
        try:
            with connection:
                connection.execute("""CREATE TABLE IF NOT EXISTS datasets (
                    key TEXT PRIMARY KEY, query TEXT NOT NULL, source TEXT NOT NULL,
                    fetched_at TEXT NOT NULL, payload BLOB NOT NULL)""")
                yield connection
        finally:
            connection.close()

    @staticmethod
    def key(query):
        serialized = json.dumps({"version": CACHE_VERSION, **query.parameters()}, sort_keys=True)
        return hashlib.sha256(serialized.encode()).hexdigest()

    @staticmethod
    @FrameCache
    def _decode(payload):
        # Key by the actual saved bytes so revised data cannot reuse an old frame.
        return pd.read_json(StringIO(zlib.decompress(payload).decode()), orient="table")

    def cached(self, key):
        with self.connect() as db:
            row = db.execute("SELECT source, fetched_at, payload FROM datasets WHERE key = ?", (key,)).fetchone()
        if not row:
            return None
        try:
            frame = self._decode(row[2]).copy(deep=True)
        except (ValueError, TypeError, zlib.error) as exc:
            raise DataSourceError("The local cache could not be read. Refresh this dataset to replace it.") from exc
        return Dataset(key, frame, row[0], row[1], "cached", revision=hashlib.sha256(row[2]).hexdigest())

    def saved_league_queries(self, sport, kind, through):
        """Find saved full-season inputs without fetching seasons or weekly slices."""
        with self.connect() as db:
            rows = db.execute("""
                SELECT DISTINCT json_extract(query, '$.season'), json_extract(query, '$.season_type')
                FROM datasets WHERE json_extract(query, '$.sport') = ?
                AND json_extract(query, '$.entity_type') = ?
                AND json_extract(query, '$.season') <= ?
                AND coalesce(json_extract(query, '$.team'), '') = ''
                AND json_extract(query, '$.week') IS NULL
                AND json_extract(query, '$.season_type') IN ('regular', 'postseason')
                ORDER BY 1, 2
            """, (sport, kind, through)).fetchall()
        return [Query(sport, year, kind, phase) for year, phase in rows]

    def saved_college_team_keys(self):
        with self.connect() as db:
            rows = db.execute("""SELECT key FROM datasets
                WHERE json_extract(query, '$.sport') = 'NCAAF'
                AND json_extract(query, '$.entity_type') = 'team'
                ORDER BY fetched_at, rowid""").fetchall()
        return [row[0] for row in rows]

    def compatible(self,query,cached):
        frame = cached.frame
        if 'matchup' not in frame or (query.entity_type == 'player' and 'position' not in frame):
            return False
        if query.sport not in {'NBA', 'NFL'}:
            return True
        required = ['event_date', 'pf', 'pa'] if (query.sport, query.entity_type) == ('NFL', 'team') else ['event_date']
        return set(required) <= set(frame) and not frame[required].isna().any().any()

    def fresh(self,query,cached):
        ttl=self.ttl_hours*3600
        if query.season>=active_season(query.sport):ttl=min(ttl,ACTIVE_REFRESH_SECONDS)
        age=datetime.now(timezone.utc)-datetime.fromisoformat(cached.fetched_at)
        return 0<=age.total_seconds()<ttl and self.compatible(query,cached)

    def refresh_pending(self, key):
        """Read the in-memory refresh state without opening SQLite or starting work."""
        return self._refresh.pending(key)

    def load(self, query, refresh=False, local_first=False):
        """With local_first, return saved data or queue a first download.

        A loading-cache result has an empty frame; navigation polls for the
        completed dataset. Normal model loads and explicit refreshes still wait.
        """
        if query.sport == 'NBA' and not refresh and using_saved_nba_history():
            saved = self.read(self.key(query))
            if not self.compatible(query, saved):
                raise DataSourceError('The saved NBA history needs a background refresh before it can be used.')
            if self.fresh(query, saved):
                return saved
            return replace(saved, status='saved for forecasting',
                           notice=f'Using validated NBA history saved at {saved.fetched_at}. Source updates run separately.')
        if local_first and not refresh:
            key = self.key(query)
            cached = self._local_cached(key)
            if cached and self.compatible(query,cached):
                cached = replace(cached, frame=cached.frame.copy(deep=True))
                if self.fresh(query,cached):return cached
                def update():
                    result=self.load(query,refresh=True)
                    if result.status=='stale cache':raise DataSourceError(result.notice)
                state=self._refresh.request(key,update)
                return replace(cached,status='stale cache' if state['error'] else 'updating cache',
                               notice=state['error'] or 'Checking the source in the background; saved data is available now.')
            if cached is None:
                # First-time history navigation should render immediately too.
                # The normal keyed load lock still deduplicates the download.
                state=self._refresh.request(key,lambda:self.load(query))
                if state['error']:raise DataSourceError(state['error'])
                return Dataset(key,pd.DataFrame(),SOURCES[query.sport][0],'','loading cache')
        with self._load_guard:lock=self._load_locks.setdefault(self.key(query),Lock())
        # Navigation can update several controls at once. Share its first download
        # instead of issuing duplicate requests for the same season and scope.
        with lock:return self._load(query,refresh)

    def _load(self, query, refresh=False):
        key = self.key(query)
        cached = None
        try:
            cached = self.cached(key)
        except DataSourceError:
            if not refresh:
                raise
        if cached and not refresh:
            if self.fresh(query,cached):return cached
        try:
            frame = fetch(query)
        except DataSourceError as exc:
            if cached:
                return replace(cached, status="stale cache", notice=str(exc))
            raise
        stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
        source = frame.attrs.get("source", SOURCES[query.sport][0])
        if cached is not None and 'game_id' in cached.frame:
            if cached.source==source:
                columns=['game_id','entity_id'] if 'entity_id' in frame and 'entity_id' in cached.frame else ['game_id']
                before=set(cached.frame[columns].astype(str).itertuples(index=False,name=None))
                after=(set(frame[columns].astype(str).itertuples(index=False,name=None))
                       if set(columns)<=set(frame) else set())
                incomplete=not before<=after
            else:
                # Public fallback sources can use different game IDs. Do not
                # replace a current season with a less complete fallback.
                incomplete=(query.season>=active_season(query.sport) and
                            ('game_id' not in frame or frame.game_id.nunique()<cached.frame.game_id.nunique()))
            if incomplete:
                return replace(cached,status='stale cache',notice='The source returned an incomplete game history; the last valid dataset was preserved.')
        # Complete box scores are known no later than this successful retrieval.
        # Preserve older conservative proxies, while admitting newly published
        # finals without an artificial overnight delay.
        if 'available_at' not in frame and 'event_date' in frame:
            dates=pd.to_datetime(frame.event_date,utc=True,errors='coerce',format='mixed')
            proxy=(dates+pd.Timedelta(hours=8)).where(dates.ne(dates.dt.normalize()),dates+pd.Timedelta(days=1))
            frame['available_at']=proxy.clip(upper=pd.Timestamp(stamp))
        if cached is not None:
            from .history_freshness import retain_first_availability
            keys=['game_id','entity_id'] if 'entity_id' in frame else ['game_id']
            frame=retain_first_availability(frame,cached.frame,keys)
        payload = zlib.compress(frame.to_json(orient="table", date_format="iso", index=False).encode())
        with self.connect() as db:
            db.execute("INSERT OR REPLACE INTO datasets VALUES (?, ?, ?, ?, ?)",
                       (key, json.dumps(query.parameters(), sort_keys=True), source, stamp, payload))
        self._read.cache_clear()
        return Dataset(key, frame, source, stamp, "downloaded", revision=hashlib.sha256(payload).hexdigest())

    @lru_cache(maxsize=4)
    def _read(self, key, revision=None):
        return self.cached(key)

    def cache_revision(self):
        """Identify the current local inputs, including external SQLite writes."""
        revision=[]
        for path in (self.path, self.path.with_name(self.path.name+'-wal')):
            try:
                stamp=path.stat()
                revision.append((stamp.st_size,stamp.st_mtime_ns,stamp.st_ctime_ns,stamp.st_ino))
            except FileNotFoundError:revision.append(None)
        return tuple(revision)

    def _local_cached(self, key):
        return self._read(key, self.cache_revision())

    def read(self, key):
        dataset = self._local_cached(key)
        if dataset is None:
            raise DataSourceError("This cached dataset is no longer available. Load the data again.")
        return replace(dataset,frame=dataset.frame.copy(deep=True))

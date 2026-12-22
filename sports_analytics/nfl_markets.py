"""Click-triggered sportsbook snapshots and shared persistence for each sport."""

from contextlib import closing
from collections import OrderedDict
import csv
from datetime import datetime, timezone
import hashlib
from itertools import chain
import json
import math
import os
from pathlib import Path
import re
import sqlite3
import tempfile
import threading
from zoneinfo import ZoneInfo

from requests.structures import CaseInsensitiveDict

from .data import DataSourceError
from .draftkings_public import PublicBoard, PUBLIC_SOURCE
from .odds_api import credit_headers
from .usage_log import ApiUsageLog

# Exactly the package supplied by the user. Do not add main markets or
# player_tds_over: an extra distinct market can increase the credit charge.
NFL_MARKETS = {
    "alternate_spreads": ("Game", "Alternate spreads"),
    "alternate_totals": ("Game", "Alternate points total"),
    "player_pass_yds_alternate": ("Passing", "Alternate passing yards"),
    "player_pass_tds_alternate": ("Passing", "Alternate passing touchdowns"),
    "player_pass_attempts_alternate": ("Passing", "Alternate passing attempts"),
    "player_pass_completions_alternate": ("Passing", "Alternate completions"),
    "player_pass_interceptions_alternate": ("Passing", "Alternate interceptions"),
    "player_reception_yds_alternate": ("Receiving", "Alternate receiving yards"),
    "player_receptions_alternate": ("Receiving", "Alternate receptions"),
    "player_reception_tds_alternate": ("Receiving", "Alternate receiving touchdowns"),
    "player_rush_yds_alternate": ("Rushing", "Alternate rushing yards"),
    "player_rush_attempts_alternate": ("Rushing", "Alternate rush attempts"),
    "player_rush_tds_alternate": ("Rushing", "Alternate rushing touchdowns"),
    "player_anytime_td": ("Touchdowns", "Anytime touchdown scorer"),
    "player_1st_td": ("Touchdowns", "First touchdown scorer"),
    "player_last_td": ("Touchdowns", "Last touchdown scorer"),
    "player_tds": ("Touchdowns", "Total player touchdowns"),
}
NFL_TEAM_CODES = dict(zip([
    "Arizona Cardinals", "Atlanta Falcons", "Baltimore Ravens", "Buffalo Bills", "Carolina Panthers",
    "Chicago Bears", "Cincinnati Bengals", "Cleveland Browns", "Dallas Cowboys", "Denver Broncos",
    "Detroit Lions", "Green Bay Packers", "Houston Texans", "Indianapolis Colts", "Jacksonville Jaguars",
    "Kansas City Chiefs", "Las Vegas Raiders", "Los Angeles Chargers", "Los Angeles Rams", "Miami Dolphins",
    "Minnesota Vikings", "New England Patriots", "New Orleans Saints", "New York Giants", "New York Jets",
    "Philadelphia Eagles", "Pittsburgh Steelers", "San Francisco 49ers", "Seattle Seahawks", "Tampa Bay Buccaneers",
    "Tennessee Titans", "Washington Commanders"],
    "ARI ATL BAL BUF CAR CHI CIN CLE DAL DEN DET GB HOU IND JAX KC LV LAC LAR MIA MIN NE NO NYG NYJ PHI PIT SF SEA TB TEN WSH".split()))
ROW_FIELDS = ["group", "market_key", "market", "subject", "selection", "line", "td_threshold", "odds", "updated"]
CSV_FIELDS = ["game_id", "event_id", "home_team", "home_abbreviation", "away_team", "away_abbreviation",
              "game_date", "commence_time", "pulled_at", "bookmaker", "cost", *ROW_FIELDS,
              "snapshot_metadata_json", "api_response_json"]
csv.field_size_limit(max(csv.field_size_limit(), 64 * 1024 * 1024))
GAME_TIMEZONE = ZoneInfo("America/New_York")
DEDICATED_SPORTSBOOKS = {'draftkings': 'DraftKings', 'betmgm': 'BetMGM'}
SPORTSBOOK_NAMES = {'fanduel': 'FanDuel', **DEDICATED_SPORTSBOOKS}
SPORTSBOOKS = tuple(SPORTSBOOK_NAMES.values())
SPORTSBOOK_LINES = {'spreads':'alternate_spreads','totals':'alternate_totals'}


def sportsbook_markets(markets):
    return {
        'h2h': ('Game', 'Moneyline'), 'spreads': ('Game', 'Spread'), 'totals': ('Game', 'Game total'),
        **{key.removesuffix('_alternate'): (group,label.removeprefix('Alternate ').capitalize())
           for key,(group,label) in markets.items() if key.startswith('player_') and key.endswith('_alternate')},
        **markets,
    }


def team_name(name):
    name = re.sub(r"[^a-z0-9]+", " ", str(name).lower()).strip()
    aliases = {"la rams": "los angeles rams", "la chargers": "los angeles chargers",
               "ny giants": "new york giants", "ny jets": "new york jets",
               "la clippers": "los angeles clippers"}
    return aliases.get(name, name)


class NoEvent(DataSourceError):
    """A valid schedule entry has no corresponding odds event yet."""


class NoMarkets(DataSourceError):
    """A matched event returned no requested prices."""


def match_event(events, game, sport_key="americanfootball_nfl"):
    try:
        teams = {team_name(game["away"]["name"]), team_name(game["home"]["name"])}
        start = datetime.fromisoformat(game["start"].replace("Z", "+00:00"))
        if len(teams) != 2 or start.tzinfo is None:
            raise ValueError("Incomplete matchup")
    except (KeyError, TypeError, ValueError, AttributeError):
        raise DataSourceError("The selected game is incomplete. Refresh the schedule.") from None
    candidates = []
    for event in events:
        try:
            event_start = datetime.fromisoformat(event["commence_time"].replace("Z", "+00:00"))
            if (event.get("sport_key") == sport_key and
                    {team_name(event["away_team"]), team_name(event["home_team"])} == teams and
                    abs((event_start - start).total_seconds()) <= (36 if game.get("time_tbd") else 6) * 3600 and
                    re.fullmatch(r"[a-f0-9]{32}", str(event["id"]))):
                candidates.append(event)
        except (KeyError, TypeError, ValueError, AttributeError):
            continue
    if not candidates:
        raise NoEvent("The Odds API has no matching event yet. No odds request was sent.")
    if len(candidates) != 1:
        raise DataSourceError("Could not uniquely match this game to The Odds API. No odds request was sent; refresh the schedule and try again.")
    return candidates[0]


def number(value):
    if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value):
        return value
    return None


def snapshot_data(payload, event, game_id, headers, markets=None, sport="NFL", *, bookmaker_key="fanduel"):
    markets = NFL_MARKETS if markets is None else markets
    headers = CaseInsensitiveDict(headers)
    if not isinstance(payload, dict) or payload.get("id") != event["id"] or not isinstance(payload.get("bookmakers"), list):
        raise DataSourceError("The odds response was incomplete. The request was not retried; check account usage before pulling again.")
    rows, returned = [], set()
    try:
        for bookmaker in payload["bookmakers"]:
            if bookmaker["key"] != bookmaker_key:
                continue
            for market in bookmaker["markets"]:
                key = market["key"]
                if key not in markets:
                    continue
                group, label = markets[key]
                two_way = key == 'h2h' and sorted(team_name(outcome['name']) for outcome in market['outcomes']) == sorted(
                    team_name(event[f'{side}_team']) for side in ('home','away'))
                for outcome in market["outcomes"]:
                    selection = str(outcome["name"])
                    point = number(outcome.get("point"))
                    milestone = ""
                    if key == "player_tds" and selection == "Over" and point is not None and point >= 0 and point % 1 == 0.5:
                        milestone = f"{int(point) + 1}+ TDs"
                    canonical = SPORTSBOOK_LINES.get(key,key)
                    if two_way:
                        canonical,point = 'alternate_spreads',0
                    if key.startswith('player_') and key+'_alternate' in markets:
                        canonical = key+'_alternate'
                    rows.append({"group": group, "market_key": canonical, "market": label,
                                 "subject": str(outcome.get("description") or selection),
                                 "selection": "Yes" if key in {"player_anytime_td", "player_1st_td", "player_last_td"} and not outcome.get("description") else selection,
                                 "line": point, "td_threshold": milestone, "odds": number(outcome.get("price")),
                                 "updated": market.get("last_update") or bookmaker.get("last_update") or "Not reported"})
                    returned.add(key)
    except (KeyError, TypeError, AttributeError):
        raise DataSourceError("The odds response had an unexpected market schema. It was not retried; check account usage before pulling again.") from None
    if bookmaker_key in DEDICATED_SPORTSBOOKS:
        priority={label:0 for key,(group,label) in markets.items() if not key.startswith('alternate_') and not key.endswith('_alternate')}
        unique={}
        for row in sorted(rows,key=lambda r:(priority.get(r['market'],1),r['odds'] is None)):
            unique.setdefault(tuple(row[k] for k in ('market_key','subject','selection','line')),row)
        rows=list(unique.values())
    try:
        cost = credit_headers({"x-requests-used": headers.get("x-requests-last"), "x-requests-remaining": 0})[0]
    except DataSourceError:
        cost = None
    return {"sport": sport, "game_id": str(game_id), "event_id": event["id"], "home_team": event["home_team"],
            "away_team": event["away_team"], "commence_time": event["commence_time"], "bookmaker": bookmaker_key,
            "pulled_at": datetime.now(timezone.utc).isoformat(timespec="microseconds"), "cost": cost,
            "usage_headers": {key: headers.get(key) for key in ("x-requests-used", "x-requests-remaining", "x-requests-last")},
            "requested": list(markets), "returned": sorted(returned),
            "missing": [key for key in markets if key not in returned], "rows": rows}


class NflMarketService:
    sport = "NFL"
    sport_key = "americanfootball_nfl"
    markets = NFL_MARKETS
    team_codes = NFL_TEAM_CODES
    table = "nfl_snapshots"

    def __init__(self, odds_api, path, csv_directory=None, usage_log=None, *, bookmaker='fanduel'):
        if bookmaker not in SPORTSBOOK_NAMES:
            raise ValueError('Unsupported sportsbook.')
        self.bookmaker = bookmaker
        if bookmaker in DEDICATED_SPORTSBOOKS:
            self.markets = sportsbook_markets(self.markets)
            self.table = f'{bookmaker}_{self.table}'
        self.api = odds_api
        self.path = Path(path)
        self.csv_directory = Path(csv_directory) if csv_directory is not None else self.path.parent / "market_data"
        log_root = self.csv_directory.parent
        if bookmaker in DEDICATED_SPORTSBOOKS:
            self.csv_directory /= bookmaker
        self.usage_log = usage_log or ApiUsageLog(log_root / "API Log" / "api_credit_usage.csv")
        self._csv_cache = OrderedDict()
        self._csv_headers = OrderedDict()
        self._csv_lock = threading.Lock()
        self._history_cache = OrderedDict()
        self._history_lock = threading.Lock()
        self._lock = threading.Lock()
        self.public_board = (PublicBoard(self.sport, bookmaker)
                             if bookmaker == "draftkings" or (bookmaker == "fanduel" and self.sport == "NBA")
                             else None)

    def _connect(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(self.path, timeout=30)
        with connection:
            connection.execute(f"""CREATE TABLE IF NOT EXISTS {self.table} (
                request_id TEXT PRIMARY KEY, account TEXT, game_id TEXT, state TEXT,
                pulled_at TEXT, payload TEXT, error TEXT)""")
        return connection

    def _export_filename(self, snapshot):
        game = snapshot.get("game", {})
        snapshot.setdefault("sport", self.sport)
        snapshot.setdefault("home_abbreviation", game.get("home", {}).get("abbreviation") or self.team_codes.get(snapshot["home_team"], "HOME"))
        snapshot.setdefault("away_abbreviation", game.get("away", {}).get("abbreviation") or self.team_codes.get(snapshot["away_team"], "AWAY"))
        played = datetime.fromisoformat(snapshot["commence_time"].replace("Z", "+00:00")).astimezone(timezone.utc)
        taken = datetime.fromisoformat(snapshot["pulled_at"].replace("Z", "+00:00")).astimezone(timezone.utc)
        snapshot.setdefault("game_date", played.astimezone(GAME_TIMEZONE).date().isoformat())
        home = re.sub(r"[^a-z0-9]", "", snapshot["home_abbreviation"].lower())
        away = re.sub(r"[^a-z0-9]", "", snapshot["away_abbreviation"].lower())
        suffix = "_public" if snapshot.get("source") == PUBLIC_SOURCE else ""
        return f"{self.sport.lower()}_{home}_{away}_{snapshot['game_date']}_{taken:%Y%m%dT%H%M%S%fZ}{suffix}.csv"

    def _export_csv(self, snapshot, account):
        """Atomic, readable outcome rows plus complete response JSON once per file."""
        filename = self._export_filename(snapshot)
        snapshot["csv_file"] = filename
        destination = self.csv_directory / filename
        if destination.is_file():
            return
        self.csv_directory.mkdir(parents=True, exist_ok=True)
        metadata = {key: value for key, value in snapshot.items() if key not in {"rows", "raw_response", "account_id"}}
        metadata["account_id"] = account
        common = {key: snapshot.get(key, "") for key in CSV_FIELDS if key not in ROW_FIELDS}
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", newline="", dir=self.csv_directory,
                                             suffix=".tmp", delete=False) as file:
                temporary = Path(file.name)
                writer = csv.DictWriter(file, fieldnames=CSV_FIELDS)
                writer.writeheader()
                for index, row in enumerate(snapshot["rows"] or [{}]):
                    writer.writerow({**common, **{key: row.get(key, "") for key in ROW_FIELDS},
                                     "snapshot_metadata_json": json.dumps(metadata) if index == 0 else "",
                                     "api_response_json": json.dumps(snapshot.get("raw_response")) if index == 0 else ""})
            temporary.replace(destination)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)

    @staticmethod
    def _file_stamp(path):
        stat = path.stat()
        return stat.st_mtime_ns, stat.st_ctime_ns, stat.st_size, stat.st_ino

    def _read_csv(self, path, *, account=None, selected=None, stamps=None, metadata_only=False):
        accounts = {account} if isinstance(account, str) else account

        def matches(snapshot):
            return (accounts is None or snapshot.get('account_id') in accounts
                    and snapshot.get('bookmaker', 'fanduel') == self.bookmaker
                    and (selected is None or snapshot['game_id'] in selected))

        stamp = stamps.get(path) if stamps is not None else None
        if stamp is None:
            stamp = self._file_stamp(path)
            if stamps is not None:
                stamps[path] = stamp
        with self._csv_lock:
            cached = self._csv_cache.get(path.name)
            if cached and cached[0] == stamp:
                self._csv_cache.move_to_end(path.name)
                if not matches(cached[1]):
                    return None
                if metadata_only:
                    return {key: value for key, value in cached[1].items() if key not in {"rows", "raw_response"}}
                return cached[1]
            if accounts is not None:
                header = self._csv_headers.get(path.name)
                if header and header[0] == stamp:
                    self._csv_headers.move_to_end(path.name)
                    game_id, snapshot = header[1:]
                    if selected is not None and game_id not in selected:
                        return None
                    if snapshot is not None:
                        if not matches(snapshot):
                            return None
                        if metadata_only:
                            return snapshot
        with path.open(encoding="utf-8-sig", newline="") as file:
            if accounts is not None and stamps is not None and selected is not None:
                # Our exports put the game ID first. Skip unrelated games
                # before parsing the potentially large archived API response
                # on the first row. Other layouts use the full CSV reader.
                header, newline, first = file.read(512).partition("\n")
                game_id, comma, _ = first.partition(",")
                if (newline and comma and header.startswith("game_id,")
                        and game_id.isascii() and game_id.isdecimal() and game_id not in selected):
                    self._remember_csv_header(path.name, stamp, game_id, None)
                    return None
                file.seek(0)
            reader = csv.DictReader(file)
            first = next(reader)
            snapshot = json.loads(first["snapshot_metadata_json"])
            snapshot["csv_file"] = path.name
            if accounts is not None:
                self._remember_csv_header(path.name, stamp, snapshot["game_id"], snapshot)
            if metadata_only:
                return snapshot if matches(snapshot) else None
            if not matches(snapshot):
                return None
            snapshot = dict(snapshot)
            snapshot["rows"] = []
            for row in chain((first,), reader):
                if not row.get("market_key"):
                    continue
                item = {key: row.get(key, "") for key in ROW_FIELDS}
                for key in ("line", "odds"):
                    item[key] = float(item[key]) if item[key] else None
                snapshot["rows"].append(item)
            snapshot["raw_response"] = json.loads(first.get("api_response_json") or "null")
        with self._csv_lock:
            self._csv_cache[path.name] = (stamp, snapshot)
            self._csv_cache.move_to_end(path.name)
            if len(self._csv_cache) > 32:
                self._csv_cache.popitem(last=False)
        return snapshot

    def _remember_csv_header(self, name, stamp, game_id, snapshot):
        with self._csv_lock:
            self._csv_headers[name] = stamp, game_id, snapshot
            self._csv_headers.move_to_end(name)
            if len(self._csv_headers) > 1024:
                self._csv_headers.popitem(last=False)

    def _browse_exports(self, selected, accounts):
        """Read export headers, reusing unchanged files across schedule and detail views."""
        prefix = self.sport.lower() + "_"
        try:
            entries = os.scandir(self.csv_directory)
        except OSError:
            return
        with entries:
            for entry in entries:
                if not entry.name.startswith(prefix) or not entry.name.endswith(".csv"):
                    continue
                path = self.csv_directory / entry.name
                try:
                    stat = entry.stat()
                    stamp = stat.st_mtime_ns, stat.st_ctime_ns, stat.st_size, stat.st_ino
                    snapshot = self._read_csv(path, account=accounts, selected=selected,
                                              stamps={path: stamp}, metadata_only=True)
                    if snapshot is not None and isinstance(snapshot.get("pulled_at"), str):
                        yield snapshot
                except (OSError, ValueError, KeyError, StopIteration, TypeError, csv.Error):
                    continue

    def latest_pull_times(self, game_ids):
        """Return only the last-pull timestamp needed by each upcoming game card."""
        try:
            accounts = set(self._accounts())
        except DataSourceError:
            return {}
        selected = set(map(str, game_ids))
        if not selected:
            return {}
        account_slots = ",".join("?" for _ in accounts)
        game_slots = ",".join("?" for _ in selected)
        with closing(self._connect()) as db:
            latest = dict(db.execute(f"""SELECT game_id, MAX(pulled_at) FROM {self.table}
                WHERE state = 'done' AND account IN ({account_slots}) AND game_id IN ({game_slots})
                GROUP BY game_id""", (*accounts, *selected)))
        for snapshot in self._browse_exports(selected, accounts):
            game_id, stamp = snapshot["game_id"], snapshot["pulled_at"]
            if stamp > (latest.get(game_id) or ""):
                latest[game_id] = stamp
        return {game_id: {"pulled_at": stamp} for game_id, stamp in latest.items()}

    def snapshot_options(self, game_id):
        """List saved pulls for a matchup without loading every set of quotes."""
        try:
            accounts = set(self._accounts())
        except DataSourceError:
            return []
        game_id = str(game_id)
        account_slots = ",".join("?" for _ in accounts)
        saved = {(item["account_id"], item["pulled_at"]): {
            key: value for key, value in item.items() if key != "account_id"
        } for item in self._browse_exports({game_id}, accounts)}
        with closing(self._connect()) as db:
            rows = db.execute(f"""SELECT account, pulled_at FROM {self.table}
                WHERE state = 'done' AND game_id = ? AND account IN ({account_slots})""", (game_id, *accounts))
            missing = [(account, stamp) for account, stamp in rows if (account, stamp) not in saved]
            for account, stamp in missing:
                row = db.execute(f"""SELECT json_remove(payload, '$.rows', '$.raw_response')
                    FROM {self.table} WHERE state = 'done' AND game_id = ? AND account = ? AND pulled_at = ?""",
                                 (game_id, account, stamp)).fetchone()
                if row is not None:
                    snapshot = json.loads(row[0])
                    snapshot["csv_file"] = self._export_filename(snapshot)
                    saved[account, stamp] = snapshot
        return sorted(saved.values(), key=lambda item: item["pulled_at"], reverse=True)

    def _saved(self, selected):
        try:
            accounts = self._accounts()
        except DataSourceError:
            return []
        # A game is read by several Dash callbacks. Reuse its saved snapshots
        # only while SQLite, exported CSVs and the credit log are unchanged.
        stamps = {}
        revision = self._saved_revision(stamps=stamps) if selected is not None and len(selected) == 1 else None
        key = (tuple(accounts), tuple(sorted(selected)), revision) if revision is not None else None
        if key is not None:
            with self._history_lock:
                if key in self._history_cache:
                    self._history_cache.move_to_end(key)
                    return self._copy_snapshots(self._history_cache[key])
        snapshots = sorted((snapshot for account in accounts for snapshot in self._saved_account(account, selected, stamps)),
                           key=lambda item:item['pulled_at'], reverse=True)
        if key is not None and revision == self._saved_revision():
            with self._history_lock:
                self._history_cache[key] = snapshots
                self._history_cache.move_to_end(key)
                if len(self._history_cache) > 8:
                    self._history_cache.popitem(last=False)
        return self._copy_snapshots(snapshots)

    def _accounts(self):
        if self.public_board is None:
            return self._paid_accounts()
        try:
            paid = self._paid_accounts() if self.api is not None else []
        except DataSourceError:
            paid = []
        return [self.public_board.account, *paid]

    def _paid_accounts(self):
        configured = getattr(self.api, 'account_ids', None)
        accounts = configured() if callable(configured) else None
        if isinstance(accounts, (list, tuple)) and accounts and all(isinstance(a,str) for a in accounts):
            return list(dict.fromkeys(accounts))
        return [self.api.account_id()]

    @staticmethod
    def _paying_account(response, default):
        account = getattr(response, 'odds_account_id', None)
        return account if isinstance(account,str) and account else default

    @staticmethod
    def _attempt_audits(response, audit, *, failed=False):
        attempts = getattr(response, 'odds_attempts', [])
        if not isinstance(attempts,list):return []
        if failed and attempts and attempts[-1]['account'] == audit['account']:
            attempts = attempts[:-1]  # The terminal failed request is audit itself.
        return [{**audit, 'usage_id':audit['usage_id']+f':quota:{i}', 'account':attempt['account'],
                 'headers':attempt['headers'], 'status':attempt['status']}
                for i,attempt in enumerate(attempts)]

    @staticmethod
    def _copy_snapshots(snapshots):
        # Quote rows are independent; the archived raw response stays read-only.
        return [{**snapshot, 'rows': [dict(row) for row in snapshot['rows']]} for snapshot in snapshots]

    def _saved_revision(self, *, stamps=None):
        if not isinstance(self.usage_log, ApiUsageLog):
            return None
        paths = [self.path, Path(str(self.path) + '-wal'), Path(str(self.path) + '-journal'),
                 self.usage_log.path, *sorted(self.csv_directory.glob(f'{self.sport.lower()}_*.csv'))]
        revision = []
        try:
            for path in paths:
                try:
                    stamp = self._file_stamp(path)
                    revision.append((str(path), *stamp))
                    if stamps is not None:
                        stamps[path] = stamp
                except FileNotFoundError:
                    revision.append((str(path), None))
        except OSError:
            return None  # Let the normal reader report export/log access errors.
        return tuple(revision)

    def _saved_account(self, account, selected, stamps):
        saved = {}
        with closing(self._connect()) as db:
            scope = '' if selected is None else f" AND game_id IN ({','.join('?' for _ in selected)})"
            failed = db.execute(f"SELECT payload FROM {self.table} WHERE account = ? AND state = 'failed' AND payload IS NOT NULL",
                                (account,)).fetchall()
            rows = db.execute(f"SELECT game_id, payload FROM {self.table} WHERE account = ? AND state = 'done'{scope} ORDER BY pulled_at DESC",
                              (account, *(sorted(selected) if selected is not None else ())))
            for game_id, payload in rows:
                if selected is None or game_id in selected:
                    snapshot = json.loads(payload)
                    self._export_csv(snapshot, account)  # Also exports earlier SQLite-only pulls.
                    saved[(game_id, snapshot["pulled_at"])] = snapshot
        for path in self.csv_directory.glob(f"{self.sport.lower()}_*.csv"):
            try:
                snapshot = self._read_csv(path, account=account, selected=selected, stamps=stamps)
                if snapshot is not None:
                    snapshot = {key: value for key, value in snapshot.items() if key != "account_id"}
                    saved[(snapshot["game_id"], snapshot["pulled_at"])] = snapshot
            except (OSError, ValueError, KeyError, StopIteration, TypeError, csv.Error):
                continue
        snapshots = sorted(saved.values(), key=lambda item: item["pulled_at"], reverse=True)
        if self.public_board and account == self.public_board.account:
            return snapshots
        try:
            attempts = []
            for (audit,) in failed:
                entry = json.loads(audit)
                attempts.extend(entry.pop('attempts', []))
                attempts.append(entry)
            if isinstance(self.usage_log, ApiUsageLog):
                self.usage_log.import_snapshots(snapshots, account, failed_attempts=attempts)
            else:
                for snapshot in snapshots:
                    self.usage_log.import_snapshot(snapshot, account)
                for entry in attempts:
                    self.usage_log.record(**entry)
        except (OSError, ValueError, csv.Error):
            raise DataSourceError("Saved markets are available, but the API credit log could not be updated. Check data/API Log folder access and CSV format; do not pull again to repair the log.") from None
        return snapshots

    def latest(self, game_ids):
        saved = {}
        for snapshot in self._saved(set(map(str, game_ids))):
            saved.setdefault(snapshot["game_id"], snapshot)
        return saved

    def history(self, game_id):
        return self._saved({str(game_id)})

    def saved_snapshot(self, game_id, selection):
        """Read a selected export directly, with a fallback for older snapshots."""
        game_id = str(game_id)
        prefix = self.sport.lower() + "_"
        if (isinstance(selection, str) and selection.startswith(prefix) and selection.endswith(".csv")
                and "/" not in selection and "\\" not in selection and ":" not in selection):
            try:
                for account in self._accounts():
                    snapshot = self._read_csv(self.csv_directory / selection, account=account, selected={game_id})
                    if snapshot is not None:
                        result = self._copy_snapshots([snapshot])[0]
                        result.pop("account_id", None)
                        return result
            except (OSError, ValueError, KeyError, StopIteration, TypeError, csv.Error):
                # SQLite can still have a complete pull when its export is missing or unreadable.
                pass
            except DataSourceError:
                return None
        return next((item for item in self.history(game_id)
                     if selection in {item.get("csv_file"), item["pulled_at"]}), None)

    def export_existing(self):
        """Backfill CSVs for completed pulls without making any API requests."""
        return len(self._saved(None))

    def pull(self, game, request_id):
        if self.bookmaker == "draftkings":
            return self.pull_public(game)
        try:
            return self.pull_paid(game, request_id)
        except (NoEvent, NoMarkets) as exc:
            if not self.public_board:
                raise
            try:
                return self.pull_public(game)
            except DataSourceError as public_error:
                raise DataSourceError(f"{exc} {public_error}") from None

    def pull_public(self, game):
        label = SPORTSBOOK_NAMES[self.bookmaker]
        if not self.public_board:
            raise DataSourceError(f"No public game lines configured for {label}.")
        try:
            events = self.public_board.events()
            try:
                event = match_event(events, game, self.sport_key)
            except NoEvent:
                raise DataSourceError(f"No public {label} lines for this matchup yet. Check again closer to game time.") from None
            payload = self.public_board.lines(event, game)
            package = sportsbook_markets({})
            snapshot = snapshot_data(payload, event, game["id"], {}, package,
                                     self.sport, bookmaker_key=self.bookmaker)
            # The quote timestamp stays stable when another click sees the same file.
            updated = max(row["updated"] for row in snapshot["rows"])
            snapshot.update(source=PUBLIC_SOURCE, cost=0, retrieved_at=snapshot["pulled_at"],
                            pulled_at=datetime.fromisoformat(updated).isoformat(timespec="microseconds"),
                            game={key: value for key, value in game.items() if key != "token"},
                            raw_response=payload, notices=["Public game lines only · odds-fetcher · 0 API credits"])
            if snapshot["missing"]:
                names = ", ".join(package[key][1] for key in snapshot["missing"])
                snapshot["notices"].append("Missing or stale game lines · " + names)
            self._export_csv(snapshot, self.public_board.account)
            return snapshot
        except DataSourceError as exc:
            raise DataSourceError(f"{exc} No {label} API credits used.") from None
        except OSError:
            raise DataSourceError(f"Could not save the public game lines. Check folder access. No {label} API credits used.") from None

    def pull_paid(self, game, request_id):
        """Request the full package only after an explicit credit-bearing action."""
        if self.api is None:
            raise DataSourceError("Configure The Odds API to pull full markets. Free game lines need no key.")
        account = self.api.account_id()
        # Preserve existing NFL click identities; other sports get a namespace.
        namespace = "" if self.sport == "NFL" else self.sport + ":"
        if self.bookmaker != 'fanduel':
            namespace = self.bookmaker+':'+namespace
        request_key = hashlib.sha256((account + ":" + namespace + str(request_id)).encode()).hexdigest()
        with self._lock, closing(self._connect()) as db:
            previous = db.execute(f"SELECT state, payload, error, account FROM {self.table} WHERE request_id = ?", (request_key,)).fetchone()
            if previous:
                if previous[0] == "done":
                    snapshot = json.loads(previous[1])
                    self._export_csv(snapshot, previous[3])
                    self.usage_log.import_snapshot(snapshot, previous[3])
                    return snapshot
                raise DataSourceError(previous[2] or "This pull was already submitted. It will not be repeated automatically.")
            response = self.api.get(f"sports/{self.sport_key}/events")
            try:
                events = response.json()
                if not isinstance(events, list):
                    raise ValueError("Expected events")
            except (ValueError, TypeError):
                raise DataSourceError("The Odds API returned an invalid event list. No odds request was sent.") from None
            event = match_event(events, game, self.sport_key)
            # Reserve the click before the paid request, including across app restarts.
            # A timed-out response is never automatically resubmitted and recharged.
            with db:
                claimed = db.execute(f"INSERT OR IGNORE INTO {self.table} VALUES (?, ?, ?, 'pending', ?, NULL, NULL)",
                                     (request_key, account, str(game["id"]), datetime.now(timezone.utc).isoformat())).rowcount
            if not claimed:
                raise DataSourceError("This pull was already submitted. No second odds request was sent.")
            taken = datetime.now(timezone.utc).isoformat(timespec="microseconds")
            paid_headers = {}
            paid_response = None
            try:
                response = self.api.get(f"sports/{self.sport_key}/events/{event['id']}/odds", params={
                    "bookmakers": self.bookmaker, "markets": ",".join(self.markets), "oddsFormat": "american", "dateFormat": "iso"})
                account = self._paying_account(response, account)
                paid_response = response
                paid_headers = response.headers
                try:
                    payload = response.json()
                except ValueError:
                    raise DataSourceError("The odds response was invalid. It was not retried; check account usage before pulling again.") from None
                snapshot = snapshot_data(payload, event, game["id"], response.headers, self.markets, self.sport, bookmaker_key=self.bookmaker)
                if self.bookmaker == "fanduel" and self.public_board and not any(row['odds'] is not None for row in snapshot["rows"]):
                    # Audit the empty response without replacing the last usable snapshot.
                    if snapshot["cost"] == 0:
                        raise NoMarkets("No FanDuel alternates or props returned yet.")
                    raise DataSourceError("No FanDuel prices returned. Check API usage before pulling again.")
                snapshot["pulled_at"] = taken
                snapshot["usage_log_id"] = request_key
                snapshot['api_account_id'] = account
                snapshot["game"] = {key: value for key, value in game.items() if key != "token"}
                snapshot["raw_response"] = payload
                audit = dict(usage_id=request_key, account=account, sport=self.sport, game_id=game['id'],
                             event_id=event['id'],home_team=event['home_team'],away_team=event['away_team'],
                             game_start=event['commence_time'],timestamp=taken,markets=list(self.markets))
                snapshot['usage_attempts'] = self._attempt_audits(response,audit)
            except DataSourceError as exc:
                if paid_response is not None and not hasattr(exc,'odds_attempts'):
                    exc.odds_attempts = getattr(paid_response,'odds_attempts',[])
                account = self._paying_account(exc, account)
                audit = dict(usage_id=request_key, account=account, sport=self.sport, game_id=game["id"],
                             event_id=event["id"], home_team=event["home_team"], away_team=event["away_team"],
                             game_start=event["commence_time"], timestamp=taken, markets=list(self.markets),
                             headers=dict(getattr(exc, "usage_headers", paid_headers)), status="Failed / not saved")
                if getattr(exc,'no_request_sent',False):
                    audit.update(cost=0,status='Credits exhausted / no odds request sent')
                attempts = self._attempt_audits(exc,audit,failed=True)
                stored_audit = {**audit,'attempts':attempts}
                with db:
                    db.execute(f"UPDATE {self.table} SET state = 'failed', account = ?, payload = ?, error = ? WHERE request_id = ?",
                               (account,json.dumps(stored_audit), str(exc), request_key))
                try:
                    for attempt in attempts:self.usage_log.record(**attempt)
                    self.usage_log.record(**audit)
                except (OSError, ValueError, csv.Error):
                    raise DataSourceError(f"{exc} The API usage log could not be written. Check data/API Log access; do not retry this pull to repair the log.") from None
                raise
            with db:
                db.execute(f"UPDATE {self.table} SET state = 'done', account = ?, pulled_at = ?, payload = ? WHERE request_id = ?",
                           (account,snapshot["pulled_at"], json.dumps(snapshot), request_key))
            try:
                self._export_csv(snapshot, account)
                for attempt in snapshot['usage_attempts']:self.usage_log.record(**attempt)
                self.usage_log.record(usage_id=request_key, account=account, sport=self.sport, game_id=game["id"],
                                      event_id=event["id"], home_team=event["home_team"], away_team=event["away_team"],
                                      game_start=event["commence_time"], timestamp=taken, markets=list(self.markets),
                                      headers=paid_headers)
            except (OSError, ValueError, csv.Error):
                raise DataSourceError("The snapshot is saved in the local database, but CSV export or API logging failed. Check data/market_data and data/API Log access; reopen the page to repair without another pull.") from None
            return snapshot

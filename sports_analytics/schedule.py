"""Public ESPN schedules, cached by sport and day independently of historical data."""

from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sqlite3

from .data import DataSourceError, HttpClient
from .display_time import EASTERN
from .cache_refresh import RefreshQueue

ROUTES = {"NBA": "basketball/nba", "NFL": "football/nfl", "NCAAF": "football/college-football"}
SCHEDULE_LINKS = {sport: f"https://www.espn.com/{route.split('/')[-1]}/schedule" for sport, route in ROUTES.items()}
FANDUEL_LINKS = {"NBA": "https://sportsbook.fanduel.com/navigation/nba",
                 "NFL": "https://sportsbook.fanduel.com/navigation/nfl",
                 "NCAAF": "https://sportsbook.fanduel.com/navigation/ncaaf"}


@dataclass
class Schedule:
    games: list[dict]
    fetched_at: str
    stale_days: list[str]
    failed_days: list[str]
    updating: bool = False


def scheduled_games(events, now, end):
    """Use designated away/home teams; exclude live, final, canceled, and postponed games."""
    games = {}
    for event in events:
        try:
            competition = event["competitions"][0]
            status = competition.get("status", event.get("status", {})).get("type", {})
            if status.get("state") != "pre" or status.get("completed") or status.get("name") in {
                    "STATUS_CANCELED", "STATUS_CANCELLED", "STATUS_POSTPONED", "STATUS_SUSPENDED"}:
                continue
            start = datetime.fromisoformat(competition.get("date", event["date"]).replace("Z", "+00:00"))
            if start.tzinfo is None:
                continue
            start = start.astimezone(timezone.utc)
            if not now <= start < end:
                continue
            teams = {team["homeAway"]: team for team in competition["competitors"]}
            def side(key):
                team = teams[key]["team"]
                return {"name": team["displayName"], "abbreviation": team.get("abbreviation", ""),
                        **({'id':str(team['id'])} if team.get('id') else {})}
            venue = competition.get("venue") or {}
            address = venue.get("address") or {}
            games[str(event["id"])] = {
                "id": str(event["id"]), "start": start.isoformat(), "away": side("away"), "home": side("home"),
                "time_tbd": competition.get("timeValid") is False or status.get("name") == "STATUS_SCHEDULED_TBD",
                "venue": venue.get("fullName") or "Venue to be announced",
                "venue_details": {key:venue[key] for key in ('id','fullName','address','indoor','latitude','longitude') if key in venue},
                "location": ", ".join(str(address[key]) for key in ("city", "state", "country") if address.get(key)),
                "neutral": bool(competition.get("neutralSite")),
            }
        except (KeyError, IndexError, TypeError, ValueError, AttributeError):
            # A single incomplete listing must not hide the rest of the schedule.
            continue
    return sorted(games.values(), key=lambda game: (game["start"], game["id"]))


class ScheduleService:
    def __init__(self, path, ttl_minutes=5, workers=4,background=False):
        self.path = Path(path)
        self.ttl = timedelta(minutes=ttl_minutes)
        self.workers = workers
        self.background=background
        self._refresh=RefreshQueue(workers=workers)

    def _day(self, sport, day, now, refresh, local_first, saved):
        key = f"{sport}:{day:%Y%m%d}"
        cached = None
        if saved:
            try:
                stamp = datetime.fromisoformat(saved[0])
                cached = json.loads(saved[1])
                if not isinstance(cached, list):
                    cached = None
                elif not refresh and now - stamp < self.ttl:
                    state = self._refresh.state(key) if local_first else {}
                    return cached, saved[0], bool(state.get("error")), bool(state.get("pending"))
            except (ValueError, TypeError):
                cached = None
        if local_first or not refresh and cached is not None and self.background:
            def update():
                _, _, stale, _ = self._day(sport, day, now, True, False, saved)
                if stale:raise DataSourceError('ESPN refresh failed; saved schedules are still available.')
            state = self._refresh.request(key, update, force=refresh)
            # The worker may finish after our local read. Poll once more to
            # pick up its data even if the queue already reports completion.
            pending = not state['error']
            if cached is not None:
                return cached, saved[0], bool(state['error']), pending
            return [], None, bool(state['error']), pending
        try:
            # The public feed supports single dates; date ranges may return HTTP 400.
            params = {"dates": day.strftime("%Y%m%d"), "limit": 1000}
            if sport == "NCAAF":
                params["groups"] = 80  # All FBS conferences, including unranked teams.
            payload = HttpClient().json(f"https://site.api.espn.com/apis/site/v2/sports/{ROUTES[sport]}/scoreboard", params=params)
            events = payload["events"]
            if not isinstance(events, list):
                raise TypeError("Expected an event list")
        except (DataSourceError, KeyError, TypeError) as exc:
            if cached is not None:
                return cached, saved[0], True, False
            raise DataSourceError("The ESPN schedule could not be loaded. Refresh to retry.") from exc
        stamp = now.isoformat(timespec="seconds")
        with closing(sqlite3.connect(self.path, timeout=30)) as db, db:
            db.execute("INSERT OR REPLACE INTO schedules VALUES (?, ?, ?)", (key, stamp, json.dumps(events)))
        return events, stamp, False, False

    def _cached_days(self, keys, saved_only):
        placeholders = ",".join("?" for _ in keys)
        if saved_only:
            if not self.path.is_file():
                raise DataSourceError("No saved schedule yet.")
            connection = sqlite3.connect(self.path.resolve().as_uri() + "?mode=ro", uri=True, timeout=.05)
        else:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            connection = sqlite3.connect(self.path, timeout=30)
        with closing(connection) as db, db:
            if not saved_only:
                db.execute("CREATE TABLE IF NOT EXISTS schedules (key TEXT PRIMARY KEY, fetched_at TEXT, payload TEXT)")
            return {key: (stamp, payload) for key, stamp, payload in db.execute(
                f"SELECT key, fetched_at, payload FROM schedules WHERE key IN ({placeholders})", keys)}

    def near_start(self, sport, start, *, refresh=False):
        """Match exchange events using just the relevant Eastern scoreboard date(s)."""
        if sport not in ROUTES or start.tzinfo is None:
            raise ValueError('A sport and timestamped game start are required.')
        now = datetime.now(timezone.utc)
        window = timedelta(minutes=90)
        lower, upper = start-window, start+window
        days = sorted({moment.astimezone(EASTERN).date() for moment in (lower,upper)})
        keys = [f"{sport}:{day:%Y%m%d}" for day in days]
        saved = self._cached_days(keys, False)
        events, pending = [], False
        for day, key in zip(days,keys):
            daily, _, _, updating = self._day(sport,day,now,refresh,True,saved.get(key))
            events.extend(daily)
            pending |= updating
        return scheduled_games(events, lower, upper), pending

    def load(self, sport, days=7, refresh=False, now=None, *, local_first=False, saved_only=False):
        if sport not in ROUTES or days not in (7, 14):
            raise ValueError("Choose NBA, NFL, or NCAAF and a 7- or 14-day schedule.")
        now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
        # Keep whole Eastern calendar days, including evening games after midnight UTC.
        dates = [now.astimezone(EASTERN).date() + timedelta(days=offset) for offset in range(-1, days)]
        end = datetime.combine(dates[-1] + timedelta(days=1), datetime.min.time(), EASTERN).astimezone(timezone.utc)
        # Fetch today's games first. Yesterday is still read for events near a date boundary.
        dates = dates[1:] + dates[:1]
        keys = [f"{sport}:{day:%Y%m%d}" for day in dates]
        saved = self._cached_days(keys, saved_only)
        events, stamps, stale, failed, updating_days = [], [], [], [], []
        def collect(day, result):
            day = day.isoformat()
            daily, stamp, was_stale, pending = result
            if pending:
                updating_days.append(day)
            if stamp is None:
                if not pending:
                    failed.append(day)
                return
            events.extend(daily)
            stamps.append(stamp)
            if was_stale:
                stale.append(day)

        if saved_only:
            # Read the same Eastern window as the live view without starting I/O.
            for day, key in zip(dates, keys):
                try:
                    stamp, payload = saved[key]
                    daily = json.loads(payload)
                    age = now - datetime.fromisoformat(stamp)
                    if not isinstance(daily, list):
                        raise ValueError
                    collect(day, (daily, stamp, not timedelta(0) <= age < self.ttl, False))
                except (KeyError, TypeError, ValueError):
                    failed.append(day.isoformat())
        elif local_first:
            for day, key in zip(dates, keys):
                collect(day, self._day(sport, day, now, refresh, True, saved.get(key)))
        else:
            with ThreadPoolExecutor(max_workers=self.workers) as pool:
                tasks = {pool.submit(self._day, sport, day, now, refresh, False, saved.get(key)): day
                         for day, key in zip(dates, keys)}
                for task in as_completed(tasks):
                    day = tasks[task]
                    try:
                        collect(day, task.result())
                    except DataSourceError:
                        failed.append(day.isoformat())
        if len(failed) == len(dates):
            raise DataSourceError("Upcoming games could not be loaded from ESPN. Check connectivity and refresh to retry.")
        updating=bool(updating_days) or any(self._refresh.pending(f'{sport}:{day:%Y%m%d}') for day in dates)
        return Schedule(scheduled_games(events, now, end), min(stamps, default=''), sorted(stale), sorted(failed), updating)

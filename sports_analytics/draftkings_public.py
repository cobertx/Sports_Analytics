"""Read pregame sportsbook game lines from a static, public league file."""

from datetime import datetime, timedelta, timezone
import json
from threading import Lock
from time import monotonic

import requests

from .data import DataSourceError


PUBLIC_SOURCE = "odds-fetcher"
GAME_LINES = ("h2h", "spreads", "totals")
MAX_AGE = timedelta(minutes=30)
MAX_BYTES = 8 * 1024 * 1024


def _download(sport):
    url = f"https://raw.githubusercontent.com/kevbowl/odds-fetcher/main/odds/{sport.lower()}.json"
    for attempt in range(2):
        try:
            with requests.get(url, timeout=(3, 6), allow_redirects=False, stream=True) as response:
                if response.status_code != 200:
                    break
                data = bytearray()
                for chunk in response.iter_content(65536):
                    data.extend(chunk)
                    if len(data) > MAX_BYTES:
                        raise ValueError
                events = json.loads(data)
                if isinstance(events, list) and all(isinstance(item, dict) for item in events):
                    return events
                break
        except (requests.ConnectionError, requests.Timeout):
            if attempt == 0:
                continue
        except (requests.RequestException, ValueError, RecursionError):
            break
    raise DataSourceError("The public game lines file is unavailable. Try again later.")


def _utc(value):
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError
    return parsed.astimezone(timezone.utc)


def _number(value):
    # Bound untrusted values and reject strings, booleans, infinities and NaNs.
    return type(value) in (int, float) and -1_000_000 <= value <= 1_000_000


def _market(market, book, teams, now):
    key = market["key"]
    updated = _utc(market.get("last_update") or book.get("last_update"))
    if not -timedelta(minutes=2) <= now - updated <= MAX_AGE:
        return None
    outcomes = market["outcomes"]
    if not isinstance(outcomes, list) or len(outcomes) != 2:
        return None
    if {row["name"] for row in outcomes} != ({"Over", "Under"} if key == "totals" else teams):
        return None
    clean = []
    for row in outcomes:
        price = row["price"]
        if not _number(price) or abs(price) < 100 or int(price) != price:
            return None
        outcome = {"name": row["name"], "price": int(price)}
        if key != "h2h":
            if not _number(row["point"]):
                return None
            outcome["point"] = row["point"]
        clean.append(outcome)
    if key == "spreads" and clean[0]["point"] != -clean[1]["point"]:
        return None
    if key == "totals" and not clean[0]["point"] == clean[1]["point"] > 0:
        return None
    return {"key": key, "last_update": updated.isoformat(), "outcomes": clean}


class PublicBoard:
    """Share one download across game clicks, validating each quote again on use."""

    def __init__(self, sport, bookmaker):
        self.sport = sport
        self.bookmaker = bookmaker
        self.account = 'public-' + bookmaker
        self.label = {'draftkings': 'DraftKings', 'fanduel': 'FanDuel'}[bookmaker]
        self._lock = Lock()
        self._expires = 0
        self._events = []

    def events(self):
        with self._lock:
            if monotonic() >= self._expires:
                self._events = _download(self.sport)
                self._expires = monotonic() + 90
            return self._events

    def lines(self, event, game):
        now = datetime.now(timezone.utc)
        try:
            if _utc(event["commence_time"]) <= now or (not game.get("time_tbd") and _utc(game["start"]) <= now):
                raise DataSourceError(f"Free {self.label} lines are available before kickoff or tipoff only.")
            teams = {event["home_team"], event["away_team"]}
            book, = [b for b in event["bookmakers"] if b.get("key") == self.bookmaker]
            markets = book["markets"]
            if not isinstance(markets, list):
                raise ValueError
        except (KeyError, AttributeError, TypeError, ValueError, OverflowError):
            raise DataSourceError(f"No matching {self.label} prices in the public file for this game.") from None
        prices = {}
        for market in markets:
            try:
                key = market["key"]
                if key in GAME_LINES and key not in prices:
                    line = _market(market, book, teams, now)
                    if line:
                        prices[key] = line
            except (KeyError, AttributeError, TypeError, ValueError, OverflowError):
                continue
        if not prices:
            raise DataSourceError(f"No valid {self.label} game lines updated in the last 30 minutes. Try again later.")
        return {"id": event["id"], "bookmakers": [{"key": self.bookmaker, "markets": list(prices.values())}]}

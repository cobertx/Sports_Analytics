"""Connect saved game identities to cached, reproducible PPP estimates."""

from dataclasses import asdict
from collections import OrderedDict
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import threading

from models.Game_Outcome.PPP.PPP import PPPError, PPPForecast, PPPModel
from models import season_weights
from models.replay import input_digest
from .data import DataSourceError
from .nfl_markets import NFL_TEAM_CODES
from .nfl_model_data import NflModelData
from .result_cache import load_json, save_json

MODEL_VERSION = 1


class PPPMarketService:
    method = "PPP"
    forecast_class = PPPForecast
    model_version = MODEL_VERSION
    sport = "NFL"
    team_codes = NFL_TEAM_CODES
    season_start_month = 3
    input_patterns = ("team_games_*.csv",)

    def __init__(self, data=None, model=None):
        self.data = data or NflModelData()
        self.model = model or PPPModel()
        self._lock = threading.Lock()
        self._ready = threading.Condition(self._lock)
        self._pending = set()
        self._prepare_lock = threading.Lock()
        self._memory = OrderedDict()

    def forecast(self, snapshot):
        try:
            home, away = self.team_codes[snapshot["home_team"]], self.team_codes[snapshot["away_team"]]
            pulled = datetime.fromisoformat(snapshot["pulled_at"].replace("Z", "+00:00"))
            kickoff = datetime.fromisoformat(snapshot["commence_time"].replace("Z", "+00:00"))
            if pulled.tzinfo is None or kickoff.tzinfo is None:
                raise ValueError("Timezone required")
            cutoff = min(pulled, kickoff).astimezone(timezone.utc)
        except (KeyError, ValueError, TypeError, AttributeError):
            raise DataSourceError(f"{self.method} requires recognized {self.sport} teams and timestamped saved game information.") from None
        # Refresh/prepare before checking either forecast cache. A fixed quote
        # cutoff must not conceal newly downloaded or corrected earlier results.
        season = cutoff.year - (cutoff.month < self.season_start_month)
        with self._prepare_lock:
            prepare = getattr(self.data, 'prepare_for_forecast', self.data.prepare)
            frame, notices = prepare([season - 1, season])
        identity = {"version": self.model_version, "home": home, "away": away, "as_of": cutoff.isoformat(),
                    "input_sha256": input_digest(frame),
                    "season_weighting": hashlib.sha256(Path(season_weights.__file__).read_bytes()).hexdigest(),
                    "config": asdict(self.model.config), "neutral": bool(snapshot.get("game", {}).get("neutral", False))}
        key = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
        with self._ready:
            self._ready.wait_for(lambda: key not in self._pending)
            if key in self._memory:
                self._memory.move_to_end(key)
                return self._memory[key]
            self._pending.add(key)
        try:
            forecast = self._forecast(snapshot, identity, key, pulled, kickoff, cutoff, (frame,notices))
            with self._ready:
                self._memory[key] = forecast
                self._memory.move_to_end(key)
                while len(self._memory)>32:self._memory.popitem(last=False)
            return forecast
        finally:
            with self._ready:
                self._pending.remove(key)
                self._ready.notify_all()

    def _forecast(self, snapshot, identity, key, pulled, kickoff, cutoff, prepared):
        path = self.data.directory / "forecasts" / f"{self.method.lower()}_{key}.json"
        saved = load_json(path,self.data.directory,identity)
        if saved is not None:
            try:
                forecast = self.forecast_class(**saved["forecast"])
                if saved["identity"] == identity:
                    return forecast
            except (OSError, ValueError, TypeError, KeyError):
                pass
        try:
            # Preparation may refresh shared source files. Only that step
            # is serialized; independent game fits and cache hits can run.
            frame, notices = prepared
            forecast = self.model.predict(frame, identity['home'], identity['away'], cutoff.isoformat(), neutral=identity["neutral"])
        except (PPPError, DataSourceError, OSError, ValueError) as exc:
            raise DataSourceError(f"{self.method} estimate unavailable. {exc}") from None
        forecast.diagnostics["source_notices"] = notices
        forecast.diagnostics["snapshot_after_kickoff"] = pulled > kickoff
        forecast.diagnostics["prepared_at"] = datetime.now(timezone.utc).isoformat()
        games = getattr(frame, 'games', frame)
        years = {str(year) for year in games['season'].dropna().astype(int)} if 'season' in games else set()
        forecast.diagnostics["input_files"] = [
            {"file": source.name, "sha256": hashlib.sha256(source.read_bytes()).hexdigest()}
            for source in sorted({source for pattern in self.input_patterns for source in self.data.directory.glob(pattern)})
            if years.intersection(source.name.split('.')[0].split('_'))]
        if not save_json(path,{"identity":identity,"forecast":asdict(forecast)},self.data.directory):
            forecast.diagnostics["source_notices"].append("This estimate could not be archived; check modeling-folder access.")
        return forecast

"""NBA event-based EPV and opponent-adjusted EPA / normal-score baseline.

Fits expected remaining possession points from pre-action context. Starting
EPV plus signed possession residual ratings projects pregame efficiency; actual
future lineups, action outcomes and target pace never enter a prediction.
"""

from dataclasses import dataclass, replace
from hashlib import sha256
import math

import numpy as np
import pandas as pd

if __name__ == "__main__":
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from models.league_fit import LatestFit
from models.replay import (CalibrationRows, FoldTeamStats, NBAReplay, cached_calculation,
                           fingerprint, calibration_tail, input_digest)
from sports_analytics.history_freshness import using_saved_nba_history
from models.season_weights import calendar_weights
from models.Game_Outcome.PPP.PPP import PPPError
from models.Game_Outcome.PPP.NBA_PPP import NBAPPPConfig, NBAPPPForecast, NBAPPPModel, held_games

FEATURES = ("intercept", "clock", "quarter_2", "quarter_3", "quarter_4", "overtime",
            "elapsed", "offensive_rebounds", "points_so_far", "start_made", "start_missed",
            "start_turnover", "start_timeout", "previous_shot", "previous_rebound",
            "previous_turnover", "previous_free_throw")


def state_features(period, clock, elapsed, rebounds, points_so_far, start_type, previous_action):
    """All arguments are observed before the action whose remaining points are labeled."""
    previous = str(previous_action).lower().replace(" ", "")
    return np.asarray([1., clock / (720 if period <= 4 else 300), period == 2, period == 3,
                       period == 4, period > 4, elapsed / 24, rebounds, points_so_far / 3,
                       start_type == "OffMadeShot", start_type == "OffMissedShot",
                       start_type == "OffLiveBallTurnover", start_type == "OffTimeout",
                       "shot" in previous, "rebound" in previous,
                       "turnover" in previous or "steal" in previous, "freethrow" in previous], dtype=float)


def expected_possession_value(features, coefficients):
    """Nonnegative remaining-points estimate for an observed pre-action state."""
    value = float(np.asarray(features, dtype=float) @ np.asarray(coefficients, dtype=float))
    if not math.isfinite(value):
        raise PPPError("NBA state-value inputs must be finite.")
    return max(0., value)


@dataclass(frozen=True)
class NBAEPAConfig(NBAPPPConfig):
    state_ridge: float = 50
    team_ridge: float = 200

    def __post_init__(self):
        super().__post_init__()
        if not all(math.isfinite(x) and x > 0 for x in (self.state_ridge, self.team_ridge)):
            raise PPPError("NBA EPV regularization must be positive and finite.")


@dataclass
class NBAEPAForecast(NBAPPPForecast):
    """NBA full-game spread/total settlement using independently fitted EPV means."""


class NBAEPAModel(NBAPPPModel):
    def __init__(self, config=None):
        super().__init__(config or NBAEPAConfig())
        self._league_fit = LatestFit()

    def _fit_epv(self, history, dataset, as_of):
        if history.game_id.nunique() < self.config.minimum_training_games:
            raise PPPError("Not enough reconciled NBA games for EPA/EPV.")
        unique = history.drop_duplicates("game_id").set_index("game_id")
        # One index lookup keeps the original state-array order for both
        # reductions, including when only a subset has been published.
        positions = unique.index.get_indexer(dataset.game_ids)
        indices = np.flatnonzero(positions >= 0)
        if len(indices) != len(unique):
            raise PPPError("NBA EPV state statistics are missing for training games.")
        games = unique.iloc[positions[indices]]
        weights = calendar_weights(games, as_of, self.config.half_life_days, 'NBA', self.config.prior_season_weight).to_numpy()
        penalty = np.full(len(FEATURES), self.config.state_ridge)
        penalty[0] = 0
        xx = np.einsum("i,ijk->jk", weights, dataset.state_xx[indices])
        xy = np.einsum("i,ij->j", weights, dataset.state_xy[indices])
        state_beta = np.linalg.solve(xx + np.diag(penalty), xy)
        teams = sorted(set(history.team.unique()) | set(history.opponent.unique()))
        mapping, n = {team: i for i, team in enumerate(teams)}, len(teams)
        x = np.zeros((len(history), 2 + 2*n))
        x[:, 0] = 1
        x[:, 1] = (history.is_home.to_numpy()*2 - 1) / 2
        x[np.arange(len(history)), 2 + history.team.map(mapping).to_numpy()] = 1
        x[np.arange(len(history)), 2 + n + history.opponent.map(mapping).to_numpy()] = 1
        start = history[["start_"+name for name in FEATURES]].to_numpy(float)
        baseline = start @ state_beta
        if not np.isfinite(baseline).all() or (baseline <= 0).any():
            raise PPPError("NBA EPV starting-possession baselines must be positive and finite.")
        # Sum of reward + V(next)-V(before) telescopes to possession points
        # minus initial EPV. The response therefore has expected-points units.
        residual = history.offensive_points.to_numpy() / history.offensive_possessions.to_numpy() - baseline
        w = calendar_weights(history, as_of, self.config.half_life_days, 'NBA', self.config.prior_season_weight).to_numpy()
        w = w * history.offensive_possessions.to_numpy()
        ridge = np.full(x.shape[1], self.config.team_ridge)
        ridge[0], ridge[1] = 0, self.config.team_ridge / 10
        team_beta = np.linalg.solve(x.T @ (w[:, None]*x) + np.diag(ridge), x.T @ (w*residual))
        for first in (2, 2+n):
            center = team_beta[first:first+n].mean()
            team_beta[first:first+n] -= center
            team_beta[0] += center
        return {"state_beta": state_beta, "team_beta": team_beta, "teams": mapping}

    def _team_stats(self, history, as_of):
        weights = calendar_weights(history, as_of, self.config.half_life_days, 'NBA', self.config.prior_season_weight)
        return FoldTeamStats(history, row_weights=weights.to_numpy(), float_values=True)

    def _epv_means(self, history, fitted, home, away, as_of, neutral=False, *, stats=None):
        stats = stats if stats is not None else self._team_stats(history, as_of)
        own = {team: stats.rows(team) for team in (home, away)}
        if home == away or any(len(frame) < self.config.minimum_team_games for frame in own.values()):
            raise PPPError("Both NBA teams need enough reconciled prior games for EPA/EPV.")
        average = stats.average
        pace = float(np.mean([average(home, "offensive_possessions"), average(home, "defensive_possessions"),
                              average(away, "offensive_possessions"), average(away, "defensive_possessions")]))
        league_extra = float(average(FoldTeamStats.LEAGUE, "additional_points"))
        means, details = [], {}
        n, beta, mapping = len(fitted["teams"]), fitted["team_beta"], fitted["teams"]
        for team, opponent, sign in [(home, away, 1), (away, home, -1)]:
            frame = own[team]
            # Project starting context from earlier own/offensive and opposing
            # defensive possession contexts. No future actual context/pace is used.
            start = (average(team, tuple("start_"+x for x in FEATURES)) +
                     average(opponent, tuple("def_start_"+x for x in FEATURES))) / 2
            baseline = float(start @ fitted["state_beta"])
            if not math.isfinite(baseline) or baseline <= 0:
                raise PPPError("NBA EPV projected starting value is invalid.")
            advantage = float(beta[0] + beta[2+mapping[team]] + beta[2+n+mapping[opponent]] +
                              (0 if neutral else sign*beta[1]/2))
            efficiency = baseline + advantage
            if not math.isfinite(efficiency) or efficiency <= 0:
                raise PPPError("NBA EPA/EPV fitted an invalid matchup efficiency.")
            extra = (float(average(team, "additional_points"))*len(frame) + 10*league_extra)/(len(frame)+10)
            means.append(pace*efficiency + extra)
            details[team] = {"expected_possessions": pace, "starting_epv": baseline,
                             "epa_advantage_per_possession": advantage, "expected_points_per_possession": efficiency,
                             "additional_points": extra, "prior_games": len(frame)}
        return np.asarray(means), details

    def _cached_fit_epv(self, history, dataset, cutoff, state_key):
        return cached_calculation(self, 'fit_epv', (history, pd.Timestamp(cutoff).isoformat(), state_key),
                                  lambda: self._fit_epv(history, dataset, cutoff))

    def _validation_fold(self, training, held, cutoff, dataset, state_key):
        fitted = self._cached_fit_epv(training, dataset, cutoff, state_key)
        stats = self._team_stats(training, cutoff)
        errors = []
        for date, (game_id, home, away, home_points, away_points) in zip(held.event_date.iloc[1::2], held_games(held)):
            try:
                means, _ = self._epv_means(training, fitted, home, away, cutoff, stats=stats)
            except PPPError:
                continue
            errors.append({"game_id": game_id, "date": date.isoformat(),
                           "home_error": float(home_points-means[0]), "away_error": float(away_points-means[1])})
        return errors

    def _epv_calibration(self, history, dataset, state_key):
        folds = CalibrationRows(history)
        def evaluate(held):
            cutoff = held.event_date.min()
            # An append can start midway through an ISO week. Keep that
            # week's original training cutoff even for its newest games.
            monday = cutoff.normalize() - pd.Timedelta(days=cutoff.weekday())
            cutoff = folds.events[folds.events.searchsorted(monday)]
            training = folds.before(cutoff)
            if training.game_id.nunique() < self.config.minimum_training_games:
                return []
            return cached_calculation(self, 'epv_validation_fold', lambda: (folds.key(training), folds.key(held), cutoff, state_key),
                lambda: self._validation_fold(training, held, cutoff, dataset, state_key))
        def calculate(rows):
            weeks = rows.event_date.dt.strftime("%G-%V")
            return calibration_tail(rows, weeks, self.config.maximum_calibration_games, evaluate)
        return folds.extend_tail(self, history, calculate, source=state_key)

    def predict(self, dataset, home_team, away_team, as_of, neutral=False):
        history = self._history(dataset.games, as_of)
        matchup = self._prepare_matchups(history, as_of, dataset, self._state_key(dataset))
        return matchup(home_team, away_team, neutral)

    @staticmethod
    def _state_key(dataset):
        states = fingerprint((dataset.game_ids, dataset.state_xx, dataset.state_xy))
        return sha256(repr(states).encode()).digest()

    def prepare_replay(self, dataset):
        """Bind one job's fixed state arrays, varying only eligible game rows."""
        state_key = self._state_key(dataset)
        def prepare(rows, as_of):
            return self._prepare_matchups(rows, as_of, replace(dataset, games=rows), state_key)
        return NBAReplay(self._history, prepare)

    def _prepare_matchups(self, history, as_of, dataset, state_key):
        required = {"offensive_points", "additional_points", "offensive_possessions", "defensive_possessions"} | {prefix+x for prefix in ("start_", "def_start_") for x in FEATURES}
        if not required <= set(history) or not np.isfinite(history[sorted(required)].to_numpy(float)).all():
            raise PPPError("Prepare reconciled NBA EPV states and possession contexts before fitting EPA.")
        def calibration():
            errors = self._epv_calibration(history, dataset, state_key)
            if len(errors) < self.config.minimum_calibration_games:
                raise PPPError(f"NBA EPA needs {self.config.minimum_calibration_games} chronological validation games; found {len(errors)}.")
            return errors

        if using_saved_nba_history():
            key = self.config, input_digest(history), state_key
            errors = [dict(row) for row in self._league_fit.get(key, calibration)]
        else:
            errors = cached_calculation(self, 'epv_calibration', (history, state_key), calibration)
        residuals = np.asarray([[x["home_error"],x["away_error"]] for x in errors])
        covariance = np.cov(residuals, rowvar=False, ddof=1)
        margin_var = covariance[0,0]+covariance[1,1]-2*covariance[0,1]
        total_var = covariance.sum()
        if min(margin_var,total_var) <= 0:
            raise PPPError("NBA EPA validation residuals do not support nonzero score uncertainty.")
        fitted = self._cached_fit_epv(history, dataset, as_of, state_key)
        stats = self._team_stats(history, as_of)
        bias = residuals.mean(axis=0)
        last_game = history.event_date.max().date().isoformat()
        training_games = history.game_id.nunique()
        margin_mae = float(np.abs(residuals[:,0]-residuals[:,1]).mean())
        total_mae = float(np.abs(residuals.sum(axis=1)).mean())

        def matchup(home_team, away_team, neutral=False):
            means, teams = self._epv_means(history, fitted, home_team, away_team, as_of, neutral, stats=stats)
            means += bias.mean() if neutral else bias
            diagnostics = {"method": "NBA event-based EPV ridge / signed possession residuals / normal score-error baseline",
                           "forecast_method": "EPA", "as_of": pd.Timestamp(as_of).isoformat(),
                           "last_game_date": last_game, "training_games": training_games,
                           "validation_games": len(errors), "validation_residuals": [dict(row) for row in errors], "score_covariance": covariance.tolist(),
                           "margin_mae": margin_mae, "total_mae": total_mae, "teams": teams,
                           "epv_features": list(FEATURES), "state_coefficients": fitted["state_beta"].tolist(),
                           "data_quality": dataset.quality,
                           "limitations": "Public event-based EPV research baseline. Normal full-game residuals; no tracking, shot clock, injury/lineup forecast or explicit overtime simulator. Calibration fits are not untouched-future performance."}
            return NBAEPAForecast(home_team, away_team, float(means[0]), float(means[1]), math.sqrt(margin_var), math.sqrt(total_var), diagnostics)
        return matchup


def main():
    import argparse, json
    from dataclasses import asdict
    from datetime import datetime, timezone
    from models.Game_Outcome.EPA.nba_epa_training import NBAEPAData
    from sports_analytics.nfl_model_data import atomic_text
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seasons",nargs="+",type=int,default=[2025])
    parser.add_argument("--home",required=True)
    parser.add_argument("--away",required=True)
    parser.add_argument("--as-of",default=datetime.now(timezone.utc).isoformat())
    args=parser.parse_args()
    data=NBAEPAData()
    dataset,notices=data.prepare(args.seasons)
    result=NBAEPAModel().predict(dataset,args.home,args.away,args.as_of)
    result.diagnostics["source_notices"]=notices
    path=data.directory/"forecasts"/f"epa_{args.home.lower()}_{args.away.lower()}.json"
    atomic_text(path,json.dumps(asdict(result),indent=2))
    print(f"NBA EPA: {args.away} {result.away_mean:.2f}, {args.home} {result.home_mean:.2f}; {path}")


if __name__ == "__main__":
    main()

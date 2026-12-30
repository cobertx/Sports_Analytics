"""Conservative calibration of high-probability, pregame NBA selections.

The training unit is a completed game. All lines in the same game share
one unit of weight, regardless of the number of alternate lines offered.
"""
import math

import numpy as np


MIN_GAMES = 20
MIN_CHECK_GAMES = 10
PRECISION = 16.0  # Gaussian prior on the logit slope, mean 1 and SD 0.25.
EPS = 1e-9


def scale_probability(probability, slope):
    """Temperature scaling preserves order, complements and the 50% midpoint."""
    if not (0 <= probability <= 1 and 0.5 <= slope <= 1):
        raise ValueError('Invalid probability or calibration slope.')
    if slope == 1:
        return probability
    p = min(1 - EPS, max(EPS, probability))
    return 1 / (1 + math.exp(slope * (math.log1p(-p) - math.log(p))))


def fit_slopes(probabilities, outcomes, games):
    """Fit each column by penalized log loss, with no confidence increases."""
    p = np.asarray(probabilities, dtype=float)
    y = np.asarray(outcomes, dtype=float)
    if (p.ndim != 2 or y.shape != (len(p),) or len(games) != len(p)
            or not np.isin(y, [0, 1]).all() or not ((0 <= p) & (p <= 1)).all()):
        raise ValueError('Use one row per settled line and one column per method.')
    slope = np.ones(p.shape[1])
    _, index, count = np.unique(games, return_inverse=True, return_counts=True)
    if len(count) < MIN_GAMES:
        return slope
    w = 1 / count[index, None]
    clipped = np.clip(p, EPS, 1 - EPS)
    x = np.log(clipped) - np.log1p(-clipped)
    # The objectives are convex and separable. Bound each slope so a small
    # archive can neither amplify confidence nor reverse the likely side.
    for _ in range(12):
        fitted = 1 / (1 + np.exp(-x * slope))
        gradient = (w * x * (fitted - y[:, None])).sum(axis=0) + PRECISION * (slope - 1)
        curvature = (w * x**2 * fitted * (1 - fitted)).sum(axis=0) + PRECISION
        updated = np.clip(slope - gradient / curvature, 0.5, 1)
        if np.allclose(updated, slope, rtol=0, atol=1e-12):
            return updated
        slope = updated
    return slope


def _loss_delta(p, q, y):
    """Changes in Brier score and log loss. Negative means an improvement."""
    p_log = np.clip(p, EPS, 1 - EPS)
    q_log = np.clip(q, EPS, 1 - EPS)
    return np.column_stack(((q - y)**2 - (p - y)**2,
                            np.where(y, np.log(p_log / q_log),
                                     np.log((1 - p_log) / (1 - q_log)))))


def _validation(scored):
    changes = scored[scored.tested].groupby('game')[['brier_delta', 'log_delta']].mean()
    if len(changes) >= MIN_CHECK_GAMES and changes.mean().lt(0).all():
        return dict(checked=len(changes), brier_delta=float(changes.brier_delta.mean()),
                    log_delta=float(changes.log_delta.mean()))
    return None


def replay(rows, *, simulate_filter=False):
    """Evaluate each earlier candidate strictly as of its own quote.

    Call with first qualifying, settled lines for ONE source, family and
    method set. Fit the selected minimum directly. Fitting each method
    separately and then taking a new minimum can compound the correction.
    """
    p = rows.probability.to_numpy(float)
    y = rows.won.to_numpy(float)
    games = rows.game.to_numpy(str)
    available = rows.available.to_numpy(dtype='datetime64[ns]')
    quotes = rows.quote.to_numpy(dtype='datetime64[ns]')
    if (rows[['quote', 'start', 'available']].isna().any().any()
            or not (rows.quote.lt(rows.start) & rows.start.lt(rows.available)).all()):
        raise ValueError('Need a pregame quote and a final published after tipoff.')
    candidate = p.copy()
    deployed = p.copy()
    tested = np.zeros(len(p), dtype=bool)
    for cutoff in np.unique(quotes):
        train = available < cutoff
        if np.unique(games[train]).size < MIN_GAMES:
            continue
        slope = fit_slopes(p[train, None], y[train], games[train])[0]
        current = quotes == cutoff
        tested[current] = True
        candidate[current] = [scale_probability(value, slope) for value in p[current]]
        if simulate_filter and slope < 1:
            delta = _loss_delta(p[train], candidate[train], y[train])
            earlier = rows.loc[train].assign(tested=tested[train], brier_delta=delta[:, 0],
                                             log_delta=delta[:, 1])
            if _validation(earlier):
                deployed[current] = candidate[current]
    delta = _loss_delta(p, candidate, y)
    if simulate_filter:
        rows = rows.assign(calibrated=deployed)
    return rows.assign(candidate=candidate, tested=tested, brier_delta=delta[:, 0],
                       log_delta=delta[:, 1])


def validated_fit(rows):
    """Require improvements on later games before applying any shrinkage."""
    if rows.game.nunique() < MIN_GAMES + MIN_CHECK_GAMES:
        return None
    check = _validation(replay(rows))
    if not check:
        return None
    slope = fit_slopes(rows[['probability']], rows.won, rows.game)[0]
    if slope >= 1:
        return None
    return dict(slope=float(slope), games=rows.game.nunique(), **check)

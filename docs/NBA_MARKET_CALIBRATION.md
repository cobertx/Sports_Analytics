# NBA Quick Filtering

## Reading a calibrated probability

FanDuel and Kalshi start with the lowest selected forecast on each NBA line. The same rule applies in Market Summary. Agreement across methods can reflect shared box scores and assumptions. Six agreeing methods do not provide six independent observations.

The calibration check covers standard scans requiring probability above 75% and edge above one percentage point, including stricter cutoffs. Custom prompt thresholds and looser scans retain the original estimates. If enough earlier evidence supports a reduction, the table labels the adjusted probability and preserves the individual estimates. Filtering rechecks both strict thresholds and reranks the remaining lines. Edge equals filter probability minus the original quoted implied probability. Fees, later price changes and bet protection charges are outside this calculation.

The correction applies only to the quick filter. Underlying game projections, player distributions, chart probabilities and model backtests retain the original method outputs. A probability band describes earlier results for the raw estimate. A calibration label does not guarantee that the next selection will win or that a quoted edge is profitable.

Open Compare forecast accuracy in the Quick Filtering history panel for method-level results. Each row uses the same prior lines, with one unit of weight per game. Lowest uses the minimum on each line. Quote uses the original implied probability before fees. Gap is the mean probability minus the observed hit rate in percentage points. The Brier score averages squared probability errors. A positive gap indicates overprediction in the displayed sample.

Where both sides have history, the breakdown compares the original estimate and hit rate by side with equal game weights within each side. The two sides can cover different games. The calibration fit pools both directions within each source, family and method set.

## Historical sample and validation

Use only the current NBA season, weighting policy, source, market family and exact set of methods. The families are player props, spreads, full-game totals and team totals. Restore the original minimum for previously adjusted lines. At the fixed reference cutoffs of 75% and one point of edge, use the first qualifying pregame report per game, line, side and method set. Each game's lines share one unit of weight. Reruns and long ladders cannot give one game extra weight.

Require the quote before tipoff, the saved scan before tipoff and the relevant final boxes published after tipoff and strictly before the new quote. Player props require a unique participating player and observed statistics. Omit ambiguous outcomes, pushes and missing results. The archive includes selected lines only. Older scans can reflect different model versions, roster checks and availability inputs.

After 20 distinct games, fit a slope on the log odds of the original minimum. For a probability p the adjusted estimate is logistic(slope × logit(p)). Minimize game-weighted binary log loss with a Gaussian penalty centered at 1, standard deviation 0.25. Bound the slope to 0.5–1. This can only reduce a high probability. The price determines reference eligibility and edge and does not enter the fitted equation.

For each later quote, refit using only results already published at that time. Compare adjusted and original probabilities on the same subsequent lines, including all lines the correction would remove. Require at least 10 distinct validation games and lower average Brier score and log loss, weighting each game equally. If either check fails or evidence is insufficient, retain the original estimate. Otherwise refit on the entire eligible prior sample. The validation games are part of the final fit and do not represent an independent prospective test of that final fit.

## Auditing the result

The implementation uses `models/selection_calibration.py`, `sports_analytics/nba_quick_audit.py` and `sports_analytics/nba_quick_probability.py`. Saved reports preserve the price, original methods, original minimum, applied slope, validation counts and adjusted estimate. Lines removed by calibration are saved separately for later scoring and stay out of the qualifying results.

Run `python scripts/audit_quick_filter.py --season YEAR --provider Kalshi --calibration` with the season start year. Substitute FanDuel for the sportsbook audit. The optional `--date YYYY-MM-DD` limits evaluation by Eastern game date and keeps prior training history. The optional `--csv PATH` exports individual outcomes. The report compares forecasts and prices on identical observations. Review the adjusted subset and the narrower set still qualifying separately. Scores from a few slates are provisional.

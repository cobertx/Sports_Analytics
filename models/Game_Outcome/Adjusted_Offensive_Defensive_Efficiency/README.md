# NBA Adjusted Offensive & Defensive Efficiency (AODE)

Quick Filtering reuses duration-aware boxes only within a scan with matching source revisions. The shared pace fit uses the ordered home rows of complete pairs and falls back to the available rows when publication times differ. AODE retains its own additive scoring fit, paired errors and seeded draws.

During replay, the PACE calibration routine visits regulation games in complete tipoff groups, newest first. AODE computes its own scoring-rate errors from strictly earlier results. Matchups at the same cutoff can share the fitted ratings when inputs and settings agree. Each simulation retains its configured seed and draw count.

When the ordered history grows by strictly later games, AODE adds their qualifying residuals and keeps the latest configured sample. The comparison covers all training games, including overtime. Changes to the earlier rows or a moving lookback require a fresh selection. A neutral matchup uses its own bias adjustment without changing the next game's fitted rates.

AODE fits offensive production and defensive suppression simultaneously. Each completed game supplies two scoring rates in points per 100 possessions. The additive ridge model estimates scoring-team offense, opposing-team defense, and a symmetric home-court effect. It anchors ratings to the possession- and recency-weighted league rate. Older seasons receive the app's prior-season discount. Neutral games omit the venue term.

AODE uses the PACE model's separate shared possession estimator and the same duration-aware historical inputs. Its scoring model fits additive rate effects. Earlier held-forward regulation games calibrate the bias and paired covariance of scoring-rate errors. Simulations draw a shared possession count and correlated team scoring rates. Tied scores receive five-minute overtime periods using the same sampled rates and time-scaled uncertainty. Any draw still tied after 20 periods receives a seeded one-point tiebreak.

Each simulated score pair supplies moneyline, spread, game-total and team-total probabilities, with exact push mass and empirical intervals. The app archives the ratings, pace, cutoff, input fingerprint and simulation parameters. Confirmed availability can adjust the score rates through the app's existing historical availability overlay. The base fit excludes rest, travel and uncertain lineup scenarios.

# Forecast accuracy by method

## What the replay showed

The audit covered 26 method and sport combinations across 54 runs. Twelve game forecasts used home wins, margins and totals. Fourteen player methods each ran on three fixed thresholds. The tables compare identical observations within each target. They do not grade provider prices, FanDuel's midpoint rule or the general live availability adjustment. No method weights or defaults were tuned on this sample.

- PPP had the lowest home-win Brier score in each league. NBA Four Factors had the most correct NBA home-win classifications. These metrics measure different things. A correct pick at 51% and one at 90% count equally for accuracy, while the probability score distinguishes them. College football had only 69 games in common across methods, with many games lacking sufficient history.
- For NBA scoring over 14.5, WHP's average probability was 32.2% against a 32.5% observed rate. UO, OAM and PGE each averaged 26.8%. Check calibration across lines and seasons before changing a method.
- For NFL passing yards over 225.5, all four methods underestimated the observed 61.5% rate. Only 91 quarterback appearances were shared. Players in the same game and thresholds for the same player are related observations.
- For NBA games with a timestamped injury report, Injury & Lineup Adjustment (ILA) had slightly lower Brier scores than Playing-Time Rotation (PTR) for all three targets. ILA's mean absolute error was higher for points and rebounds. The points comparison covers 21 games and the other two cover seven each. An available report does not establish that a player was ruled out or that the two forecasts differed. These results cannot isolate a causal injury effect.

## Saved NBA selections by market

This separate check used the local 2026 regular-season archive on December 21. It required a saved pregame probability above 80% and an edge above 1 percentage point. It kept the first qualifying occurrence of each selection and side in each game, under the current season weighting policy. It used probabilities as saved, without applying a new midpoint adjustment. Earlier scans might use different settings. No unrecorded quotes can be reconstructed.

| Source | Settled lines | Games | Mean estimate | Hit rate | Brier | Mean estimate per game | Hit rate per game |
|---|---:|---:|---:|---:|---:|---:|---:|
| FanDuel | 798 | 86 | 87.3% | 82.2% | 0.1465 | 85.4% | 84.1% |
| Kalshi | 260 | 50 | 87.5% | 81.2% | 0.1579 | 86.6% | 80.1% |
| DraftKings | 7 | 1 | 85.0% | 100.0% | 0.0230 | 85.0% | 100.0% |
| BetMGM | 0 | 0 | — | — | — | — | — |
| Polymarket | 0 | 0 | — | — | — | — | — |

The last two columns average the lines within each game and then give each game equal weight. A ladder of related props can otherwise dominate the sample. Three FanDuel and 19 Kalshi selections lacked a resolvable outcome. Legacy Kalshi records require an unambiguous contract title and an explicit side. Unplayed props, pushes and ambiguous records are excluded. Only one game qualified for DraftKings. BetMGM and Polymarket had no eligible settled history. These samples differ in dates and selections, so they cannot rank providers. Kalshi's observed rate was below its saved estimates even after grouping by game.

Use `scripts/audit_quick_filter.py --season 2026 --provider Kalshi --probability 80 --edge 1` with the project Python interpreter to inspect a source. The archive grows as new scans are saved.

## Reproduce the audit

Run from the project root with local historical data. Use an empty output directory for a fresh replay. The cutoff limits eligible games. Later corrections to the local data may change a new replay.

```powershell
.venv/Scripts/python.exe scripts/audit_market_forecasts.py --root tmp/market-replay --as-of 2026-12-21T05:37:40Z
.venv/Scripts/python.exe scripts/audit_market_forecasts.py --root tmp/market-replay --verify-only
```

The second command checks the saved JSON and rebuilds `accuracy.md`. Checks include target identity, game dates, available training dates, injury and lineup timestamps, duplicate observations, settlement, aggregate losses, interval coverage and calibration totals. The audit disables HTTP requests and keeps its reports separate from the dashboard.

## Reading the tables

This replay uses saved regular-season data available locally for games before 2026-12-21T05:37:40+00:00.
The dashboard selects up to 240 games for each game method. Player methods use 60 games for points and passing yards and 24 for the other targets. Player rows count eligible appearances. The player thresholds are fixed test lines. They are independent of any posted odds.

Scored and skipped counts cover each method’s full sample. All other columns use the intersection of games or player appearances across the methods in each table. A probability of at least 50% predicts the home win or the Over. Ties and pushes count only for point and interval errors.

Lower Brier scores and log loss are better. Mean p and Observed compare average event probability with the actual event rate. MAE is mean absolute error in the target units. Positive bias means overprediction. Game errors and 80% interval coverage use home margin. Total MAE uses combined points. The intended coverage is 80%, with discrete outcomes sometimes making the interval wider.

### NBA home win

The shared sample covers 240 games from 2026-11-15 through 2026-12-21 UTC.

| Method | Scored | Skipped | Settled in common | Correct | Brier | Log loss | Mean p | Observed | MAE | Bias | 80% covered | Total MAE |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| PPP | 240 | 0 | 240 | 61.7% | 0.2300 | 0.652 | 54.5% | 50.0% | 10.42 | +0.79 | 83.8% | 14.57 |
| EPA | 240 | 0 | 240 | 60.4% | 0.2329 | 0.659 | 54.8% | 50.0% | 10.67 | +1.02 | 82.9% | 14.84 |
| ELO | 240 | 0 | 240 | 61.3% | 0.2330 | 0.660 | 54.2% | 50.0% | 10.65 | +0.69 | 83.3% | 14.76 |
| PACE | 240 | 0 | 240 | 60.0% | 0.2319 | 0.656 | 54.1% | 50.0% | 10.45 | +0.67 | 86.7% | 14.37 |
| AODE | 240 | 0 | 240 | 61.7% | 0.2319 | 0.656 | 54.1% | 50.0% | 10.47 | +0.61 | 86.7% | 14.36 |
| FF | 240 | 0 | 240 | 62.9% | 0.2323 | 0.657 | 51.9% | 50.0% | 10.52 | +0.66 | 87.5% | 14.35 |

### NFL home win

The shared sample covers 240 games from 2025-12-28 through 2026-12-20 UTC.

| Method | Scored | Skipped | Settled in common | Correct | Brier | Log loss | Mean p | Observed | MAE | Bias | 80% covered | Total MAE |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| PPP | 240 | 0 | 238 | 66.0% | 0.2232 | 0.641 | 50.3% | 54.2% | 9.93 | -1.50 | 76.7% | 11.51 |
| EPA | 240 | 0 | 238 | 57.6% | 0.2309 | 0.654 | 48.8% | 54.2% | 10.38 | -2.04 | 78.3% | 11.61 |
| ELO | 240 | 0 | 238 | 61.8% | 0.2238 | 0.638 | 52.5% | 54.2% | 9.86 | -0.77 | 75.8% | 11.54 |

### NCAAF home win

The shared sample covers 69 games from 2024-10-05 through 2026-12-06 UTC.

| Method | Scored | Skipped | Settled in common | Correct | Brier | Log loss | Mean p | Observed | MAE | Bias | 80% covered | Total MAE |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| PPP | 86 | 154 | 69 | 68.1% | 0.2227 | 0.684 | 61.2% | 53.6% | 11.75 | +3.73 | 84.1% | 12.06 |
| EPA | 69 | 171 | 69 | 68.1% | 0.2343 | 0.726 | 61.5% | 53.6% | 12.92 | +4.50 | 81.2% | 13.08 |
| ELO | 86 | 154 | 69 | 62.3% | 0.2276 | 0.647 | 63.7% | 53.6% | 12.22 | +4.07 | 88.4% | 12.00 |

### NBA points over 14.5

The shared sample covers 60 games from 2026-12-13 through 2026-12-21 UTC.

| Method | Scored | Skipped | Settled in common | Correct | Brier | Log loss | Mean p | Observed | MAE | Bias | 80% covered |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| WHP | 1109 | 12 | 1080 | 80.2% | 0.1389 | 0.437 | 32.2% | 32.5% | 4.61 | -0.55 | 85.8% |
| UO | 1092 | 29 | 1080 | 80.3% | 0.1414 | 0.442 | 26.8% | 32.5% | 4.60 | -1.44 | 85.0% |
| OAM | 1092 | 29 | 1080 | 80.1% | 0.1417 | 0.443 | 26.8% | 32.5% | 4.60 | -1.45 | 84.7% |
| PGE | 1092 | 29 | 1080 | 80.4% | 0.1410 | 0.441 | 26.8% | 32.5% | 4.59 | -1.44 | 84.9% |
| PTR | 1090 | 31 | 1080 | 80.1% | 0.1400 | 0.437 | 29.4% | 32.5% | 4.61 | -0.93 | 85.9% |
| ILA | 1090 | 31 | 1080 | 79.9% | 0.1394 | 0.435 | 30.5% | 32.5% | 4.63 | -0.64 | 86.1% |

ILA had timestamped injury reports on 381 of 1080 shared appearances.

On those appearances with a pregame report, the two rotation methods scored as follows.

| Method | Games | Appearances | Brier | Log loss | MAE |
|---|---:|---:|---:|---:|---:|
| PTR | 21 | 381 | 0.1501 | 0.458 | 4.68 |
| ILA | 21 | 381 | 0.1485 | 0.454 | 4.74 |

### NBA rebounds over 5.5

The shared sample covers 24 games from 2026-12-19 through 2026-12-21 UTC.

| Method | Scored | Skipped | Settled in common | Correct | Brier | Log loss | Mean p | Observed | MAE | Bias | 80% covered |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| WHP | 442 | 4 | 430 | 78.1% | 0.1524 | 0.466 | 29.0% | 32.1% | 1.85 | -0.29 | 91.9% |
| UO | 433 | 13 | 430 | 77.9% | 0.1522 | 0.465 | 27.0% | 32.1% | 1.85 | -0.61 | 91.2% |
| OAM | 433 | 13 | 430 | 77.2% | 0.1531 | 0.466 | 26.7% | 32.1% | 1.86 | -0.64 | 90.9% |
| PGE | 433 | 13 | 430 | 77.7% | 0.1525 | 0.464 | 27.1% | 32.1% | 1.86 | -0.60 | 92.8% |
| PTR | 433 | 13 | 430 | 78.1% | 0.1538 | 0.471 | 28.5% | 32.1% | 1.86 | -0.47 | 91.9% |
| ILA | 433 | 13 | 430 | 78.6% | 0.1536 | 0.471 | 29.2% | 32.1% | 1.87 | -0.38 | 91.6% |

ILA had timestamped injury reports on 124 of 430 shared appearances.

On those appearances with a pregame report, the two rotation methods scored as follows.

| Method | Games | Appearances | Brier | Log loss | MAE |
|---|---:|---:|---:|---:|---:|
| PTR | 7 | 124 | 0.1623 | 0.504 | 1.88 |
| ILA | 7 | 124 | 0.1615 | 0.502 | 1.92 |

### NBA assists over 3.5

The shared sample covers 24 games from 2026-12-19 through 2026-12-21 UTC.

| Method | Scored | Skipped | Settled in common | Correct | Brier | Log loss | Mean p | Observed | MAE | Bias | 80% covered |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| WHP | 442 | 4 | 430 | 82.1% | 0.1414 | 0.450 | 29.0% | 33.7% | 1.34 | -0.17 | 89.5% |
| UO | 433 | 13 | 430 | 81.4% | 0.1447 | 0.456 | 27.5% | 33.7% | 1.36 | -0.38 | 92.1% |
| OAM | 433 | 13 | 430 | 81.9% | 0.1443 | 0.456 | 27.5% | 33.7% | 1.36 | -0.37 | 92.6% |
| PGE | 433 | 13 | 430 | 81.4% | 0.1453 | 0.458 | 27.4% | 33.7% | 1.36 | -0.38 | 91.9% |
| PTR | 433 | 13 | 430 | 81.4% | 0.1457 | 0.458 | 28.9% | 33.7% | 1.36 | -0.28 | 93.0% |
| ILA | 433 | 13 | 430 | 81.6% | 0.1446 | 0.455 | 29.6% | 33.7% | 1.35 | -0.23 | 93.5% |

ILA had timestamped injury reports on 124 of 430 shared appearances.

On those appearances with a pregame report, the two rotation methods scored as follows.

| Method | Games | Appearances | Brier | Log loss | MAE |
|---|---:|---:|---:|---:|---:|
| PTR | 7 | 124 | 0.1548 | 0.485 | 1.49 |
| ILA | 7 | 124 | 0.1509 | 0.477 | 1.47 |

### NFL pass yds over 225.5

The shared sample covers 60 games from 2026-11-22 through 2026-12-20 UTC.

| Method | Scored | Skipped | Settled in common | Correct | Brier | Log loss | Mean p | Observed | MAE | Bias | 80% covered |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| WHP | 95 | 7 | 91 | 59.3% | 0.2500 | 0.698 | 54.7% | 61.5% | 58.32 | -4.74 | 87.9% |
| UO | 97 | 5 | 91 | 54.9% | 0.2597 | 0.719 | 50.0% | 61.5% | 60.64 | -8.83 | 85.7% |
| OAM | 97 | 5 | 91 | 56.0% | 0.2557 | 0.712 | 50.4% | 61.5% | 60.21 | -8.07 | 85.7% |
| PGE | 97 | 5 | 91 | 51.6% | 0.2662 | 0.732 | 49.5% | 61.5% | 60.23 | -10.01 | 84.6% |

### NFL reception yds over 39.5

The shared sample covers 24 games from 2026-12-13 through 2026-12-20 UTC.

| Method | Scored | Skipped | Settled in common | Correct | Brier | Log loss | Mean p | Observed | MAE | Bias | 80% covered |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| WHP | 144 | 4 | 144 | 68.1% | 0.1992 | 0.626 | 45.6% | 39.6% | 25.33 | +0.00 | 81.9% |
| UO | 148 | 0 | 144 | 69.4% | 0.1956 | 0.577 | 40.9% | 39.6% | 25.54 | -0.04 | 86.8% |
| OAM | 148 | 0 | 144 | 69.4% | 0.1955 | 0.577 | 40.9% | 39.6% | 25.28 | +0.12 | 86.8% |
| PGE | 148 | 0 | 144 | 69.4% | 0.1932 | 0.568 | 40.6% | 39.6% | 25.58 | -0.03 | 85.4% |

### NFL rush yds over 49.5

The shared sample covers 24 games from 2026-12-13 through 2026-12-20 UTC.

| Method | Scored | Skipped | Settled in common | Correct | Brier | Log loss | Mean p | Observed | MAE | Bias | 80% covered |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| WHP | 93 | 2 | 93 | 66.7% | 0.1878 | 0.532 | 41.5% | 32.3% | 21.20 | +1.57 | 82.8% |
| UO | 95 | 0 | 93 | 75.3% | 0.1742 | 0.511 | 36.9% | 32.3% | 21.11 | +0.22 | 81.7% |
| OAM | 95 | 0 | 93 | 74.2% | 0.1719 | 0.508 | 36.2% | 32.3% | 20.23 | -0.10 | 81.7% |
| PGE | 95 | 0 | 93 | 74.2% | 0.1709 | 0.499 | 36.8% | 32.3% | 21.18 | +0.19 | 81.7% |

### NCAAF pass yds over 225.5

The shared sample covers 30 games from 2026-09-20 through 2026-12-06 UTC.

| Method | Scored | Skipped | Settled in common | Correct | Brier | Log loss | Mean p | Observed | MAE | Bias | 80% covered |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| WHP | 52 | 16 | 32 | 59.4% | 0.2385 | 0.742 | 51.8% | 50.0% | 84.98 | +14.85 | 65.6% |
| UO | 39 | 29 | 32 | 53.1% | 0.2330 | 0.663 | 48.8% | 50.0% | 85.42 | +16.44 | 65.6% |
| OAM | 39 | 29 | 32 | 53.1% | 0.2474 | 0.689 | 48.2% | 50.0% | 87.39 | +14.76 | 62.5% |
| PGE | 39 | 29 | 32 | 53.1% | 0.2420 | 0.682 | 49.6% | 50.0% | 85.93 | +18.81 | 68.8% |

### NCAAF reception yds over 39.5

The shared sample covers 19 games from 2026-11-06 through 2026-12-06 UTC.

| Method | Scored | Skipped | Settled in common | Correct | Brier | Log loss | Mean p | Observed | MAE | Bias | 80% covered |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| WHP | 86 | 12 | 74 | 62.2% | 0.1948 | 0.558 | 53.1% | 40.5% | 20.57 | +4.25 | 87.8% |
| UO | 84 | 14 | 74 | 67.6% | 0.1872 | 0.547 | 46.3% | 40.5% | 20.62 | +3.80 | 89.2% |
| OAM | 84 | 14 | 74 | 68.9% | 0.1830 | 0.539 | 45.3% | 40.5% | 20.33 | +2.72 | 90.5% |
| PGE | 84 | 14 | 74 | 68.9% | 0.1865 | 0.547 | 45.8% | 40.5% | 20.23 | +3.24 | 86.5% |

### NCAAF rush yds over 49.5

The shared sample covers 19 games from 2026-11-07 through 2026-12-06 UTC.

| Method | Scored | Skipped | Settled in common | Correct | Brier | Log loss | Mean p | Observed | MAE | Bias | 80% covered |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| WHP | 69 | 14 | 56 | 78.6% | 0.1644 | 0.510 | 43.7% | 33.9% | 33.14 | -3.12 | 82.1% |
| UO | 69 | 14 | 56 | 80.4% | 0.1527 | 0.473 | 39.1% | 33.9% | 32.94 | -3.07 | 66.1% |
| OAM | 69 | 14 | 56 | 78.6% | 0.1578 | 0.489 | 38.8% | 33.9% | 33.63 | -2.95 | 69.6% |
| PGE | 69 | 14 | 56 | 80.4% | 0.1504 | 0.468 | 38.7% | 33.9% | 32.91 | -3.19 | 66.1% |

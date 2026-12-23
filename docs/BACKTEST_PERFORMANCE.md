# Performance Summary rerun benchmark

## Algorithm summary

The NBA game comparison evaluates PPP, EPA, Elo, PACE, AODE and Four Factors on the same completed games. Each prediction uses only eligible earlier observations, with a separate checkpoint for every forecast or skip. Rerunning still creates six fresh reports. This change preserves the calibration limits, lookback rules, team filters, Monte Carlo draws, seeds, overtime logic and scoring formulas.

## Bottleneck analysis

In a 32-game profile, PPP revisited 1,154 validation groups across six different eligible histories. Four Factors revisited 965. The original memoization saved some fits, but still selected, sliced and hashed overlapping training data. Simultaneous games also repeated league preparation. The full evaluation contained 5,000 games at 876 distinct start times.

The dashboard also rebuilt four charts when only the background progress message changed. With four completed 5,000-game reports, the Flask test client measured a median 343 ms and 75,444 response bytes over five such updates. The updated callback returned HTTP 204 with no payload in a median 1.4 ms. The initial chart build and visible changes still run.

## Optimization recommendations

- Share the validated league history and fit for an exact cutoff. Score every matchup separately, including neutral sites.
- Validate new box scores separately only for later, disjoint games following an unchanged prefix. Recheck the full history after corrections, incomplete pairs, overlapping dates or window shifts.
- Extend the chronological calibration sample only when the complete earlier input matches. Use the first eligible tipoff of the ISO week for EPA even when more games become available midweek. Include the ordered possession-state inputs in its replay identity.
- Keep progress in the job monitor. Refresh comparison charts when the results, visible status, market, tolerance or comparison sample change.

## Before-and-after comparison

The local Windows test compared revision `918498b` with the optimized code using Python 3.13, four isolated workers and the existing single-thread limits for numerical libraries. Each trial started fresh processes with a new report directory and the same copied source files. The clock included the Performance Summary controller, input snapshots, scoring, durable checkpoints and exports. Machine load varied across trials, including concurrent regression checks in the third pair. Timings exclude source downloads, live refreshes, chart building, network transfer and browser painting.

| Metric | Original | Optimized | Change |
| --- | ---: | ---: | ---: |
| 500 games per method, median of three trials | 181.8 s | 59.4 s | 67.3% less time |
| Elapsed time across trials | 160.7–223.6 s | 46.3–105.0 s | 3.06× median speedup |
| Largest single worker peak working set, median of three trials | 170.9 MiB | 173.3 MiB | +2.4 MiB |
| Forecasts evaluated per trial | 3,000 | 3,000 | 0 |
| Skipped forecasts per trial | 0 | 0 | 0 |
| Largest absolute change in a recorded prediction | 0 | 0 | 0 |
| Backtesting and model regression tests passed | 138 | 145 | 7 new checks |

Two 5,000-game controller runs took 281.6 and 500.5 seconds for 30,000 forecasts each. The second run included the final changes to compute shared diagnostics once per cutoff and overlapped with regression tests. Building the results view took another 0.75 and 1.41 seconds respectively. The archived comparison took about 61 minutes including live preparation. Its source files and machine load differed, so the table uses same-input trials for the speedup.

## Statistical validation

The acceptance criterion was exact equality, including the simulated results. All 500-game trials matched in configuration, context, attempted counts, coverage, ordered records, skips and metrics. Both sets of six 5,000-game reports matched the archived evaluation for the same game IDs and cutoff times. The full report comparison also verified all 12 CSV exports contained 5,000 observations each. The comparison excludes run identifiers, file paths and wall-clock metadata. There was no change in margin or total predictions, probabilities, predictive intervals, latest training dates or measured accuracy.

The wider test run passed 265 checks, including the 145 backtesting and model checks above. They cover publication delays, incomplete dates, shifted windows, changed scores and possession inputs, an ISO week spanning New Year, neutral-site score distributions, pause and resume, and independent jobs. These comparisons verify implementation equivalence on the tested workloads. They do not measure future predictive skill.

## Final recommendation

Use the existing **Rerun simulations** button. To repeat the offline measurement on a machine with the six NBA sources prepared, run

```powershell
.venv/Scripts/python.exe scripts/benchmark_backtesting.py --sport NBA --performance-summary --games 500 --repeat 3 --as-of 2026-12-23T01:56:00Z
```

The script reports replay and presentation time separately and checks that the output digest agrees across repetitions. The evaluation cutoff fixes game eligibility. For comparisons across revisions, keep the source files and dependencies identical too.

# Automatic analysis history updates

The Windows task **SportsAnalyticsHistoryRefresh** runs the project's `pythonw.exe` and `scripts/refresh_analysis_history.py` every five minutes. It runs without a visible console while this Windows user is signed in and the computer is awake, including when the dashboard is closed. Missed work catches up after the computer becomes available. The dashboard's normal `app/app.py` / `app/index.py` startup also starts the updater. A file lease prevents the two workers from running overlapping refresh cycles.

The updater refreshes current-season NBA and NFL team and player results in the shared SQLite database. It rebuilds NBA team inputs, existing NFL prepared game models, and existing NBA EPA event inputs. For college football it watches the saved schedules of schools already prepared in this workspace, refreshes around expected game completion, and performs daily catch-up for schedule changes and corrections. Missing completed-game team/player/opportunity statistics continue to retry. The configured CFBD account is used for these college scopes; new schools are prepared when selected as before. Older seasons remain cached unless explicitly refreshed.

The updater checks for due current-season sources every five minutes. Large archives use HTTP conditional requests when the provider supplies validators. Cache writes are atomic. An incomplete replacement that drops existing game or participant records preserves the last valid dataset and reports a failed refresh.

Completed results record availability at successful retrieval when that is earlier than the conservative historical proxy. Repeat checks retain the first observed availability time. Prepared NBA inputs use those timestamps, so a published final does not wait an extra two days to enter a current forecast. Historical analysis still filters every observation by its original pregame cutoff; future results never become eligible simply because they have been downloaded.

Forecast cache identities include their actual input contents. NBA market probabilities and Quick Filtering use validated saved results while the updater checks for newer NBA data. Both can calculate during a failed refresh when the saved history meets the method's requirements. Open market views check source revisions and recalculate after valid results arrive. Historical views and career charts also check for updates. New dashboard backtest and research jobs refresh their sport before freezing the simulation inputs. Saved reports and quote snapshots retain their original records and timestamps.

Quick Filtering for upcoming games uses the latest available history with the selected quotes. Historical games keep their original quote cutoff. Forecasts load older saved seasons alongside recent inputs. Historical Data analysis defaults to all saved appearances for the selected team or player. Choose **Selected season and phase** to use the source filters for that analysis.

Refresh failures preserve saved data for inspection, but current forecast paths reject stale required sources. The dashboard shows failed or overdue updates and retries automatically. A successful check means the source was checked, not that a provider has already published a game it does not yet supply.

Inspect `data/cache/history_updates.json` or the dashboard's `/api/history-updates` endpoint for each source's last attempt, last success, latest available game, pending state and error. Windows Task Scheduler reports the unattended worker's exit result. A nonzero exit means at least one source needs retry.

## NBA source coverage

NBA FanDuel Quick Filtering uses the same saved price as the quote being evaluated.
For half-point game spreads, totals and player Overs, let p be the lowest selected
method probability and q the implied probability of the quoted American odds.
The filter uses min(p, (p + q) / 2) and subtracts q for edge. This keeps half of
a positive model gap. An 86% estimate at 76% implied becomes 81% with a 5 percentage
point edge. The price includes the bookmaker margin. This adjustment does not establish
fair odds or guarantee the displayed hit rate. No method refit or price request is needed.
Raw method probabilities and the original snapshots remain available.

Earlier saved selections are rescored for the historical comparison before filtering
and removing repeats. Rates next to individual results group estimates in five
percentage point ranges by market family and method set. Each game counts equally.
Previously unsaved lines are missing from this comparison, and model inputs can change.

NBA team boxes from ESPN can omit minutes. Usage & Opportunity, Opponent-Adjusted Matchup, Pace & Game Environment, Playing-Time Rotation and Injury & Lineup Adjustment share the same pregame check. Before selecting a player or team, they reconcile the two eligible team boxes with published player points, made field goals, made free throws and rounded minutes. Both sides must support the same duration. Regulation accounts for 240 team minutes and each overtime adds 25. A recovered value becomes usable only after the last required box is available. Supplied minutes stay intact. Incomplete games cannot supply inferred minutes. Check the last usable team game as well as the last player appearance when investigating stale forecasts.

For NBA availability, ESPN club codes such as GS, NY, NO, SA and UTAH map to the same teams as the box scores. The most recent published status in the eligible packet supersedes older entries. Conflicting reports at the same timestamp cannot establish an absence. A calendar return date is compared with the Eastern tipoff date, including games scheduled after midnight UTC. An out designation can remove a prop or change available minutes. A game-level scoring adjustment still requires enough comparable prior games.

Current-season box history starts with the ESPN SportsDataverse release. The updater also checks the recent ESPN scoreboard and fills pending archive releases with final box scores. Both team scores must agree with the final game header. Player boxes require matching scoring and shooting totals before the appearances can enter history. If the NBA identity registry's primary URL fails, the loader checks its mirror before falling back to ESPN IDs. The usual completeness checks protect saved appearances and first-seen availability. NBA EPA additionally requires the possession and play-by-play archives and can lag the box-score methods when events are still unpublished or fail reconciliation.

## NFL source coverage

Weekly player and team boxes join to the official nflverse schedule release. The source repository provides a fallback copy. A box refresh is successful only when every game has a schedule date, and every team box also requires its final points for and against. A failed refresh preserves the saved data. The prepared forecast pipeline verifies final scores against play-by-play and preserves the previously published schedule when a replacement drops completed games.

## College football source coverage

When CollegeFootballData rate-limits a refresh, the ESPN backfill can append missing current-season finals for specific schools. Run `python -m sports_analytics.ncaaf_espn_history --append-finals --teams "North Texas" UTSA --start <timezone-aware-cutoff>` for the affected schools. The backfill keeps existing team and player rows and their original availability. ESPN supplies final scores, team opportunity totals and player boxes. EPA still needs validated CollegeFootballData PPA for those games.

## Running the updater manually

Run a manual catch-up from the workspace:

```powershell
.venv/Scripts/python.exe scripts/refresh_analysis_history.py
```

Regression checks live in `scripts/check_history_updates.py`, alongside the existing model, cache, dashboard and historical-data checks.

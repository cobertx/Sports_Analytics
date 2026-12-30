# Sports Analytics

For local cache limits, on-demand market loading, background Quick Filtering and
repeatable offline benchmarks, see [dashboard performance](docs/PERFORMANCE.md).
For scoped loading, state restoration and navigation checks, see [navigation notes](app/docs/NAVIGATION.md).

A Python Dash workspace for analyzing historical **NBA, NFL, and NCAA Football (NCAAF)** team statistics, NBA and NFL player statistics, and developing forecasts of future performance. NCAAF FanDuel player links also open saved college player history using separately prepared data.

Code implementation manuals: [PPP guide](models/Game_Outcome/PPP/PPP_Implementation_Guide.pdf)
and [EPA guide](models/Game_Outcome/EPA/EPA_Implementation_Guide.pdf), plus the
[ELO / Power Rating guide](models/Game_Outcome/ELO/ELO_Implementation_Guide.pdf). They cover lookback
windows, minimum game counts, new-season carryover, formulas, calibration and
saved-model behavior. The source research PDFs are retained separately.

Each sport's left toolbar groups **FanDuel**, **DraftKings**, **BetMGM**, **Kalshi**, **Polymarket**, **Market Summary** and **Filtered Results** under **Market Data**. **Historical Data** opens nested **Team Statistics** and **Player Statistics** pages for NBA/NFL (NCAAF's standard menu has Team Statistics). These pages contain the historical filters, charts, career histories, and game log. **Backtesting** opens a model overview and nested model pages. Switching pages preserves the historical controls. Historical subpages use `#historical-team` and `#historical-player`, apply to the selected sport tab, and support browser back/forward navigation.

NBA player forecasts include **Playing-Time Rotation (PTR)**. It simulates box-score
opportunities from 240-minute team rotations and reports projected minutes and
participation separately from prop settlement probabilities. [Model notes](models/Player_Stats/Playing_Time_Rotation/README.md)

**Injury & Lineup Adjustment (ILA)** conditions NBA player forecasts on archived
pregame injury statuses and optional timestamped lineup scenarios. [Model notes](models/Player_Stats/Injury_Lineup_Adjusted/README.md)

**P&L History** is the top-level tab after **Strategy & Research** (`#pnl-history`).
Drop FanDuel My Bets screenshots into **Manual Bet Entries**. Review the detected
market, stake, and return, fill in missing execution or settlement timestamps,
and select the bets to add.
Add account funding under **Opening balances, deposits and withdrawals**. The balance chart
shows FanDuel, Kalshi, and their combined portfolio total. Hover over the chart
for cumulative trading P&L. The account filter scopes the cards and Bet History.
Search or filter bets and open **Details** on any row for timestamps, odds, and fees.
Select rows and click **Exclude selected** to remove them from the portfolio's history and totals.
Use **Excluded bets** to review and restore saved exclusions.
The manual ledger remains exportable as CSV.

To enable Kalshi sync, set `KALSHI_API_KEY_ID` and `KALSHI_PRIVATE_KEY_PATH` in the
ignored `.env` file using a production key with the `read` scope. Keep the PEM
outside the project folder. The dashboard syncs at startup and every five minutes
while running. **Sync Kalshi now** queues an immediate refresh.
[Kalshi authentication](https://docs.kalshi.com/getting_started/quick_start_authenticated_requests)

Kalshi history for the primary Predictions account uses paginated live and archived
fills, settlements, applied deposits and withdrawals, and credits. For older
settlements it uses the published market settlement time and the archived
position's realized P&L. When a published time is unavailable, the ledger labels
the position update time. The latest reported cash and position totals anchor
the current cards. Differences from reconstructed activity appear as a dated
API reconciliation. **Kalshi (manual)** can still show previous manual entries.
[Kalshi historical data](https://docs.kalshi.com/getting_started/historical_data)

Portfolio total is recorded cash plus open stakes at cost. Placement fees reduce
cash and P&L at placement. Settlements credit the gross return less settlement
fees and remove the open stake. Funding changes cash without changing trading
P&L. ROI and win rate use manually recorded bets. Settlement corrections replace
the previous result and retain its audit history.

The private ledger persists in ignored `data/pnl/history.sqlite3`. Times display
in America/Indianapolis. Ambiguous daylight-saving timestamps require an explicit
offset. Run `python scripts/check_pnl.py` for local accounting, sync, and UI checks.

**Information Variable** appears in the NBA and NFL side menus. NBA has **Injury News**
and **Roster News**; NFL has **Injury & Roster News** and **Weather News**. The primary
sources are the [NBA official injury reports](https://official.nba.com/),
[NBA transactions](https://www.nba.com/players/transactions),
[NFL injury reports](https://www.nfl.com/injuries/) and [NFL transactions](https://www.nfl.com/transactions/).
Those records open at the league source; they are not scraped into a claimed live status database.
The pages also show attributed ESPN headlines from its public NBA/NFL news feed, with
publication times, publisher team tags and search. Keyword filtering is approximate and
the feed is limited; absence of a headline is not proof that a player is healthy or on a roster.
Only headline metadata and links are saved, not article bodies. No credentials are required.

NFL Weather News uses the [National Weather Service public API](https://www.weather.gov/documentation/services-web-api)
for hourly temperature, wind, precipitation chance and active alerts. Its U.S. forecast and
alert data are free and require no API key. NFL city presets are approximate city centers,
not stadium points; custom coordinates allow a venue-specific point lookup. Roof status
must be confirmed separately. All displayed times use America/Indianapolis. International
fixtures are outside this NWS feed; a UK Met Office forecast link is provided for London.
Unknown precipitation is not zero, and a failed alert lookup is not reported as no alerts.
The page displays the forecast issue time and local retrieval time.

News and weather snapshots live under ignored `data/information_variable/`. The page
reads locally and queues downloads in two bounded background workers, polling briefly
while pending. Automatic updates check news every five minutes and weather every ten
minutes while the page is active. Manual Refresh retries immediately; duplicate in-flight
requests share one fetch. Failure retains the original data/timestamp and shows the error.
These pages do not change model forecasts or backtesting inputs. Run
`python scripts/check_information.py` for offline source, cache, filter and navigation checks.

NBA/NFL market calculations separately use structured ESPN availability statuses
to apply supported historical playing/nonplaying adjustments to PPP/EPA/ELO and
WHP/UO/OAM/PGE forecasts. The **Injury & roster adjustment** panel shows the
comparison, sample sizes, workload/scoring changes and skipped inputs. Small or
incomplete samples retain the baseline; questionable statuses are not converted
to arbitrary participation probabilities. Status snapshots are cached locally
and archived before future historical use. See [availability adjustments](docs/AVAILABILITY_ADJUSTMENTS.md).
Existing research/backtest accuracy describes the original baselines, not this overlay.

NBA and NFL markets, Quick Filtering and **Additional Information** show
**Injury impact** when an eligible ESPN report is available. Each team has
its own list, out count and expandable player cards. Qualifying player props and
supported with/without comparisons take priority, then rotation exclusions and players with
at least three appearances. Expand either team's list to see everyone listed.
NBA cards show points, rebounds and assists. NFL cards show position-specific
production such as carries, targets or passing yards. Averages and team shares
use the same saved regular-season games for that club before the stats cutoff.
A dash denotes incomplete data or a zero denominator. NCAAF lacks this feed.

In Quick Filtering, **Show only injury-related lines** narrows the completed
ranking to props for listed players and lines with a recorded projection change.
If all lines qualify, the view says so. Open **Projected score changes by method**
or **Teammate projections** for the recorded changes in points, minutes, yards
or other stat units. A questionable tag alone produces no numeric adjustment.
The player cards and this view do not change the model, request quotes or
rerun a scan. See [the offline forecast audit](docs/MARKET_FORECAST_AUDIT.md)
for the method comparisons and the limits of the pregame injury sample.

Each NBA/NFL **FanDuel game → Additional Information** also shows injury and roster
headlines matched to the two teams, merged from both team feeds and the league feed,
with duplicate links removed. The tab works without a paid odds pull. Official injury
and transaction links, publication/retrieval times, manual refresh and coverage notices
are included. These are current reports, independent of a selected historical odds snapshot.
NFL game headers show the actual event venue's ESPN indoor/open-air classification
and NWS weather for the hour covering kickoff. Roof position remains explicitly unknown
when the provider does not report it. Forecasts use supplied venue coordinates where
available, otherwise a clearly labeled nearby area preset; no home-city substitution is
made for international or unidentified venues. Out-of-coverage locations, TBD kickoffs,
missing sources and dates beyond the forecast horizon are shown explicitly. Weather
inside a covered stadium can differ from the outdoor forecast. All downloads refresh
through the shared local cache in the background, independently of quotes and model fits.
Run `python scripts/check_game_information.py` for game matching, roof/weather semantics,
local cache, tab visibility and no-extra-odds-request regressions.

Each sport's **Backtesting → Performance Summary** (`#backtesting-performance`)
compares model accuracy for a selected game market or player statistic and one team or
all teams. Choose an evaluation period/game limit, then click **Load performance / Run
missing simulations**. Compatible saved reports load immediately; missing methods run
independently in the shared progress monitor and continue after navigation. Missing
source inputs or unsupported statistics are reported per model. This page uses saved
historical inputs and never pulls odds. NBA game models prepare missing older
history automatically before a new simulation; other sports use saved inputs.
Reports must match the scope, statistic/reference line, postseason setting, Model Default
lookback and current default parameters. Summaries persist under `data/backtesting/performance/`;
method JSON/CSV results remain in the normal sport/method folders. Accuracy metrics use
every evaluated observation per model by default, matching each model's saved backtest.
NBA Game Outcome prefers a saved comparison whose methods, including PACE and AODE,
attempted the same game IDs and forecast cutoffs. The table shows each model's compared dates.
The sample selector can instead compare identical observations shared by completed models.
The accuracy trend shows rolling coverage over the displayed trailing evaluation window, with an
80% calibration target and dates plus valid range hit counts in the hover details.
Opening results retains the selected margin/total target, error tolerance and exact comparison
cohort; common-sample views include a link to the complete original run. The table shows sample and skip
counts alongside MAE, RMSE, bias, tolerance accuracy, interval coverage and baseline MAE.
Winner accuracy/Brier/log loss use the home-winner event; total-point summaries omit these
unrelated event scores. Player event scores require a shared reference line. Each row links
to its saved report using the selected comparison sample. Error tolerance can be changed without refitting.

**Filtered Results** retains each game's scan settings. If scans used different
probability thresholds, the page lists those thresholds. Select **Only show
probability > 80% and edge > 1 pp** to recheck the saved estimates across games.
This view does not fetch new odds, change the scans or restore lines excluded
by a stricter original scan.

**NBA FanDuel and Kalshi Quick Filtering** starts with the lowest selected
forecast. Every method must clear both thresholds. At standard cutoffs of
75% probability and 1 percentage point of edge or stricter, the filter can
reduce confidence if earlier results from that source, market family and method
set support the change. It rechecks both thresholds and uses the resulting
probability for fair odds and edge. Market Summary follows the same rule.
Custom prompt thresholds retain the original estimates. See the
[calibration and validation rules](docs/NBA_MARKET_CALIBRATION.md).

The filter shows related lines and, when available, earlier
regular-season results from the same season for the selected methods and
thresholds. Each qualifying line counts once. The game-weighted hit rate gives
each game equal weight so a long alternate-line list has less influence.
The historical comparison uses raw estimates and includes new lines removed
by calibration. Earlier unrecorded lines cannot be recovered. Open **Compare
forecast accuracy** for the original methods, the lowest estimate and quoted
price on the same prior lines. Lower Brier scores indicate smaller errors.
Each line with comparable observations shows its five-point probability range and
the game-weighted hit rate for the same method set and market family.
These are observed results for saved selections. They do not estimate the
probability of an individual ticket. An edge of 1 pp means one percentage
point above the quoted odds' implied probability. The quoted price includes
the bookmaker's margin. Methods can share input data and errors.

To review saved pregame selections on a specific Eastern game date, run
`python scripts/audit_quick_filter.py --season 2026 --date 2026-12-18 --probability 80 --edge 1`.
Omit the date for a season review or add `--csv settled.csv` for the scored lines.
Use `--forecast` to restore raw estimates or `--adjust` to replay the legacy
FanDuel midpoint. To check the calibrated filter use
`python scripts/audit_quick_filter.py --season 2026 --provider Kalshi --calibration`.
These commands leave the archive unchanged.
The audit defaults to FanDuel. Use `--provider` with DraftKings, BetMGM, Kalshi or
Polymarket to audit a different source, including its Market Summary selections.
Only FanDuel supports `--adjust`. The audit reads local boxes and excludes unplayed
props, pushes, ambiguous matches and unsupported lines. A lower Brier score
means a smaller average squared probability error.

**Filtered Results** (`#nba-filtered-results`, `#nfl-filtered-results`, `#ncaaf-filtered-results`)
collects qualifying selections from FanDuel, DraftKings, BetMGM, Kalshi, Polymarket
and Market Summary runs, including the top three and remaining matches. Combined
scans keep each quote's source and are saved separately from standalone runs. Reports persist in
`data/cache/filtered_results.sqlite3`. The page reads local data only and sorts by
filter probability descending, then filter edge descending. Optional controls recheck
the 80% and 1 pp cutoffs, restrict results to injury-related lines at scan time,
and show only the highest probability per game and source. Older scans may lack
injury details. Hover over **Injury impact at scan** for recorded method changes.
Select a row for **History · with → without**. NBA and NFL comparisons use
saved regular-season games available before the quote, starting with the
listed player's first appearance in the current stint with that club.
Game lines show team win rate, scoring margin, points and game total.
Props compare the selected player's stat only in games they played.
Each club is analyzed separately. Joint splits compare all named players
playing against all missing. Individual splits allow other lineup changes.
Fewer than five games on either side triggers a small-sample flag. Missing
both-sided evidence leaves the comparison unavailable. Participation comes
from complete NBA boxes or NFL snap counts. A missed game can have many
causes, so these differences cannot establish an injury's effect.

**Lowest forecast** shows the smallest method estimate. Hover for individual estimates.
**Filter probability** shows the value used to qualify and rank the selection.
**Calibrated** marks a reduction supported by earlier results. Hover to see the sample size.
**Midpoint** in Methods marks older NBA FanDuel results that averaged the
forecast with a lower market implied probability. Rescan to use current rules.
Filter edge equals filter probability minus market implied. Source, game, quote timestamp, criteria and filter
time remain visible, and each selection links back to its game markets.
The default shows the latest completed run for each game/source; **All saved runs**
retains prior reports. A new run with no matches replaces the prior run in the
latest view. Games disappear at their scheduled start, while their reports remain
saved. New Quick Filtering runs save automatically; earlier unsaved runs need to
be rerun once. Refreshing this page does not spend credits or recalculate models.

**DraftKings** in **Market Data** shares the FanDuel game browser for NBA,
NFL and NCAAF. **Get free lines** on a card or game page reads a public
[odds-fetcher league file](https://github.com/kevbowl/odds-fetcher) over HTTPS.
The publisher collects The Odds API data. The dashboard downloads static JSON
without an API account, key or credits. The file is reused for 90 seconds per
league. Only matching pregame DraftKings moneylines, spreads and totals with
valid two-sided prices updated within 30 minutes are saved. The file can lag,
omit markets or be unavailable. A failed refresh never triggers a paid request.

**Full markets** on a DraftKings game page explicitly requests The Odds API
package with player props and alternate lines using configured keys. It costs up
to 27 credits for NBA or 31 for NFL and NCAAF. **Saved snapshot** distinguishes
free game lines from full pulls. Free snapshots use the source quote time.
Previous full pulls remain available separately in `data/market_data/draftkings/`.

The game page groups standard and alternate lines by team or player. NBA has
separate stat tabs including Combos and Defense. Football has Passing, Receiving,
Rushing and TD Scorer tabs. Tabs appear when the snapshot contains those quotes.
Use **Mispricing Filter** for criteria and Quick Filtering. The NBA FanDuel price
adjustment and its historical hit rates remain specific to FanDuel.
Game links such as `#nba-draftkings-game-123` restore DraftKings selections
separately from FanDuel. Browsing saved quotes uses no Odds API credits.
Quick Filtering uses the selected snapshot.

**BetMGM** in **Market Data** supports NBA, NFL and NCAAF. **Pull BetMGM** uses the
configured Odds API keys to fetch moneyline, spread, total and available player
prop prices. The page shows the maximum estimated credit cost before pulling.
Use **Saved snapshot** to reopen quotes from `data/market_data/betmgm/` without
spending credits. Forecasts, charts and Quick Filtering use the selected snapshot.

**Market Summary** (`#nba-market-summary`, `#nfl-market-summary`, `#ncaaf-market-summary`)
shows upcoming games with team logos, then compares selections in tables grouped by
Game Lines, Player Props and Other Markets. **Game Lines** is the default; there is no
All Markets tab. FanDuel, DraftKings, BetMGM, Kalshi and Polymarket have grouped columns
for market odds and implied probability. A single model group on the right
shows calculated probability, calculated odds and the best edge in percentage points.
Those three values come from the same quote: the one with the highest calculated edge;
its provider is named under Edge. Equivalent estimates therefore use the best available
price, while differing settlement probabilities are never mixed. Each row is a selection at a particular line. Green highlights
the lowest implied probability among matching source quotes. Missing quotes show a dash.
Equivalent integer thresholds share a row; different push rules and unverified contracts stay
separate. Original wording remains in the quote tooltip; each source's **Details**
disclosure contains its Historical Data and Market Structure controls.
Spreads are grouped by team, with each team's signed lines ascending from negative
to positive. Totals list all Over lines first, then all Under lines, ascending within
each side. This ordering also applies as more selections are loaded.
Large summaries mount six selections in each of the first two groups; other groups
load when expanded. Each visible window reserves up to two priced comparisons per
available source, preferring shared lines, then fills the remaining places from the
numeric ladder. Adding FanDuel's wider alternate lines cannot hide every Kalshi or
Polymarket price in the initial window. **Show more selections** adds 25 rows at a time. Group headings
retain the full selection count, and every quote remains available. Forecasts still
cover the complete bundle; completed results update each displayed selection together
without rebuilding the quote tables. Pending forecasts do not rewrite existing cells.
Quote tables use escaped native HTML with one Dash boundary per group. Model results
arrive once per table, and Market Structure uses a shared delegated control; expanding
a ladder no longer adds a Dash callback output for every calculated cell. The browser
retains table scroll position and open quote disclosures when more rows arrive.
Background model polls carry only the game-scoped job reference. Complete forecast
rows stay in the bounded server cache, and source revisions preserve exact file
timestamps across browser requests so unchanged results can be reused.
Choose PPP/EPA/ELO for game outcomes or WHP/UO/OAM/PGE for player props.
NBA player props also include PTR. Exchange buying prices are also shown in cents.
Saved sportsbook quotes load without spending credits. **Pull Live Markets** refreshes all
providers. Only FanDuel and BetMGM use credits here, up to 40 combined for NBA
or 48 for NFL and NCAAF. The final charge depends on the markets returned.
**Pull DraftKings** uses the same free game lines as the game page. Kalshi
and Polymarket also use public data. Each individual source pull refreshes
only that source and retains the other saved quotes. Failed individual pulls
retain saved quotes. A failed public DraftKings refresh also keeps its saved
quotes during a combined pull.
**Recalculate estimates** reruns the selected methods without
pulling odds. Each method runs once for the combined game rather than once per provider.
The parallel **Quick Filtering** tab accepts separate methods, probability and edge
thresholds for each market type or individual prompt, with shared defaults at the bottom. Choose **Use defaults
for every prompt** to apply those settings across the whole scan. Only **Run Quick Filtering**
starts a scan; editing controls retains the last applied result. Every assigned method
for a quote's market type must strictly exceed both thresholds. Missing estimates from
any selected method exclude the quote. Results show the top three matches and all remaining
matches, loaded in bounded batches. Calculated odds and edge use the filter probability,
including the NBA FanDuel adjustment where applicable. Individual method values are
shown inline in Methods. Changed quotes or historical inputs require a new run.
Scanning uses the current snapshots without a paid market pull and runs outside the web callback.
Providers are matched by both teams and scheduled start; ambiguous matches stay unavailable.
Models share the earliest quote timestamp, capped at game start, so older saved prices do not
use newer history. Sportsbook estimates exclude pushes; binary exchange estimates retain
their actual equality outcome. Unsupported targets or ambiguous settlement rules keep their
quotes visible with unavailable model values. Provider failures do not hide other providers.

Player prop headings show **Player name - Market**, for example **Jerry Jeudy - Alt Receiving Yds**.
Expanding a FanDuel player market also shows two charts from the **Player Forecast Method**
selected in Mispricing Filter: a bar for each exact integer outcome and a cumulative curve
for `P(outcome ≤ value)`. WHP uses its fitted predictive distribution; UO/OAM/PGE use their
existing simulated probability mass. The charts reuse the same forecast as the probability
and fair-odds columns, including integer-line push mass, without another model run or API call.
Only expanded, visible markets instantiate charts. Analytic tails outside the displayed range
are labeled and are never redistributed across the visible bars.
Click the player name to open Historical Data with that player, sport, game season and relevant
statistic selected, opening at the performance chart. A ladder header uses its first displayed
selection's line and direction; each row's Historical Data button opens that exact row instead.
NBA combination props use stacked bars with distinct colors for points, rebounds and assists.
Their total is compared to the line; solid/striped/crosshatched segments indicate hits/misses/pushes,
and hover details show the component, combined total and outcome. Missing components are excluded.
Team/player name links stay in player market headings and the game's matchup
header. Each supported selection in FanDuel, Kalshi and Polymarket also has a
**Historical Data** button, including selections in mispricing results. It opens
the relevant player or team's statistic with the exact prompt line and direction.
The default chart shows all recorded games in the loaded season and filters, with trailing
5-, 10-, and 20-game averages for NBA and 3-, 5-, and 7-game averages for football.
Each average includes the game shown once a full window is available. A dashed
threshold marks the prompt, and the chart shows hits, misses, and pushes for the
games plotted. The summary cards and game log use earlier game dates when the
linked game has a start time. **Back to market** reopens the originating game.
Spreads/winners use team scoring margin, totals use combined points, and player
props use the corresponding recorded statistic or exact component sum. Binary
No thresholds retain equality on the proper side; sportsbook pushes remain
separate. Missing statistics are not zeros. Prompts without an exact connected
history target have a disabled button with an explanation; scorer-order links
show labeled touchdown-count references without a scorer-order hit rate.

**Inspecting a game.** Hover over a bar or tap it to see the date, matchup,
recorded statistic, market condition, and result together. The final score lists
the named team first. Player props use a matching saved team box for that score.
Purple bands and **H2H** in the game log flag prior meetings of the same clubs
in either venue. A game outside the pregame sample is labeled on the card.

Click or tap to pin the card and see the full list of names. With the graph
focused, use the left and right arrows to browse games, Home or End to jump to
the first or last game, and Escape to close. On narrow screens the card opens
below the plot. NBA and NFL props show matched same-position teammates listed
out. Team markets show the archived pregame lists by team when available.
An unavailable report leaves injury status unknown. A missed game alone does
not establish an injury.

**Comparing both teams.** A game-line link carries both team names. The two logs
show the most recent games first and use the same season, phase, and pregame cutoff.
The score lists the team at the top of each log first. Each hit rate divides hits
by recorded games, including pushes. A missing result never enters that count.

- For a game total, both logs use the combined final score against the chosen line.
- For Boston +5.5 against Charlotte, the left log scores Boston’s margin +5.5.
  The right log scores the margin of each team that played Charlotte +5.5. A
  five-point Charlotte win counts as a hit for its opponent. A six-point win is a miss.
- Team totals compare points scored with points allowed. Winner markets use margins.
- **Detailed history** switches the chart and game log to the other side or to
  head-to-head games when available. Shared meetings count once per team and
  once in the head-to-head record. The two team records are never pooled.

**Player props.** NBA and NFL props mark games with a gold diamond when a
same-position teammate was listed out in the latest saved ESPN report within
24 hours before the game. Date-only sources use the beginning of the game day.
Position matching uses the listed role on that team through that game, including
broader guard and forward groups when the source only provides those roles.
The game log includes the names and report times. Questionable status, missing
reports and missing box-score rows alone do not establish an injury.

Use **Same-position teammate** to choose any qualifying absence or one teammate.
The chart, hit count, rolling statistics, minutes and game log use only the matching
prior appearances. The comparison shows games both players appeared in when
available. Overlapping absences are identified to help interpret small samples.
Clear the selection to restore all games. These descriptive comparisons do not
change forecasts or imply that an absence caused a change in performance.

Matchup-header links select points scored. Missing
components remain unavailable, and missing or ambiguous names never select an unrelated player.
Current-season NBA history uses the published [ESPN box scores via SportsDataverse](https://github.com/sportsdataverse/sportsdataverse-data/releases/tag/espn_nba_player_boxscores)
before the slower NBA Stats endpoint. One completed appearance is enough to show the game log,
statistic and prompt hit count; rolling forecasts still require their full history window.
NBA player IDs are retained when verified against the NBA API client registry; unmatched IDs
remain provider-qualified. DNPs, incomplete games and other season phases are excluded.
Market links load their requested season/player scope directly, and simultaneous callbacks
share one download. The dashboard checks active-season history on startup and repeats
the check every five minutes. Refresh still bypasses the cache. Backtest and comparison
methods wait for an in-progress history update and reuse the same published inputs.
Source outages are reported separately and valid saved inputs remain available.
Updated inputs invalidate forecast caches while preserving each forecast’s cutoff.
Historical page navigation reads compatible local data immediately, then refreshes expired
data in a bounded background worker. First-time downloads also run in the background,
with local loading feedback and a half-second completion poll. The linked chart resolves
its player/statistic directly without waiting for the dropdown callback chain. The page
applies updated revisions when ready; original retrieval timestamps and refresh failures remain visible. Historical model
and backtest callers keep their normal synchronous freshness checks.
Upcoming schedules and public Kalshi/Polymarket pages also reuse their SQLite caches under
`data/` while automatic updates run. Slow or unavailable APIs do not hold cached page loads
open. Updates for the same resource are deduplicated, failed updates back off for 30 seconds,
and manual Refresh / Pull Live Markets still requests a fresh response. Live exchange quotes
keep their original timestamps and label background updates; a brief cache check publishes
completed updates promptly, then resumes normal polling. Polymarket discovery uses stable, broad request dates plus
exact local time-window filtering, so reopening a game list can reuse its saved response.
NCAAF player links open a saved-history player view using prepared college boxes without
downloading data; career summaries remain NBA/NFL only. First/last touchdown props show available
touchdown counts, with an explanation that scorer order is unavailable in box scores.
After following a history link, the first click on **FanDuel Market** returns to the
last saved game, snapshot and market tab. Player-header links also reopen and scroll
to that player's exact market. The return location is retained per sport for the
browser tab's session. **Back to upcoming games** still opens the schedule.

Each saved game also has a **Mispricing Filter** tab beside Game Lines and the player-prop tabs.
**Apply Criteria** has its own Game Outcome and Player Forecast selectors and probability and edge
thresholds for highlighting market tabs. In **Quick Filtering**, expand **Settings by market type** to set
methods and thresholds for game totals, spreads, Points, Rebounds, Combos and other available markets.
For example, use PPP + EPA on spreads, ELO on game totals, and WHP + UO on player points.
**Settings for individual prompts** can override those settings for a particular player or team.
Each blank threshold inherits independently from the broader setting. Clear a method list to skip
that market or prompt. All lines and sides of a prompt use the same settings. Choose **Use defaults for
every prompt** in the bottom section to run with the same default methods and thresholds across markets.
Each selection must exceed both thresholds under every assigned method. Missing estimates exclude the
selection. NBA FanDuel scans with a uniform probability threshold of 80% or higher
rank by filter probability with edge breaking ties. Other scans rank by edge.
The first table shows up to three qualifying selections. The next shows the remainder.
Edge is the filter probability minus the quoted implied probability, in percentage points.
Duplicate selections appear once, and unavailable model estimates/prices are
excluded with a count. Changing the game, snapshot or Quick Filtering inputs requires another run.
Changing Apply Criteria does not change Quick Filtering settings or results.

Under **Backtesting**, expand **Game Outcome** for PPP, EPA and ELO / Power Rating,
or **Player Stats** for Weighted Historical Performance, Usage & Opportunity,
Opponent-Adjusted Matchup and Pace & Game Environment. Each model has a separate
page for the selected sport with its evaluation approach, required inputs,
saved market snapshot count, current settings read from the model, and a model
documentation download. Selecting a different sport updates the current model
page and its settings. Links and browser back/forward navigation are supported.
Each methodology page also includes **Run backtest**, team/player and statistic
filters, an optional evaluation date range, game count and error tolerance.
Player pages accept an optional fixed reference line for Over probability scores.
Runs use saved inputs, fixed model defaults and earlier available observations
at each game’s cutoff; opening a page reloads its latest saved report.

Results include event accuracy with a Wilson interval, MAE, RMSE, bias, sample
error variance/SD, within-tolerance accuracy, 80% predictive interval coverage,
Brier score, log loss and a prior-data baseline. Six charts show predictions
versus actual outcomes, agreement, residuals, rolling MAE, calibration and historical interval accuracy.
The forecast error histogram displays exact mean bias, median, sample SD, sample
count, MAE and RMSE above the plot. Hover a statistic for its definition, min/max,
quartiles and 5th/95th percentiles. Errors are predicted minus actual; sample SD
uses the n−1 denominator and is unavailable for a single observation. Notes below
the error, calibration and rolling-error charts explain their interpretation.
Individual reports use a trailing five-observation MAE; methodology comparison error charts
use ten. Performance Summary instead plots trailing ten-observation 80% range accuracy.
Game calibration checks home wins, while player calibration checks Over a fixed
reference line, excluding pushes. These are not separate calibration checks of
every sportsbook spread, total or alternate player line.
Game pages switch between home margin and total points. A detailed table,
skipped-game reasons and CSV export support inspection. Reports and model replay
caches stay in ignored `data/backtesting/`. NBA Game Outcome dashboard runs download
missing public historical seasons plus earlier training/calibration data, with progress
shown in the backtest panel. Later runs reuse the saved inputs. For example, GSW + 400
selects GSW's latest 400 eligible completed games across seasons. It does not cap a
single saved season or a league-wide sample first. Source failures or an insufficient
date range are reported instead of silently treating 50–60 games as the requested 400.
NBA EPA evaluates independent box-score targets using only earlier reconciled event
states; held-out target events are not needed. No Odds API credits are used.
See [backtesting details](docs/BACKTESTING.md).

NBA and NFL each include **Visualized In-Game Data** in the left navigation.
Choose a season, phase, team and recorded game. NBA shots appear on a maple
court with regulation markings, made/missed symbols, player/period/result filters,
and half/full court views. Select an individual shot/play to isolate it. Legacy shot coordinates are converted from tenths of
a foot; free throws are excluded. The summary/table include filtered attempts
outside the current view, and the chart reports hidden heaves or missing locations.
NFL offensive plays appear on a striped field with end zones, yard lines and NFL
hash marks. Filter by offense, passer/rusher/receiver, period, play type and drive.
Horizontal position uses recorded line of scrimmage and yards gained; vertical
left/middle/right lanes are explicitly schematic, not measured player routes.
All plays face the same direction; incomplete passes use actual gain rather than
intended air yards. Hover for play details and expand **Event details & CSV export**
for the full filtered records.

Existing NBA play-by-play archives and nflverse raw CSVs are reused. Missing NBA
games use the official NBA CDN play-by-play endpoint; an uncached NFL season
downloads its nflverse play-by-play once. Saved season files are indexed once per
file revision under ignored `data/cache/in_game/`, and only the selected game's
events reach the browser. **Refresh game list** updates the catalogue; **Refresh
game data** checks the source for that game's events (NFL refreshes the season
source). Source timestamps and refresh-fallback notices are shown. These are
recorded events rather than a live tracking feed; coverage, including older NBA
CDN games, depends on the provider. Unavailable games show a message, not synthetic
locations. No paid odds requests are used. Run `python scripts/check_in_game.py`
for offline coordinate, cache, filtering and navigation checks.

NFL drives can be selected from either team's drive list or the labeled drive
dropdown. Each list shows the drive result and recorded offensive-play count/net
yards; the focused field labels plays in drive order. Personnel and play-calling
breakdowns follow the same team, drive, period, player, play-type and individual
play filters. When all drives are selected, each offense and opposing defense
retain separate percentage denominators.

**Load / refresh personnel & coverage** retrieves optional nflverse
[participation](https://nflreadr.nflverse.com/reference/load_participation.html)
and [FTN charting](https://nflreadr.nflverse.com/reference/load_ftn_charting.html)
season files, joined by exact NFL game/play IDs and indexed locally. Saved
charting is reused automatically without another download. Participation is
available from 2016; from 2023 onward, FTN participation is released after the
postseason. The public FTN charting subset starts in 2022 and can arrive during
the season. Missing or failed supplementary downloads leave the base game usable.

The breakdowns include offensive personnel (11/12/21 packages when the recorded
counts support them), defensive DL/LB/DB personnel, run/dropback share, offensive
formation, man/zone, coverage schemes, box counts, pass rushers, blitzers, play
action and RPO. A dropback includes passes, sacks and marked QB scrambles; kneels
and spikes are excluded from run/dropback shares. Coverage percentages use the
selected dropbacks faced; personnel percentages use selected offensive plays.
Every percentage includes Unknown in its denominator and shows recorded/eligible
counts. No missing value is counted as a recorded No. Defensive formation is
shown only when explicitly supplied; positional personnel never implies a front,
alignment or coverage call. Exact raw packages and charting values are included
in event details/CSV exports. Sources and timestamps are displayed with attribution
to FTN Data or NFL NextGenStats via nflverse under CC BY-SA 4.0.

NBA, NFL and NCAAF also have a separate **Kalshi Market** page. It reads Kalshi's
[public REST market-data API](https://docs.kalshi.com/getting_started/quick_start_market_data)
directly; no Kalshi API key, account connection, paid odds subscription or The Odds
API credits are required for these public reads. Choose a game window, open a
game card and select a market category. Provider milestone links associate each
game with its winner, spread, total, player and other contracts; no fuzzy team
matching or synthetic contracts are used. Coverage depends on what Kalshi lists.
Game cards and detail headers use the same local team logos as FanDuel. Each
category displays expandable market groups with selection ladders and separate
Yes/No rows styled like FanDuel: **Market odds**, **Market implied probability**, **Calculated
probability**, **Model fair odds** and **Edge**. Implied probability uses that
side's ask divided by its payout; No asks are not inferred from Yes asks. Missing
asks remain unavailable. Longer groups have a **Show more** control. The sortable,
filterable quote table and CSV export remain under **Detailed quote table & CSV export**.
Quotes render as soon as they are fetched, independently of historical model fitting.
Calculated probabilities and criteria highlights fill in on the existing rows when ready,
preserving open market groups. Missing or slow model history does not hide market odds.

**Pull all markets** on a game card or the game page saves one JSON/CSV pair for
the linked game under `data/kalshi_market/<sport>/<game>/All_Markets/`. Use **View**
to switch between live prices, a whole game and previously saved individual tabs.
**Refresh & save tab** saves just the displayed category. The game pull batches
up to 20 event groups per request and reports missing categories. Previously
fetched prices are marked stale and excluded from filters. A pull with no fresh
contracts leaves earlier archives intact.

NBA offers **Player Props** plus Points, Rebounds, Assists, Threes, Combos,
Defense and Turnovers where listed. The narrower tabs reuse the same contracts
and each ticker is scanned once. Protected props have their own tab. NBA and
NFL **Additional Information** shows current team injury and roster reporting.
NFL venue and kickoff conditions require a unique scheduled matchup within
90 minutes of the exchange start. Team news can still load without venue details.

Click an active market price to add or remove a contract in the session's
**Kalshi selections** slip. Taking the opposite side replaces the prior side.
The slip keeps the ask, timestamp and available model estimate from the click
and adds the cost of one contract per selection before fees. Each contract
settles independently under its own rules. The slip creates no orders.

Each game's **Mispricing Filter** tab offers PPP/EPA/ELO game methods and
WHP/UO/OAM/PGE player methods. NBA also offers PACE, AODE, FF, PTR and ILA.
The method selectors show the latest historical dates used for each forecast.
**Apply Criteria** retains its single-method selectors and
thresholds. **Quick Filtering** supports methods and thresholds by market type and by individual player
or team prompt, plus the bottom **Defaults for all prompts** section. Clear a method list to skip that
market or prompt. Both thresholds must pass under every assigned method. Both sections
scan all linked live categories, show the
top three qualifying selections by edge, then the remaining matches. Applied
criteria also highlight matching rows in the category tabs. Quick Filtering shows each method's
probability/edge and ranks by the lowest edge. Edges are percentage
point differences before trading fees. Inactive contracts and missing estimates
are excluded. Filtering a saved game uses the entire archive. Filtering a saved
tab uses only that category. Neither operation mixes live prices into the saved quotes.

Calculated probabilities reuse the existing historical forecasting services with
an explicit away/home matchup and a cutoff no later than kickoff. Integer
threshold equality belongs to its binary settlement side, rather than being
removed as a sportsbook push. Supported full-game winners, spreads, totals,
team totals and mapped player stats receive estimates. These include explicitly
identified single-player NBA stat combinations and NFL passing touchdowns.
Unmatched players, unsupported periods, range/scalar or protected contracts, and partial-payout tie rules
retain their quotes with unavailable model probabilities. Forecasts do not use
live score state. Price polling reuses calculated probabilities; changed contract
definitions or forecast methods trigger calculation, and explicit scans can retry
missing historical data.

Game discovery refreshes once a minute while the page is visible. The selected
game/category polls every **30 seconds** by default, with **2, 5, 10 seconds** or
**Paused** available. Polling stops on other pages and when viewing a saved
snapshot. This is periodic REST data, not a continuous streaming connection or
a latency guarantee. The provider's metadata update time is not used as a quote
timestamp: the page shows when each API response was fetched, and failed pulls
explicitly identify previously fetched data. The server shares a two-second
quote cache across browser sessions and handles cursor pagination.

Price polls update changed quote cells in place, preserving expanded market groups.
Unchanged game lists, headers and category controls are retained during refreshes.
The detailed table and settlement rules load when expanded, using the current
snapshot without another API request. Slow requests suppress overlapping quote
polls; game discovery does not block requests for unrelated quotes. These display
optimizations also apply to the shared Polymarket presentation.

Switching between FanDuel, Kalshi and Polymarket shows the selected market locally
in the browser, without waiting for data or model callbacks. Each provider keeps
its last game controls, snapshot, expanded markets and results mounted. A new game
shows a loading status until its matching context arrives. Hidden market pages
skip quote rendering and forecast work. Returning to a current game list reuses
the displayed catalog for up to one minute for exchanges and five minutes for
FanDuel; timer updates, changed sport/window and explicit refreshes still check
the source. Refresh indicators leave existing game cards visible and usable.

FanDuel game pages display saved quotes before running the selected forecast in
bounded background workers. Probabilities and comparison graphs appear when the
unchanged model calculation finishes; polling while it runs does not rebuild the
market groups. Returning to an unchanged game retains its existing result.

Kalshi and Polymarket also save assembled game/category views as timestamped JSON
under `data/kalshi_market/.cache/page_views/` and
`data/polymarket_market/.cache/page_views/`. A revisit can read that view immediately,
including after an app restart, while current quotes load outside the navigation
request. The initial load also completes when periodic polling is paused. Manual
**Pull Live Markets** still refreshes and archives explicitly, and an older
background response cannot overwrite its page cache. Market Summary uses the same
nonblocking quote readers. Saved prices retain their actual quote timestamps;
missing prices and failed updates are never presented as fresh data.
`scripts/check_page_speed.py` checks cold reads, restarts, manual-pull ordering,
paused loading, blocked-source responsiveness and exact forecast display equivalence.

Quotes show Yes/No bids and asks, last trade, fractional contract volume, open
interest and contract status. Dollar-string/fixed-point fields take precedence
over legacy integer cents. Missing prices remain unavailable. Values in the
market groups and table are cents per contract; they are not forecasting-model probabilities or
guaranteed executable prices. Full settlement rules and contract notional are
available below the table and in quote tooltips; ties, protected props and other
settlement rules can differ from sportsbook bets.

In each Kalshi game's **Game Lines** tab, expand **Forecast distributions** below
the market sections for the selected PPP/EPA/ELO method's home-margin and total-points
probability mass and cumulative graphs. They reuse the same fitted settlement
functions as the calculated contract probabilities, including NBA's no-tie rule.
Graphs mount only on expansion; quote polling does not refit them. Truncated display
tails are reported without rescaling. **Show more selections** is a plain text
footer action beneath each market ladder, with mouse, Enter and Space support.

Individual category archives use `data/kalshi_market/<sport>/<game>/<category>/`.
The View dropdown reopens previous snapshots without requesting fresh prices. The table also
exports its displayed records as CSV. Automatic polls update a bounded shared
response cache under `data/kalshi_market/.cache/`, rather than producing a file
every few seconds. This exchange cache is separate from model inputs so quote
updates do not invalidate saved model/backtesting calculations. This page only
reads public market data; it has no order-placement or account-access integration.

For lower-latency streaming, Kalshi's
[WebSocket API](https://docs.kalshi.com/getting_started/quick_start_websockets)
requires a Kalshi API key ID, timestamp and RSA-signed handshake using the
account's private key on the server, including for public ticker channels.
That authenticated streaming connection is not configured by this public REST
page. No extra dependencies or credentials are needed for the implemented page.
Run `python scripts/check_kalshi.py` for offline pricing, cache, pagination,
snapshot, navigation and polling checks.

NBA, NFL and NCAAF also have a **Polymarket Market** page with the same logo
cards, matchup headers, category tabs, expandable selections and detailed CSV
table. It uses Polymarket's [public Gamma API](https://docs.polymarket.com/market-data/discover-markets)
to discover current league series and group companion events by the exact
provider game ID. Scheduled start times come from the event's `startTime`.
Existing local logos are preferred; provider logos cover additional college teams.

Live bids and asks come from [batched CLOB order books](https://docs.polymarket.com/market-data/prices-order-books),
using each outcome's actual token ID (or Protocol V2 position ID). Outcome names
are retained, including team names and Over/Under. Empty books stay unavailable;
Gamma reference prices are not substituted. Each outcome has a separate FanDuel-style
row showing **Market odds** in American format and **Market implied probability**.
For both exchanges, implied probability is the outcome's own ask divided by its payout;
the other outcome's quote is never inferred as its complement. Raw bid/ask prices in
cents remain in the expandable detailed table and CSV export. Volume is USD from
metadata and may update less frequently than quotes.
These public reads require no account, API key, wallet or additional dependency.

Game discovery refreshes every minute. Selected-category quotes poll every five
seconds by default, with 2/10/30-second and pause options. Leaving the page or
viewing an archive stops quote polling. **Pull Live Markets / Save snapshot**
saves full JSON and CSV under ignored `data/polymarket_market/<sport>/<game>/<category>/`.
Automatic refreshes use a bounded shared cache in `data/polymarket_market/.cache/`;
failed refreshes label previously fetched data with its original timestamp.
Saved snapshots reopen without API requests. Only public market-data endpoints
are connected; the page does not place orders. Run
`python scripts/check_polymarket.py` for offline discovery, pricing, snapshot and UI checks.

The separate **Odds API** tab shows combined credit usage as a donut chart, with used, unused and total credits, plus a table of each configured connection's balance, status and last check. Add your keys to the ignored `.env` file and restart `python app/index.py`:

```dotenv
ODDS_API_KEY=your_primary_api_key_here
ODDS_API_KEY_2=your_backup_api_key_here
ODDS_API_KEY_3=your_second_backup_api_key_here
ODDS_API_KEY_4=your_third_backup_api_key_here
ODDS_API_KEY_5=your_fourth_backup_api_key_here
ODDS_API_KEY_6=your_fifth_backup_api_key_here
```

Backup keys are optional. The app tries configured keys in order, moving to the next key when the provider explicitly reports `OUT_OF_USAGE_CREDITS` or a saved balance shows zero remaining credits. It rechecks an exhausted allowance through the free sports endpoint after five minutes so it can use replenished credits. A quota error that may have incurred a charge stops the pull, as does exhaustion of all configured allowances. Identical key values are counted once. Raw credentials stay on the server. [The Odds API error codes](https://the-odds-api.com/liveapi/guides/v4/api-error-codes.html#out-of-usage-credits)

Usage comes from each key's `x-requests-used` and `x-requests-remaining` headers on the free `GET /v4/sports/` endpoint. Counters cover each subscription's current quota cycle across all sports. Subscriptions can reset on different dates. Usage loads when Odds API is opened, refreshes every five minutes while visible, and can be checked immediately using **Connect / Refresh usage**. Each connection has its own five-minute memory cache. A failed refresh labels saved counters explicitly. If a key's balance is unknown, combined totals are labeled partial and sum only reported balances. [The Odds API sports endpoint](https://the-odds-api.com/liveapi/guides/v4/#get-sports)

FanDuel Market loads public ESPN schedules without an API key. Choose a 7- or 14-day window to see dated cards with away/home teams, EDT start times (`MM/DD/YYYY HH:MM:SS EDT`, or Time TBD), venues, neutral-site labels, and game-detail links. Games are grouped by their displayed EDT calendar date, including evening games after midnight UTC. Live, completed, canceled, and postponed games are excluded. The FanDuel link opens the selected sport's sportsbook page. **NBA, NFL and NCAAF** cards offer **Pull Live Markets** beside **Game details**, saved snapshots and dedicated game views.

### Weighted Historical Performance player forecasts

[WHP implementation details](models/Player_Stats/Weighted_Historical_Performance/README.md)
cover source inputs, NBA/NFL/NCAAF windows, prior-season carryover, workload
decomposition, forecast uncertainty, pushes and market comparison. In a saved
game, open a player-prop tab to see **Market implied**, **WHP probability**,
**WHP fair odds** and **Edge**. The **Game Outcome Forecast Method** and **Player
Forecast Method** dropdowns sit side by side. Each shows the latest historical
game/performance date actually used by its calculated forecast underneath.
Player dates summarize the displayed prop category; individual player dates
remain in the model-value hover text. Uncalculated or unavailable forecasts are
labeled explicitly, and dates reset when the saved game/snapshot changes.
Existing NBA/NFL player logs are reused. Missing histories can be prepared with
`python -m models.Player_Stats.Weighted_Historical_Performance --prepare` plus
the sport, start and team arguments documented in the WHP guide; NCAAF requires
`CFBD_API_KEY`. No history preparation controls appear in the game view.

WHP uses up to 20 NBA, 16 NFL or 12 NCAAF appearances with independently replayed
forecast errors for dispersion. NBA looks up the current and two previous seasons;
NFL looks up the current and previous season;
NCAAF now looks up the current and two previous seasons, including targeted transfers.
Missing targets, insufficient samples, ambiguous players and first/last scorer
definitions remain unavailable with a reason. Anytime/total scorer TDs require
an authoritative all-scoring `touchdowns` target; passing TDs are not scorer TDs.
Criteria applies to calculated player selections and preserves the current tab.
The separate PPP/EPA/ELO selector controls NBA/NFL/NCAAF Game Lines.

NCAAF uses the same 17 football market keys as NFL and the existing CSV/credit
audit pipeline. College coverage depends on the selected event and FanDuel.
Only **Pull Live Markets** makes a paid odds request. College PPP/EPA/ELO reuse
school-scoped CSVs under `data/modeling/ncaaf`, prepared when a school is chosen
in Historical Data. See [NCAAF data and forecasts](docs/NCAAF_FORECASTS.md).
WHP forecasts and comparison audits are saved in
`data/modeling/player_stats/whp`; historical source observations stay in the
existing cache except for dedicated college sources and optional imports.

### API credit history

Market snapshots live in **`data/market_data`**. The former top-level `market_data` folder has been moved there; existing snapshots remain readable with the same filenames. New live pulls use this location automatically.

The Excel-readable credit ledger is **`data/API Log/api_credit_usage.csv`**. Each paid pull records its sport, matchup, game/event IDs, requested markets, exact `x-requests-last` credit charge, account counters when reported, timestamp in UTC and formatted EDT, and outcome. Missing charges remain blank and are labeled **Unreported** in the dashboard; they are never replaced with an estimated maximum. A request that fails after being sent is recorded as failed, with its reported charge or an unknown charge. Account identifiers are irreversible fingerprints; API keys are never written to this file. Generated snapshots and logs are ignored by Git.

The **Odds API** page places a current-month NBA/NFL/NCAAF composition pie beside the combined quota donut, followed by per-sport monthly credit metrics, an all-history daily usage line chart, and a searchable, sortable table with CSV export and an API connection column. These reports combine the local ledger for all configured keys without paid API requests. Charges and failed quota attempts are attributed to the key that made each request. The duplicate-request guard still applies after quota failover. Calendar months and daily totals use EDT (UTC-4), and timestamps display as `MM/DD/YYYY HH:MM:SS EDT`. The dashboard counts unknown charges separately from chart totals. Provider counters include activity outside this app. The local ledger assigns sports to requests it records. Run `python scripts/check_odds_accounts.py` for offline failover, quota, persistence and credential-isolation checks.

Existing saved NBA and NFL snapshots are imported into the ledger without making API requests. Reopening a saved game, repeating the same click, or restarting the app does not create duplicate log entries. The SQLite snapshot index can recover missing log entries without another paid pull. NBA pulls are logged as NBA and included in the same usage charts and history table. The ledger and reports support all three sports.

### NBA live markets and PPP

NBA event-based EPV forecasting is available through `python -m models.Game_Outcome.EPA.NBA_EPA --seasons 2025 --home DET --away BOS --as-of 2026-10-20T03:48:47+00:00` and the NBA market forecast selector. It reconstructs possession scoring from public events, quarantines inconsistent games, fits pre-action expected possession values and signed team residuals, and calibrates a normal score-error baseline. The separate `python -m models.Game_Outcome.EPA.prepare_nba_epa --seasons 2025 --download` command remains a raw-input audit; subsequent audit runs without `--download` are offline. See [NBA EPA/EPV setup](models/Game_Outcome/EPA/NBA_EPA_SETUP.md) for preparation, reconstruction results and research limitations.

NBA shares the NFL market-page structure: team-logo cards, bold latest-pull timestamps, a different background for data pulled within 24 hours, saved snapshot selection, an in-game **Pull Live Markets** button, collapsible player ladders and Game Lines comparisons. NBA cards and matchup headers use local PNGs from `app/images/NBA/Team Logos`; NFL uses its local PNGs. LA Clippers matches the `Los Angeles Clippers.png` filename. Abbreviations appear in the badge only when a local file is missing.

Team logos for NBA, NFL, and NCAAF live in `app/images/` and are served through the dashboard's local image routes.

For early NBA games, open a matchup and select **Get game lines · 0 credits**.
The public odds-fetcher file can supply FanDuel moneylines, spreads and totals
updated within 30 minutes. ESPN can list games before either feed has prices.
**Pull Live Markets** also checks the public file when The Odds API has no
matching event or returns no prices at zero cost. It never retries a paid pull
to fill in missing markets.

**Pull Live Markets** requests **13 FanDuel keys** for a matched NBA event, costing **up to 13 credits** according to returned markets. Actual cost comes from response headers. Keys follow [The Odds API's market list](https://the-odds-api.com/sports-odds-data/betting-markets.html).

| Category | Keys |
| --- | --- |
| Game Lines | `alternate_spreads`, `alternate_totals` |
| Points / Rebounds / Assists / Threes | `player_points_alternate`, `player_rebounds_alternate`, `player_assists_alternate`, `player_threes_alternate` |
| Defense / Turnovers | `player_blocks_alternate`, `player_steals_alternate`, `player_turnovers_alternate` |
| Combos | `player_points_assists_alternate`, `player_points_rebounds_alternate`, `player_rebounds_assists_alternate`, `player_points_rebounds_assists_alternate` |

Snapshots use `data/market_data/nba_<home>_<away>_<game-date>_<UTC-snapshot-timestamp>.csv`. Paid pulls also use `data/cache/nba_markets.sqlite3`. Public game lines use a `_public.csv` suffix. Opening a game reads saved files. NBA and NFL records stay separate even if ESPN IDs coincide.

**PPP** defaults to the NBA-specific model in [models/Game_Outcome/PPP/NBA_PPP.py](models/Game_Outcome/PPP/NBA_PPP.py). Select **EPA** for the independently fitted public event-based EPV model in [models/Game_Outcome/EPA/NBA_EPA.py](models/Game_Outcome/EPA/NBA_EPA.py). The selection updates probability/fair-odds headings, values, Edge and all four charts. On Game Lines, Apply Criteria evaluates **both teams' spreads and both Over/Under totals**, using defaults of 75% probability and 5 percentage points Edge. Both must be strictly exceeded. Matching rows receive a highlighted border, including rows beyond Show more; a summary reports spread/total match counts or explicitly says that no markets match. Player props use the separate WHP model when history and calibration are sufficient; missing estimates are explicitly unavailable.

Each market initially shows at most six selections. Apply Criteria keeps extra
selections collapsed; use **Show more** to reveal them and the bottom **Show less**
control to collapse them again. Applied criteria also add gold segments, fill
and markers to qualifying lines in both teams' spread charts and the Over/Under
charts. These use the same probability and Edge checks as the table rows.

NFL and NBA also offer **ELO / Power Rating** in the forecast selector. It uses
sequential neutral Elo, ridge point-margin strengths, a separate positive
offense/defense and drive/possession scoring model for totals, and fitted
chronological Elo/margin reconciliation. ELO has independent frozen estimates;
selection updates probability, fair odds, Edge, highlights and all four charts
without pulling odds. PPP remains the default. See [the ELO documentation](models/Game_Outcome/ELO/README.md)
for exact lookbacks, offseason carry, initial parameters and normal-baseline
limitations. NCAAF has its own college-only ELO model and calibration.

The NBA model uses the existing NBA Stats/SportsDataverse box-score adapters, estimated shared possessions, the EPA note's section 6.2 additive PPP baseline and section 6.3 shared pace, with chronological score-error calibration. Observations and frozen estimates live under `data/modeling/nba`. First estimates may download public statistics; this consumes no Odds API credits. See [model details](models/Game_Outcome/PPP/README.md#8-nba-specific-ppp-implementation) for definitions and limitations.

### NFL live market snapshots

The game-detail view has its own **Pull Live Markets** button. Opening a game checks `data/market_data` and displays saved snapshots without requesting odds. A button click explicitly requests a fresh snapshot, writes a new CSV, selects that snapshot immediately, and updates the game card's latest-data time. The detail button uses the same FanDuel-only 17-market package and duplicate-click protection as the card button.

With `ODDS_API_KEY` configured in `.env`, click **Pull Live Markets** on one NFL game to save its current FanDuel odds. The app resolves the ESPN matchup to a unique Odds API event using both teams and commencement time through the free events endpoint. It then makes **one** current event-odds request with `bookmakers=fanduel`, American odds, and these **17 market keys**:

| Category | Requested keys |
| --- | --- |
| Game | `alternate_spreads`, `alternate_totals` |
| Passing | `player_pass_yds_alternate`, `player_pass_tds_alternate`, `player_pass_attempts_alternate`, `player_pass_completions_alternate`, `player_pass_interceptions_alternate` |
| Receiving | `player_reception_yds_alternate`, `player_receptions_alternate`, `player_reception_tds_alternate` |
| Rushing | `player_rush_yds_alternate`, `player_rush_attempts_alternate`, `player_rush_tds_alternate` |
| Touchdowns | `player_anytime_td`, `player_1st_td`, `player_last_td`, `player_tds` |

The [event-odds pricing rules](https://the-odds-api.com/liveapi/guides/v4/#usage-quota-costs-4) charge for distinct markets returned and bookmaker groups, so this configuration costs **up to 17 credits**, with lower charges when markets are unavailable. Player counts and numbers of alternate thresholds do not increase the number of market types. No main player-prop markets, `player_tds_over`, broader alternate categories, other bookmakers, or historical endpoints are added. The actual `x-requests-last` charge is displayed; a missing cost header is shown as unreported.

After a pull, the game card only updates **Latest data** directly beneath **Game details**, in the same footer as Pull Live Markets. Saved times use `MM/DD/YYYY HH:MM:SS EDT`; for example, `2026-10-19T23:35:23+00:00` displays as `10/19/2026 19:35:23 EDT`. All displayed timestamps, including game kickoffs, saved snapshots, API connection checks, source updates, and retrieval statuses, use EDT (UTC?4) and the same numeric format. Stored UTC timestamps and CSV filenames are preserved. UTC timestamps remain unchanged in the stored CSV data and filenames. Click the card or Game details to enter the saved-game view. It follows the supplied FanDuel examples: an Eastern-time matchup header, Game Lines / Passing Props / Receiving Props / Rushing Props / TD Scorer Props tabs, collapsible player markets, alternate selection ladders, blue American-odds boxes, and Show more controls. Only returned categories and selections appear; the Unavailable Markets panel is removed. Threshold labels preserve the actual integer-stat meaning: Over 174.5 passing yards is 175+ yards; Under lines retain the provider's exact threshold. Source responses update the account usage cache used by the Odds API tab.

Each pull writes a separate CSV in **`data/market_data`**, for example `nfl_sf_wsh_2026-10-19_20261019T233523000000Z.csv`. The filename is `nfl_<home abbreviation>_<away abbreviation>_<Eastern game date>_<UTC snapshot timestamp>.csv`. Every outcome gets a row with event IDs, teams, abbreviations, game date, snapshot time, market category/key, player/team, selection, line, American odds, and source update time. The first row also includes snapshot metadata and the complete original API response as JSON cells, preserving source fields beyond the displayed markets. Existing SQLite-only pulls are exported from the fields already saved; the original API response cannot be reconstructed if it was not previously retained.

Saved CSVs are loaded on the next visit without an API request, including when the SQLite index is missing. The existing `data/cache/nfl_markets.sqlite3` remains a secondary snapshot index and duplicate-request guard. Stores retain the actual paying account's fingerprint; history includes both configured keys, so switching to the backup does not hide primary-key snapshots. Generated CSVs are ignored by Git. Keep a key configured in either slot to reopen its saved data. Game-detail links such as `#nfl-game-401873011` can be bookmarked and restore the NFL market view after reopening the app.

Only the button initiates a paid request. Opening pages, refreshing schedules, switching snapshots/categories, and expanding saved markets do not pull odds. The clicked button is disabled while loading; identical click identifiers are deduplicated across app restarts. A failed or timed-out paid request is not automatically retried, since its charge may already have been applied. Another deliberate click requests a fresh snapshot. Unmatched or ambiguous games are rejected before any paid request.

Schedules load only while FanDuel Market is selected, refresh every five minutes, and are cached by sport/day in `data/cache/schedules.sqlite3`. **Refresh upcoming games** bypasses the cache. Source failures are shown explicitly, including dates with missing coverage or saved schedules. Historical filters do not restrict the upcoming schedule. NCAAF schedules cover FBS teams and do not require `CFBD_API_KEY`; the key is still required for NCAAF historical imports.

## Parlay analysis slip

In a saved FanDuel or DraftKings game, click **Market odds** to add or remove
a leg. Each book has a separate parlay slip. Each leg shows market implied probability, default
PPP/WHP probability and fair odds. The footer shows leg count and combined
market/calculated odds and probabilities. Collapse, individual removal, Clear
all and browser-session persistence are included. Same-game combinations are
explicitly labeled as independent-leg estimates.
See [pricing, push handling and limitations](docs/PARLAY.md).

## Run locally

Requires Python 3.11 or newer. From this repository in PowerShell:

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements/requirements.txt
.\.venv\Scripts\python.exe app/index.py
```

Store local settings and API keys in `.env` at the repository root. Git ignores this file. If you need to set up a new `.env`, you can create it manually or copy `.env.example` as a starting point. The dashboard, history updater, and utilities load `.env` directly, so you can delete `.env.example` without affecting an existing setup.

Open **http://127.0.0.1:8050**. Use `--port 8051` to change the port, or `--debug` for development. The default server listens locally. Stop it with Ctrl+C.

On Windows, the dashboard reserves its listening address and port. If the address is already in use, the new launch prints a message and exits. Use the running dashboard or select a different port. Debug mode enables development tools with a single server process.

With the virtual environment activated, run `python app/index.py` or launch the server directly with `python app/app.py`.

Running `app/index.py` directly also selects this project's `.venv` automatically when it exists, so an IDE Run button using system Python can still launch the app. VS Code's default interpreter is configured to use `.venv`. Install the requirements with the setup command above when creating a new environment.

Select NBA, NFL, or NCAAF, then choose a season. NBA and NFL offer team/player statistics; NCAAF offers teams only and automatically resets the mode to Teams when selected. The selected scope loads automatically when you open the page or change a filter, populating **Team or player** and **Statistic** from the actual observations. You can also click **Load historical data** to retry. Selectors are disabled with a source-status message when no data can be loaded. The game log hides Game ID for every sport and omits Week for NBA. It supports filtering, sorting, and pagination. **Export loaded dataset** downloads all loaded rows and numeric statistics as CSV.

Player statistics are filtered by the selected player's position and available observations. Football kickers see kicking stats, defenders see defensive stats, and offensive players see their relevant stat families. Relevant zero values remain selectable. NBA positions share the same basketball box-score metrics. If a historical position label is unavailable, football options use only that player's recorded stat families. An incompatible statistic is replaced automatically when you switch players. Existing player caches without position metadata refresh automatically on their next load.

In player mode, the first analysis filter is **Team**, followed by **Player**. Choose a team to narrow the player list and the selected player's current-season games, or select **All teams** to include every loaded team. The career graph always covers the selected player's full available history across teams. **Statistic type** selects a category, and **Statistic** then lists its detailed measures—for example **Passing → Passing yards / Passing touchdowns / Completions**. Categories also respect position relevance. Basketball uses categories such as Scoring, Shooting, Rebounding, Playmaking, and Defense. Changing a team, player, or category preserves compatible choices and replaces incompatible selections automatically. These analysis filters use the loaded dataset without additional source requests.

NFL team statistics include **Scoring → PF (Points for) / PA (Points against)**, joined to actual final scores from the nflverse schedule. Missing scores stay unavailable, while zero-point games remain valid. Older NFL team caches refresh once to add the scoring fields.

Starting the Python server does not download data until you open the page. Opening the dashboard loads its default scope, using the local cache when available. No sample statistics are presented as real observations.

**Performance over time** uses bars for the selected statistic and the next-appearance baseline, with the prior rolling-window mean kept as a line. It labels games with their date and **away @ home** matchup, for example `2025-11-01 · GSW @ TOR`. Longer game logs show a readable subset of axis labels; every point's hover shows its date and matchup. The next-appearance baseline has no fabricated future date or opponent.

Selecting **Players** for NBA or NFL adds a **Player career** graph directly below the performance graph. It loads every published season available from the selected sport's summary source, matches the player by ID across all teams, and follows the selected statistic and regular/postseason phase. Counting statistics such as points use **season averages per game**, calculated from the season total and the player's recorded games. Rate statistics keep their source units, and seasons with missing data appear as gaps. The caption reports source coverage and failed seasons. The first load can take longer. Summaries are shared across players and saved in `data/cache/career.sqlite3`.

## NFL PPP market probabilities

The **Forecast method** dropdown above the saved NFL market tables offers **PPP** (default), **EPA** and **ELO / Power Rating**. Selecting a method changes the probability and fair-odds columns, Edge, criteria highlighting and all four comparison charts. `models/Game_Outcome/EPA/EPA.py` implements signed opponent-adjusted passing/rushing EPA, a trained points-per-drive/EPA scoring bridge, and historical score-error uncertainty from the supplied EPA research PDF. All methods use cached observations and saved quotes; switching methods never pulls live odds. Their archives have independent method prefixes. Run EPA independently with `python models/Game_Outcome/EPA/EPA.py --seasons 2025 2026 --home BAL --away CIN --as-of 2026-10-19T23:35:23+00:00`. See [the EPA model documentation](models/Game_Outcome/EPA/README.md) for formulas, configuration and limitations.

`models/Game_Outcome/PPP/PPP.py` implements the supplied PPP strategy document's sections 1–5 using joint opponent-adjusted efficiency, shared drive pace, separate non-offensive scoring and the section 4.1 normal baseline. Spread/total variances come from chronological held-out forecast errors, rather than the PDF's illustrative standard deviations. Public NFL schedules, team box scores, play-by-play and player snap counts are prepared in `data/modeling/nfl`; no Odds API credits are used for modeling.

On a saved NFL game's **Game Lines** tab, every alternate spread and total shows **Market odds**, **Market implied**, **PPP probability**, and **PPP fair odds**. Whole-point lines account for pushes; hover the PPP cells for win/loss/push probabilities. Four charts below the markets separately compare each team's handicap, Over, and Under, using teal PPP and blue market-implied probability lines with transparent fills at the saved lines. Spread labels include the team and handicap, such as `Baltimore - 3.5`. Bookmaker margin remains included in the market probabilities. Player props retain their existing layout. Estimates are saved and reused after restarting; missing model data shows an explicit message alongside the saved market quotes.

Prepare data or run the model separately with `python models/Game_Outcome/PPP/PPP.py --seasons 2025 2026 --home SF --away WSH --as-of 2026-10-19T23:35:23+00:00`. See [models/README.md](models/README.md) for source definitions, formulas, validation requirements, cache behavior and limitations. This is the report's normal baseline; key-number probabilities are approximate and no weather or injury adjustment is assumed.

## Usage & Opportunity player forecasts

NBA/NFL saved FanDuel games offer **Usage & Opportunity (UO)** in the **Player
Forecast Method** dropdown, alongside the default WHP method. UO simulates saved
team workload, player participation/share scenarios and efficiency to show **UO
probability**, **UO fair odds** and **Edge**. Apply Criteria uses the selected
method. Hover a forecast for workload, predictive intervals, simulation error,
last source date and EV. Reading a snapshot never pulls odds or downloads source
history for NBA/NFL. NCAAF supports UO through its college adapter and prepares
missing CFBD inputs on first use; later views reuse saved CSVs.

The implementation, exact NBA/NFL lookbacks, season carryover, supported markets,
input requirements and limitations are documented in
[`models/Player_Stats/Usage_Opportunity/README.md`](models/Player_Stats/Usage_Opportunity/README.md)
and its separate `UO_Implementation_Guide.pdf`. It uses the existing NBA and
nflverse box-score sources; routes, tracking chances, injuries and red-zone feeds
are not connected. NFL touchdown/order markets therefore remain unavailable in UO.

If player or team inputs are missing, prepare the required seasons explicitly:

```powershell
python -m models.Player_Stats.Usage_Opportunity --sport NBA --prepare --start "2026-10-25T23:00:00Z"
python -m models.Player_Stats.Usage_Opportunity --sport NFL --prepare --start "2026-10-25T17:00:00Z"
```

`--refresh` refreshes source history. These preparation commands make public data
requests, never Odds API requests. UO forecasts and evaluation records live in the
ignored `data/modeling/player_stats/usage_opportunity/` folder. These are research
defaults; use the included historical snapshot replay to evaluate accuracy and
calibration before relying on the estimates.

## Opponent-Adjusted Matchup player forecasts

NBA/NFL saved FanDuel games also offer **Opponent-Adjusted Matchup (OAM)** in
**Player Forecast Method**. OAM first neutralizes historical matchup effects, then
adjusts opportunity and efficiency components using chronological actual/expected
defense ratios, recency weighting and small-sample shrinkage. NFL uses recorded
position cohorts where sufficient data exists. The player table, Edge and Apply
Criteria follow the selected model; hover a value for the neutral mean, adjusted
mean, net multiplier and uncertainty. No new odds pull is needed.

See [`models/Player_Stats/Opponent_Adjusted_Matchup/README.md`](models/Player_Stats/Opponent_Adjusted_Matchup/README.md)
and `OAM_Implementation_Guide.pdf` for exact windows, sample requirements, prior
season carryover, components, optional pregame lineup scenarios and historical
WHP/UO/OAM comparison. The engine uses the existing NBA/nflverse box scores;
unconnected tactical, tracking, route and live personnel feeds are not inferred.
NCAAF now supports OAM and PGE as well as UO and WHP. See
[college player methods](docs/NCAAF_PLAYER_METHODS.md) for college-specific
inputs, lookbacks and coverage. Opportunity-model touchdown/order forecasts
remain unavailable without the required source inputs.

```powershell
python -m models.Player_Stats.Opponent_Adjusted_Matchup --sport NBA --prepare --start "2026-10-25T23:00:00Z"
python -m models.Player_Stats.Opponent_Adjusted_Matchup --sport NFL --prepare --start "2026-10-25T17:00:00Z"
```

Preparation saves league-wide team/player inputs across three NBA seasons or two
NFL seasons. Forecasts
and defensive-fit records are cached under the ignored
`data/modeling/player_stats/opponent_adjusted_matchup/` folder. Accuracy requires
chronological out-of-sample evaluation; implementation checks are not a claim
that matchup adjustment improves every prop market.

## NBA team logo downloader

Run `python download_nba_logos.py` to download all 30 current NBA team logos from ESPN's public team directory. It writes **500×500 transparent PNGs**, proportionally resized and centered, named for the team (for example `Golden State Warriors.png`). The default folder is **`app/images/NBA/Team Logos`**, alongside the NFL logos under `app/images/`. Restart the dashboard after adding logo files so they appear on NBA cards and matchup headers.

Install its image dependency with `python -m pip install -r requirements/requirements-logos.txt`. Existing valid files are reported as **Already saved**, with their full paths; use `--overwrite` to download them again or `--output "another folder"` to select a different destination. The final message shows the total number of valid files ready in that folder. Failed files can be retried by rerunning; incomplete downloads never replace a completed image. No API key or Odds API credits are needed.

## NCAAF top 100 team logos

Run `python app/tools/download_ncaaf_logos.py` to save **500×500 transparent PNGs** under
`app/images/NCAAF/Team Logos`, named for each school and mascot (for example
`Michigan Wolverines.png`). Install Pillow first with
`python -m pip install -r requirements/requirements-logos.txt`.

This utility uses your existing `.env` **CFBD_API_KEY** to retrieve
[SRS ratings](https://api.collegefootballdata.com/api/ratings) and the
[season's FBS team directory and logo URLs](https://api.collegefootballdata.com/api/teams).
It selects the 100 highest SRS ratings among that season's FBS teams. Ties are
ordered by school name. Same-name ratings are resolved using the FBS directory's
conference; unresolved identities stop the run. This is an SRS power ranking,
not an AP or CFP poll.
The default tries the current season, then explicitly reports a fallback to the
previous season if fewer than 100 rated FBS teams are available. `--year 2025`
selects exactly that season and disables fallback. API access depends on your
CollegeFootballData account; no Odds API requests or credits are used.

Use `--overwrite` to redownload existing valid files, `--count 25` for a smaller
selection, or `--output "another folder"` for a different destination. Each PNG
is proportionally resized, centered and validated; invalid existing files are
retried. The final summary shows the full output path and ready count.
`_download_manifest.json` records the season, ranking, SRS score, team ID,
filename and result. Failures return a nonzero exit status; rerun to retry them.
Existing files outside the selected top 100 are preserved. NCAAF upcoming-game
cards and game matchup headers use these local PNGs, matching the team display
name to the filename. Teams without a downloaded logo show their abbreviation.
Restart `python app/index.py` after adding logos so the dashboard indexes the files.

## NFL team logos

The standalone `download_nfl_logos.py` script downloads the 32 NFL team logos from ESPN's public team directory to **`app/images/NFL/Team Logos`**. Filenames use full team names, such as `Arizona Cardinals.png`. Every output is validated as a complete **500×500 PNG**. Sources with different dimensions are resized proportionally and centered on a transparent canvas.

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements/requirements-logos.txt
.\.venv\Scripts\python.exe download_nfl_logos.py
```

This utility runs independently of the dashboard and does not need an API key. Existing valid logos are skipped. Use `--overwrite` to replace them, or `--output "another folder"` to choose a different destination. A failed run exits nonzero and can be rerun to retry missing files.

## Data sources

| Sport | Source and access | Imported data |
| --- | --- | --- |
| NBA | [NBA Stats](https://www.nba.com/stats), with historical box scores from [SportsDataverse's NBA Stats archive](https://github.com/sportsdataverse/sportsdataverse-data/releases/tag/nba_stats_team_boxscores). No API key. | Team or player game logs: points, rebounds, assists, shooting, turnovers, and other box-score statistics. |
| NFL | [nflverse-data](https://github.com/nflverse/nflverse-data), using the same weekly CSV releases as [`nflreadr::load_stats`](https://github.com/nflverse/nflreadr/blob/main/R/load_stats.R). No API key. | Weekly team or player statistics: passing, rushing, receiving, defense, kicking, and available derived metrics. Uses actual team datasets rather than sums of player stats. |
| NCAAF | [CollegeFootballData](https://collegefootballdata.com), using its documented [`/games` and `/games/teams`](https://apinext.collegefootballdata.com/api/games) endpoints. API key required. | Completed FBS team game box scores, including scores and numeric team statistics. |

### College football setup

Request an API key at <https://collegefootballdata.com/key>. Add it to the ignored `.env` file:

```dotenv
CFBD_API_KEY=your-key-here
```

Alternatively set `$env:CFBD_API_KEY` in PowerShell. The server reads the key; it is not stored in the browser or cache. The college scope starts with `Michigan`; change it to another school or clear it and choose a week. These box-score endpoints require a team, week, or conference filter; the app supports team and week. A school filter returns only that school's observations. A week filter without a school returns teams across the requested FBS games. Each NCAAF import makes two requests: game metadata and team box scores. Historical availability, quotas, and endpoint access depend on the provider and your key.

After adding or changing a key, restart `python app/index.py`, select NCAAF → Historical Data,
and click **Load historical data**. The default is the prior regular season for Michigan.
Once loaded, the statistic types reflect the available box-score fields: Scoring,
Offense (yards and first/third/fourth downs), Passing, Rushing, Defense, Kicking,
Returns, Fumbles and Penalties. Source failures appear above the selectors; an empty
selector is not evidence that the school has no statistics. Successful imports are
cached locally and can be reopened without another request for 24 hours.

### Seasons and source limitations

- NBA seasons use their **starting year**: `2024` means `2024–25`. Football uses the season year even for postseason games played in the next calendar year.
- Regular season and postseason are imported separately. Current seasons can be incomplete. The default is the prior season.
- NFL weekly releases are requested for 1999 onward; some statistics have shorter coverage. Game dates come from the [nflverse schedule](https://github.com/nflverse/nfldata/blob/master/data/games.csv). If schedule metadata is unavailable, labels show season/week rather than an invented date. Historical franchises retain the provider's team abbreviations. Unassigned events without a player ID are excluded from player histories; team totals come from the separate team release.
- NCAAF imports support 2001 onward where the provider has box scores; earlier or incomplete records may be unavailable. Non-numeric fields such as possession time are omitted. Recognized compound counts such as completions/attempts and third-down conversions/attempts are split into numeric fields.
- NBA historical seasons from 1996 onward first use SportsDataverse's published NBA Stats box scores and schedules (files use the season's ending year). If the archive is unavailable, the app tries NBA Stats directly. The selected source is recorded in the cache and displayed on the page. Player DNP records are excluded from appearance histories.
- Metrics retain their source units. NBA shooting fractions, football percentages, and similarly named categories are not automatically harmonized across providers. Missing values remain missing.

## Cache and historical imports

Normalized datasets are saved atomically in **`data/cache/sports.sqlite3`**, ignored by Git. A cache entry records the query, source, UTC retrieval time, and compressed dataset. Entries are reused for 24 hours. **Refresh from source** bypasses the age check. If a download fails and an older copy exists, the dashboard explicitly reports that it is using stale data. Failed or empty downloads do not replace valid cached data. Override the location with `SPORTS_CACHE_PATH` in `.env` or the environment.

Import several seasons without opening the UI:

```powershell
.\.venv\Scripts\python.exe -m sports_analytics.ingest NBA --seasons 2022 2023 2024 --entity player
.\.venv\Scripts\python.exe -m sports_analytics.ingest NFL --seasons 2023 2024 --entity team
.\.venv\Scripts\python.exe -m sports_analytics.ingest NCAAF --seasons 2023 2024 --entity team --team Michigan
.\.venv\Scripts\python.exe -m sports_analytics.ingest NFL --seasons 2024 --entity player --season-type postseason --refresh
```

The command exits nonzero for failed imports or stale fallback data. CLI and dashboard share the cache. The dashboard explores one imported season at a time; use the data/service modules to assemble multiple seasons for model training.

Career summaries use [SportsDataverse NBA Stats season summaries](https://github.com/sportsdataverse/sportsdataverse-data/releases/tag/nba_stats_player_season_stats) from 1996 onward and nflverse player season summaries from 1999 onward. Published seasons are discovered from the providers' releases. Seasons before source coverage, unavailable metrics, and future seasons are not manufactured.

You can verify one player's career import directly:

```powershell
.\.venv\Scripts\python.exe -m sports_analytics.career NBA 201939 --name "Stephen Curry" --metric pts
```

## Forecasting foundation

The initial model forecasts the **next observed appearance** as the average of the last 3, 5, or 10 recorded appearances for one team/player and statistic. A historical backtest predicts each appearance using only earlier observations (`shift(1)` before rolling), and reports mean absolute error (MAE) on a full window. No prediction is shown before enough history exists. Missing statistics are excluded rather than filled with zero.

This is a reference baseline, not a trained opponent-aware model. It does not forecast participation, future schedules, injuries, trades, or minutes, and produces no confidence intervals. The model module is isolated so future work can add features, chronological training/validation, and stronger forecasting methods.

## Structure and verification

```text
app/
  index.py                    Dashboard launcher with automatic .venv selection
  app.py                      Dash initialization, .env loading, and server startup
  dashboard.py                App factory, shared shell, and section registration
  sections/
    historical/               Team and player history, charts, and career summaries
    markets/                  Sportsbook schedules, game details, and Quick Filtering
    exchanges/                Kalshi and Polymarket views and callbacks
    market_summary/           Combined quotes, estimates, and filters
    market_structure/         Cross-provider market structure panel
    backtesting/              Simulation results, summaries, and job monitor
    research/                 Experiment setup and model comparisons
    in_game/                  Recorded in-game analytics
    information/              News, weather, and player availability views
    odds_api/                 Account usage and credit history
    parlay/                   Parlay drawer and selection callbacks
    pnl/                      Personal profit and loss views
  components/                 Shared charts, controls, and presentation
  shell/                      Navigation and loading behavior
  assets/                     Stylesheets, browser scripts, and provider icons
  images/                     Team logos grouped by league
  docs/                       Navigation and presentation notes
  tools/                      Team logo maintenance
data/                         Input data, snapshots, and local caches
models/                       Game-outcome and player-stat forecasting packages
output/                       Generated reports and exports
sports_analytics/             Data providers, forecasting services, and persistence
requirements/                 Runtime, documentation, and logo dependency lists
scripts/check_project.py      Offline project, route, and asset verification
```

Every market prompt includes **Market Structure**, opening a shared panel for
FanDuel, Kalshi and Polymarket without leaving the current game. The same outcome
is matched using both teams, scheduled start, threshold and push treatment.
Related contracts with different refund/settlement rules are labeled separately
and retain their own rules; their activity is never pooled as an identical bet.

Kalshi's public REST API supplies trade prints, fractional contract volume,
Yes/No taker-direction turnover, open interest and order-book depth. Polymarket's
public Data API v2 and CLOB API supply BUY/SELL fills by outcome, buy and sell
turnover, current holder position costs/values, priced gross open interest and
resting liquidity. Kalshi counts each execution by taker direction: buying YES
and selling NO both create YES exposure; buying NO and selling YES both create
NO exposure. Direction-priced traded value multiplies contracts by the outcome
price (NO = $1 minus the reported YES price); it is not cash deposited or a count
of unique bets. Polymarket shows BUY counts and amounts paid; SELL fills stay separate from
BUY purchase totals. No account key or trading connection is needed. Neither
exchange's execution counts are sportsbook tickets or unique bettors. One order
can produce multiple fills, and unfilled orders are labeled separately.

The selected source occupies the main panel, with separate YES/NO flow cards,
volume and open-interest measures, best bid/ask prices and spreads, and expandable
depth tables. Two pie charts compare execution counts and dollar value by outcome,
with exact amounts in each legend. Partial samples are labeled and their pies
show the composition of the returned executions. Legacy
Kalshi snapshots recover direction counts from trade prints and NO value from
the complementary price basis, rather than displaying obsolete zero purchase
fields. Empty failed feeds show **Unavailable**; positive headline volume with
an empty trade feed is flagged as a coverage conflict. Sub-cent amounts show
**< $0.01**, and verified empty windows explicitly say no executions were returned.
The current bid/ask charts put American odds in the center and show the resting
size at each price, with bids extending left and asks extending right. The dashed
line marks the bid–ask midpoint or the best available quote in a one-sided book.
Each side shows up to 30 price levels. Kalshi asks are derived from opposite-side bids.
Polymarket depth uses the bids and asks from each token's own book.
The YES trade-price chart samples dense histories for display while flow totals
use every returned execution. The table keeps the latest 20 executions.

The order book refreshes every 30 seconds while the panel is open. Trade history
refreshes every three minutes, and **Refresh activity** requests both immediately.
Timestamped snapshots are cached locally under `data/market_structure/`. Each
feed reads up to eight 1,000-record pages per contract. Kalshi uses separate
budgets for live and archived trades when a window crosses the archive cutoff.
Duplicate Kalshi trade IDs count once. Coverage shows the earliest and latest
executions returned and flags incomplete API reads. Select **All available API
history**, **Last 7 days**, or **Last 24 hours**. Polymarket windows are filtered
locally from the condition feed.
The windows use separate caches. Capped/failed pagination is marked partial with
counts and amounts labeled as lower bounds; percentages are omitted for partial
or invalid/unclassified coverage. Exact same-line Polymarket spreads include the
provider's `Spread: Team (-7.5)` title format. Different thresholds remain separate.
The first 100 Polymarket holders per outcome are a labeled snapshot, not a full
market-wide stake split. On refresh errors, earlier available sections retain
their own timestamps. Closing the panel returns focus to its originating button.

FanDuel's connected odds feed does not supply exact ticket counts, handle or a
verified comprehensive splits feed. Its panel displays **Unavailable** and links
to FanDuel Research. VSiN (DraftKings/Circa) and Action Network are linked as
additional context, not relabeled as FanDuel data. No paid feed is subscribed to.

Run `python scripts/check_market_structure.py` for the offline activity,
pagination, matching, local-cache and dialog checks.

Run the offline checks:

```powershell
.\.venv\Scripts\python.exe scripts/check_project.py
.\.venv\Scripts\python.exe scripts/check_backtesting.py
.\.venv\Scripts\python.exe scripts/check_backtest_concurrency.py
.\.venv\Scripts\python.exe scripts/check_research.py
.\.venv\Scripts\python.exe scripts/check_market_history.py
.\.venv\Scripts\python.exe scripts/check_mispricing.py
.\.venv\Scripts\python.exe scripts/check_comparisons.py
.\.venv\Scripts\python.exe scripts/check_performance.py
```

The **Strategy & Research** tab has separate **Game Outcome** and **Player Stats**
strategy menus. Choose a method and sport to read its implemented methodology,
data requirements and configuration fields. All dataclass configuration fields,
including nested UO baseline settings for OAM/PGE, have typed controls and help
text. Model sport follows the sport selector; **Reset sport defaults** restores
that sport's settings. Changing the evaluation team preserves edited parameters.

Game Outcome experiments evaluate all eligible games or one team's games. Player
Stats can evaluate all players, a specific team's players, or one player for a
chosen statistic. All-player/team sample limits count distinct games; metrics
count individual player appearances. Player histories stay separate, and UO/OAM/
PGE simulate all selected subjects in each matchup together with finite team pools.
Evaluation scope does not remove eligible league/opponent history from training.

Research settings are validated before launch and passed directly to the actual
forecast engines. They participate in report/cache identity and are recorded in
JSON reports and the **Parameters used for this simulation** section. Research
and sport-page jobs retain separate page selections while sharing the progress
monitor, saved-report history, results charts and CSV exports. Experiments use
saved local inputs; load/prepare histories through the sport pages before testing.

Both research menus also contain **Methodology Comparison**. Select a sport and
all or any subset of the group's methods, then run with shared team/player,
statistic, date, game-count, postseason, lookback and reference-line settings.
Each method runs independently with its sport-specific defaults and appears in
the global progress monitor. By default the summary recalculates metrics on
identical games/player appearances successfully evaluated by every completed
method. An alternative shows each method's full evaluated sample; sample counts,
skips, interval levels and conflicting recorded outcomes remain explicit.
Compare MAE/RMSE, bias, coverage, event scores and rolling errors, export a summary
CSV, and inspect any method's original full report. **Previous simulations and
comparisons** can reopen a saved comparison or compare one saved simulation per
selected method, including experiments with customized parameters. Player runs
must use the same statistic and reference line. Small comparison manifests under
`data/backtesting/comparisons/<sport>/<group>/` reference the existing JSON/CSV
reports; results survive page navigation and application restarts. Failed methods
retain their reasons while successful method reports remain available.

Backtesting reuses identical calibration folds, ratings and seasonal source reads
within each run. Caches are bounded and isolated between jobs; training contents,
cutoffs and model settings identify each fit. Lookback windows, availability
rules, Monte Carlo counts and random seeds retain their original behavior.
Backtests run concurrently: change the controls and use **Run another backtest**
to submit another run. Dashboard backtests use separate processes (two to four
worker slots, based on CPU count), allowing player-stat runs and live-market
Quick Filtering to progress together. Additional runs show a waiting status.
Each worker uses one numerical-library thread; model parameters and simulation
counts stay unchanged. The progress monitor at the far-left edge shows
all active runs; each backtesting page remembers its latest run and successful
results. Returning to a page resumes its progress or displays its completed
report, including runs that finished while you were elsewhere. Previous results
remain visible during a rerun and if that rerun fails. Page references persist
for the browser tab's session; completed reports are restored from local disk.
Identical active requests reuse the existing job. Each completed run saves its
own report and CSV exports.
Each sport has **Backtesting → Backtest Summary**
(`#backtesting-summary`), combining all saved Game Outcome and Player Stats methods for that sport,
including Research simulations. The newest-first table supports column filters and sorting;
click **Open results** to load that run's full charts, metrics, original parameters and CSV export.
Game results can switch between margin and total. Reports are read directly from their saved JSON,
without fitting models, preparing historical inputs or calling APIs. Links include the sport and run ID
so a particular report can be reopened after an app restart. **Refresh saved simulations** picks up
newly completed background runs. Existing per-method **Previous simulations** selectors remain available.

Within an individual method page, choose a saved run and
click **Open simulation** to restore its results. The list is specific to that
sport and strategy and includes older runs saved before CSV exports were added.
Opening a historical run leaves any active jobs running in the background.

Files are stored under `data/backtesting/<sport>/<group>/<method>/runs/<scope>_<run-id>/`.
Each run contains `report.json` and CSV exports (separate margin and total files
for game models; one statistic file for player models). CSVs open in Excel.
The app loads JSON to retain the original configuration, predictions, intervals,
and skipped-game reasons together. Opening an older JSON-only run generates its
missing CSV exports. The hash-named JSON files one directory above are reusable
cached reports; either a cache report or its independent `report.json` archive
can restore a simulation. These local data files are ignored by Git.
PPP/EPA calibration computes only the folds needed to recover the exact latest
validation residuals, including postponed games and unavailable forecasts.

To measure reuse on your saved game data without downloading inputs or writing
reports, run `python scripts/benchmark_backtesting.py --sport NFL --model ppp --games 20`.
The benchmark compares cold calculations with run-local reuse and checks exact
equality of evaluated records and skipped-game reasons. Timings exclude input
loading and rendering and depend on your saved history and selected model.

To time a complete local calculation, including input loading and report
exports, use `python scripts/benchmark_backtesting.py --sport NBA --model ppp --games 25 --full-run --repeat 3`.
For player stats, use `--model whp --market player_points` with the same NBA options.
Each trial writes to its own temporary directory. Repetitions share one cutoff,
check the output digest and report the median time. The benchmark leaves saved
runs alone and excludes worker startup, downloads and dashboard rendering.

To measure **Rerun simulations** across all six NBA game methods, run
`python scripts/benchmark_backtesting.py --sport NBA --performance-summary --games 500 --repeat 3`.
This mode includes the Performance Summary controller, isolated worker startup,
per-game checkpoints and report exports. It times chart construction separately.
Add `--as-of 2026-12-23T01:56:00Z` to pin the evaluation cutoff. The benchmark
uses local history and temporary reports. Live source refreshes, browser transfer
and painting are outside the measurement. See the
[backtest performance checks](docs/BACKTEST_PERFORMANCE.md) for the comparison.

Saved-season decoding reuses at most four payloads, keyed by their exact contents.
Each cache lookup returns an independent frame; expiry checks, manual refreshes
and stale-data notices still apply. Statistic filtering operates across numeric
columns together, and WHP quote audits index opposing selections once while
preserving the rule that duplicate opposing quotes are ambiguous.
`scripts/check_performance.py` checks these behaviors without source downloads.

Market pages reuse unchanged saved snapshots across callbacks. New live pulls,
CSV/database edits, account changes and credit-log changes invalidate those reads.
Exchange quote completion polls finish the current refresh instead of starting a
new one after the two-second quote TTL. A selected game's Market Summary keeps
completed sources while slower sources finish, allowing probabilities to settle
against one complete snapshot. Saved quotes stay visible during that refresh.
Initial Summary source reads, including local files and SQLite, run independently
outside the web callback. Sources that exceed 20 seconds show an explicit retry
message while the other sources remain usable. Full contract records stay in a
bounded server cache; the browser carries only scoped references, counts and status.
Page navigation only updates the sport/workspace when they actually change, avoiding
unrelated page callbacks. Hidden historical selectors and career charts skip loading.
Reopening unchanged historical data preserves its selectors/charts while still checking
source freshness. Derived historical statistics, parsed backtesting CSVs and season-phase
lookups are reused in bounded memory caches. Changed CSVs, added/removed files and SQLite
database/WAL updates invalidate the relevant cached reads; refresh controls remain active.
WHP also reuses recent forecasts after checking the actual historical inputs,
model code and saved quotes; changing filtering thresholds does not require a refit.
Player identity resolution runs once per player, and UO/OAM/PGE audits index
opposing quotes once. Quick Filtering computes NBA/NFL game and player forecasts
concurrently; NCAAF source preparation remains sequential because it shares files.

GitHub Actions installs the project, checks dependencies, compiles source and runs this offline check on Python 3.11 and 3.13. It does not require local source caches, credentials, or test folders, and makes no external data/odds requests. Local `test/` and `tests/` folders are ignored by Git. If you maintain local tests, run them separately with `python -m unittest discover -s tests -v`.

Generated `output/` copies, caches, forecasts, account usage logs, local environment files, editor settings and scratch files are also ignored. The source code, dependency lists, team logos under `app/images/`, and canonical model manuals under `models/` remain versioned. Ignore rules do not remove files from your computer or erase earlier Git history. Live data access is a separate check.

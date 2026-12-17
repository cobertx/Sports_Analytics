# Local dashboard performance

The application keeps its existing Dash router, forecast models, statistical definitions,
saved simulation formats, and data freshness policies. No new dependencies or services
are required.

## What changed

- Market ladders initially build six selections for each of the first two sections.
  Other headers and their historical-data links appear immediately; opening a section
  loads its rows and distribution locally. **Show more** loads batches of 50, preserving
  every selection, its ordering and probability. The shared exchange formatter retains
  live price patches and updates the server-side source for unopened rows.
- A bounded server registry holds row renderers for 32 views. Scoped view IDs prevent a
  response for an old game/snapshot/method from replacing a new view. Old inactive views
  can expire; reopening the category or rerunning Quick Filtering restores them.
- The shared decoded-dataset cache holds at most 16 frames and 128 MiB of estimated
  retained DataFrame/payload memory per process. Large frames still load but are not
  retained. Identical simultaneous reads share a decode; unrelated reads can overlap.
  Returned datasets are independent copies. SQLite/WAL revisions, exact payload bytes,
  existing TTLs, corruption handling and stale-source fallbacks remain effective.
- WHP/UO/OAM/PGE forecast input identities use the existing content-fingerprint logic
  instead of serializing entire tables as JSON. Keys retain schema, row/index order,
  timestamp precision and parameters, with a JSON fallback for unhashable objects.
  The identity format is versioned; old derived forecasts may need one rebuild.
  Archived simulation reports remain accessible.
- FanDuel and Kalshi Quick Filtering submit to the existing bounded background queue.
  Two filter jobs can advance concurrently; their method computations share two worker
  threads. Existing backtest process limits and single-threaded child BLAS settings
  remain in place. NCAAF preparation keeps its serial scan path.
- Browser scan state contains request/result references, not snapshots or fitted models.
  Each job retains its snapshot, methods, criteria and prompt overrides on the server.
  A bounded, per-key single-flight forecast cache reuses fits across threshold changes.
  Keys include inputs, implementation revisions, model parameters, source revisions,
  season weighting and availability freshness. Explicit rescans can retry failed jobs.
- The top three qualifying results remain visible; remaining results load in batches of
  50. Full rankings and saved Filtered Results still include every qualifying selection.

## Quick Filtering measurements and accuracy checks

Quick Filtering now reuses the JSON labels for repeated prompts and market types.
Two process-local caches retain up to 4,096 labels each. They contain no quotes,
probabilities or user settings. Consensus still requires estimates from every assigned
method and checks both strict thresholds. It builds the per-method display records
only for qualifying selections and orders the results by edge, probability and identity.

NBA and NFL availability preparation aligns opponent scores by game and team in
one pass. Concurrent forecasts can share a preparation when the sport, matchup,
scheduled start, cutoff and input revisions agree. The existing four-entry limit
remains. A failed preparation releases waiting callers and can be retried. Player
adjustments resolve each requested name once per method across all eligible clubs
before selecting the current team. The models, simulation counts, as-of rules
and forecast distributions are unchanged.

An offline comparison used the December 3, 2026 Chicago–Cleveland FanDuel snapshot,
2,011 quotes and all 12 NBA methods. With the same method rankings supplied to
both versions, the median time to plan prompts and rank selections fell from
437 ms to 177 ms over 21 paired runs while other benchmarks were running.
Repeating the 21 pairs after the forecast benchmarks finished gave 134 ms
versus 39 ms. Execution order alternated, with probability
thresholds of 80%, 75%, 70% and 0% cycled at a 5 percentage point edge. All
results matched exactly, including 1,495 evaluated and 516 unavailable quotes.
A separate permissive run at 0% probability and -100 percentage points of edge
also returned all 1,495 qualifying selections in identical order.
The measurement covers ranking after forecasts are available. Model fitting,
browser rendering and saving reports are outside it. Full scans with forecast
archive reads and writes disabled also produced byte-identical serialized quote
rankings for each of the 12 methods. Their elapsed times were 617 and 421 seconds
respectively, one sample apiece under varying load. Those times do not establish
a reliable end-to-end speedup.

On the same saved history the original and batched availability preparations
produced identical DataFrames, including row order, types and values for 61,804
player records, 5,716 team records and 61,662 participation records. With
the raw frames already loaded, the updated, original and updated preparations
took 1.05, 17.92 and 1.58 seconds in that order after the full scans finished.
This small comparison covers input preparation only. The test fixtures
below exercise the lookup, concurrent requests, failure recovery,
thresholds, duplicate selections, and the offline accuracy audit.

```powershell
.\.venv\Scripts\python.exe scripts/check_availability.py
.\.venv\Scripts\python.exe scripts/check_mispricing.py
.\.venv\Scripts\python.exe scripts/check_quick_methods.py
.\.venv\Scripts\python.exe scripts/check_quick_filter_audit.py
.\.venv\Scripts\python.exe scripts/audit_quick_filter.py --season 2026
```

The audit reads the saved NBA FanDuel reports and regular-season boxes in
`data/cache` using read-only SQLite connections. It uses the first qualifying
pregame occurrence for each game, market and selection under the current season
weighting policy. It scores half-point spreads and totals and displayed player
milestones with a unique, participating player. Missing results, ambiguous players
and unsupported outcomes are skipped. The Brier score is the mean squared error
of the displayed lowest probability against the binary outcome. Lower is better.

The December 16 review found 678 settled selections in 69 games. Game lines hit
86.1% against an average lowest estimate of 86.8%. Player props hit 74.0% against
84.5%. With each game weighted equally within the player category, the hit
rate was 78.0% against 83.2%. The points plus rebounds market warrants closer
review, with 54 hits in 84 selections across 25 games against an average
estimate of 85.2%. The relationship between
method disagreement and hit rate reversed between November and December.
These selected lines share games and players, and historical runs may use different
method sets or software versions. Test calibration on later games with each matchup
kept together before adopting a new rule. No threshold was changed from this audit.

An exploratory check subtracted the October and November player-prop mean
overestimate of 6.62 percentage points (94 selections, 19 games) from the
December estimates (217 selections, 27 other games), clipping to [0, 1].
On the same December selections the Brier score fell from 0.2094 to 0.1976.
Giving each game equal weight reduced the change to 0.1618 versus 0.1617.
The 95% percentile interval for the reduction in selection-weighted Brier score
was -0.0060 to +0.0289 when resampling whole December games 10,000 times with
NumPy's default generator and seed 20261216. This comparison used archived
qualifiers only and did not rerun selection. The correction remains unproven.

## Repeatable offline benchmark

From the repository root, using the existing environment:

```powershell
$env:OPENBLAS_NUM_THREADS = '1'
$env:OMP_NUM_THREADS = '1'
.\.venv\Scripts\python.exe scripts/benchmark_dashboard.py --repeats 5 --concurrency
```

This reads existing NBA market CSVs and saved historical inputs. It blocks remote HTTP,
uses temporary folders for fixtures, checks history equivalence and the 75% payload
reduction target, and prints raw timings as JSON. The optional concurrency checks use
actual isolated backtest workers and verify their results against sequential runs.
They do not start simulations against the user's saved reports.

Observed on this Windows workspace, five samples per timed operation:

| Operation | Reference | Updated |
| --- | ---: | ---: |
| Initial NBA Combos payload, 1,589 selections | 4,663,296 bytes | 146,707 bytes |
| Build + serialize that loading-state view, median | 402.9 ms | 14.5 ms |
| Peak Python allocations during one rendering | 26.5 MB | 1.8 MB |
| Repeated saved player/team history loading, median | 1,082.2 ms | 121.3 ms |
| Forecast input identification, median | 459.9 ms | 87.6 ms |

The payload reduction was **96.9%**. The updated history cache retained nine datasets,
about 48 MB including payloads, and reused all 45 decodes across five warm repetitions.
The reference four-entry cache had no hits on that working set.

In a controlled offline HTTP fixture, Quick Filtering returned a 375-byte request state
in 28 ms while its forecast was blocked. Two threshold selections reused one game fit.
Five concurrency/numerical-equivalence regression fixtures passed.

These are server-side samples, not overall application speed guarantees. The reference
market renderer builds all rows; the history reference uses the former four-entry
policy. Cache-cold timings are not OS-file-cache-cold timings. The single cold history
sample was 900 ms for the reference and 1,077 ms with memory accounting; warm reuse is
the intended improvement. Python allocation measurements exclude native/browser memory
and are collected separately from elapsed timings. Five samples do not support a stable
p95 estimate. No real-browser latency or visual smoothness improvement is claimed.

## Regression checks

### Independent section loading (November 2026)

Shell visibility now depends only on route, sport and workspace. Per-page header,
quote, model, primary-history and career guards have separate owners. Primary history
does not subscribe to career completion, and quotes do not subscribe to model completion.
The existing hash router, model services, numerical definitions and saved reports remain.

Kalshi and Market Summary forecasts share the existing two-worker page-task queue
(16 retained results); career history has a separate two-worker queue (8 retained results).
Pending browser values contain scoped job references. Polling pauses on inactive pages;
work continues and is recovered on return. Explicit retries get a new identity. Initial
poll counters are explicitly zero so the first browser request also queues its work.

```powershell
.\.venv\Scripts\python.exe scripts/check_progressive_loading.py
.\.venv\Scripts\python.exe scripts/benchmark_progressive_loading.py --repeats 5
node scripts/check_progressive_loading.js
```

Five samples on this Windows workspace, with other regression checks running:

| Blocked-work HTTP submission | Samples (ms) | Median (ms) |
| --- | --- | ---: |
| Career | 85.5, 43.6, 58.9, 52.5, 52.7 | 52.7 |
| Kalshi | 16.6, 16.1, 14.8, 14.8, 12.3 | 14.8 |
| Market Summary | 17.6, 18.2, 12.7, 14.1, 176.6 | 17.6 |

The fixture holds source/model completion with an Event, then checks identical
completed observations/probabilities, duplicate-work suppression and independent quote
or chart availability. These figures measure the initial pending response, not total
model execution or browser painting. There is no comparable before/after browser timing
or stable p95 estimate. The existing 11-event dispatch fixture remains at 119 server
callbacks, preserving its budget; it also excludes real calculations and browser work.

The offline browser fixture can be run with
`python scripts/preview_progressive_loading.py`, then opened at
`http://127.0.0.1:8052/#historical-player`. Native Edge inspection confirmed the primary
chart, eight game-log observations and summary values while career work was held, and
navigation to Backtesting while that work continued. Browser control subsequently
stopped because the current URL could not be identified confidently. The final complete
browser scenario sweep and the 100 ms interaction target remain unmeasured; automated
checks cover retained-result return, scope changes, failed jobs and explicit retries.

```powershell
.\.venv\Scripts\python.exe scripts/check_dashboard_efficiency.py
```

The focused checks cover cache limits, single-flight reads, failure recovery, copy safety,
content identities, lazy pagination, expired scopes, actual HTTP job submission, stale
game suppression, threshold reuse, concurrent jobs, and the shared method-worker limit.
Existing market, forecast, availability, season-weighting, backtesting, saved-result,
concurrency, and navigation suites remain the authority for their established behavior.
The complete Python workflow passed 38 suites (460 unit tests), alongside 254 JavaScript
checks and dependency validation. Actual browser automation was unavailable in this session.
The local measurement and validation records are in `data/benchmarks/` (ignored by Git).

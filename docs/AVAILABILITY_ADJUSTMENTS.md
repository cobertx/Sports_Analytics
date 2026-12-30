# Historical availability adjustments

NBA/NFL dashboard game forecasts (PPP, EPA, ELO) and player forecasts (WHP,
UO, OAM, PGE) now apply a common historical availability overlay when supported.
FanDuel, Kalshi, Polymarket, Market Summary, Quick Filtering and new bet-slip
estimates use the same forecast helpers. Existing bet-slip legs and previously
saved filtered results retain the estimates recorded when created.

## Current availability and time cutoffs

Structured public ESPN NBA/NFL `/injuries` responses supply player, club, status,
report timestamp and any expected return date. No API key is required. This is
an unofficial public endpoint, with no guaranteed schema or availability; it is
not a complete roster/transaction service. Headlines are never interpreted as
participation probabilities. Only reported Out/IR/PUP/suspended statuses enter
the adjustment. Questionable and doubtful statuses remain uncertain for teammate effects.
The live NBA player check below also screens individual props. A report's absence is not evidence that a player is healthy.
An Out report with an expected return on/before a later game is not carried into
that game. The window is 48 hours for NBA and seven days for NFL.

The source is fetched in calculation workers, with a 3-second connection and
6-second read timeout, shared by concurrent methods, and cached for five minutes.
Failures retain the baseline and are retried after a cooldown. Navigation does
not fetch injury data. Live forecasts use the current report with the original
saved snapshot's historical-statistics cutoff: availability can be newer than
the displayed odds. The UI shows the retrieval timestamp.

Source packets are saved to `data/information_variable/availability/<sport>.json`
and immutable `archive/<sport>/<UTC date>/` snapshots. For past games, only an
archive retrieved before the earlier of quote capture and kickoff, and no more
than 30 minutes old at that cutoff, is eligible. Today's status is never replayed
into old games. No archive means the original historical forecast.

## Kalshi Quick Filtering

For upcoming NBA and NFL player scans inside the report window, the worker
checks the injury feed before setting the analysis cutoff. Each selected method
uses the same report. The original quote timestamp stays visible. If the report
cannot be verified, the scan withholds player picks and explains why. Game
lines remain eligible. Rerun Quick Filtering to update a saved scan.

The workload check applies to both sides after the probability and edge tests.
It uses current-season appearances for the player's current club. When a
confirmed absence affects a higher-workload teammate at the same recorded
position, require at least three verified games in the changed role. Compare
per-appearance averages for teammates with at least three appearances.

- For NBA, use minutes. Count games without all confirmed absentees averaging
  at least 12 minutes together. The comparison uses complete team boxes.
  When selected, PTR and ILA must confirm the same rotation exclusions.
- For NFL, compare carries for running backs, pass attempts for quarterbacks
  and targets for wide receivers and tight ends. Count games without the
  higher-workload players at the same position using complete snap ledgers.

The check leaves the model distributions unchanged. The displayed sample
count describes participation, regardless of the reason for a missed game.
Recent workload averages cover up to five appearances. Projected minutes
condition on playing. Several lines for the same player can share one workload
assumption and can miss together.

## NBA pregame roster check

Within 48 hours of tipoff, the dashboard checks player props from WHP, UO,
OAM, PGE, PTR and ILA before ranking or pricing either side. This check runs
on a copy after any teammate adjustment. PTR and ILA keep their own rotation
calculations. A withheld prop has no price. A missed game can void either side.

Calculation workers share ESPN team rosters, depth charts and the previous
starting five in each five-minute interval. The roster and depth chart must
match the club and carry a timestamp within the past hour. A roster needs at
least 12 distinct players. The last lineup requires five verified starters
from the final summary for the latest eligible complete ESPN game. The team
and player histories are limited to the stats cutoff. The dashboard checks
current news even when the displayed odds are older. Quick Filtering for
upcoming games can use newly available history as of the scan.

The dashboard withholds a player's props under any of these conditions.

- A current unavailable or doubtful status, an inactive roster entry, or a
  player missing from a verified current roster conflicts with the forecast.
- The player missed the last two complete team games, missed the latest and at
  least three of five, or logged under 10 minutes in each of the last two.
  Only complete games during the current season and club stint count.
- The depth chart shows a reserve at every listed position and the latest
  minutes fell by at least eight and at least one third relative to the median
  of the preceding four complete team games.
- A previous starter now ranks as a reserve behind an active first choice
  who did not start the last game and has no unresolved status.
- For PTR or ILA, fewer than half of that method's simulated rotations
  include the player.

A reserve listing alone leaves a steady role eligible. These thresholds are
screening rules, without a calibrated probability of missing the game. A depth
chart can lag a coaching decision. The roster panel lists withheld players,
methods, reasons and missing inputs. Missing feeds leave the other checks
in effect. The dashboard does not infer a coach's decision from headlines.
Run a new scan after lineup changes. Historical replays and previous saved
scans retain their original information. Live roster checks do not change
backtest metrics or redistribute a withheld player's minutes to teammates.

## Historical participation

The overlay reads existing saved histories, without downloading player history
on navigation. Use Prepare player history to populate saved players and the
existing UO preparation workflow for team boxes. NFL also requires the saved
all-position `data/modeling/nfl/raw/snap_counts_<season>.csv` generated by NFL
game-model preparation. A missing participation ledger leaves the baseline
unchanged and explains which preparation is needed.

NBA team-game boxes must reconcile total player minutes with regulation/overtime
and total player points with team points, with at least seven participants.
Rounded minutes allow a 2.5-minute tolerance; this is a box completeness check,
not an official inactive roster. NFL uses the all-position snap ledger with
coverage checks; a player missing from an offensive production table is never
assumed absent. Exact normalized name and club, a unique local ID, observed
club tenure and at least a meaningful historical role (12 NBA minutes or 10 NFL
offensive/defensive snaps on average) are required. Ambiguous identities and
stale-club matches are skipped. Earlier unknown tenure is excluded rather than
zero-filled. Trading away and back ends the earlier stint.

“Not playing” means no observed participation in an otherwise complete game
during inferred club tenure. It does not establish whether the reason was an
injury, rest, suspension or a coaching decision. Missing/incomplete records are
unknown. This distinction is retained in the evidence table.

## Team outcomes

For each reported absent player, compare team points scored and allowed in
playing/nonplaying games. Descriptive win rates, averages and game counts are
shown. The numerical adjustment uses a joint ridge regression of scoring on
absence indicators, with opponent, home venue, season and calendar-trend
controls. Recency and the existing 0.2 prior-season weight apply. The injury
coefficient penalty is 10 and nuisance-control penalty 20, expressed relative
to effective sample weights; these are research defaults, not tuned claims.

At least twelve complete observations, three games in each participation state
with effective N at least two, and three observations of the proposed joint
absence pattern are required. Multiple players are estimated together; an
unseen joint absence is not assembled by summing independent penalties.

The change is relative to recent observed availability (last five NBA or three
NFL eligible games), rather than assuming the original forecast describes a
fully healthy team. If that recent window already contains the absence
throughout, no further deduction is applied. This is an approximation to the
different baseline models' weighting, not an exact decomposition of each fit.
The scoring adjustments update both score means; parameter-estimation
uncertainty is added to margin and total variances, including the covariance
between scoring and points allowed. Market probabilities are recomputed from
the adjusted distribution.

NBA market forecasts first fit all eligible absences together. If that fit
lacks support, retry once without players absent in all five recent verified
games. Their change from recent availability is zero. Retain all remaining
eligible players together and require the same sample sizes and effective
counts. The comparison now covers games with the changed absences regardless
of the other players' status. If support still falls short, keep that team's
baseline and flag the limitation. Evaluate these associations on future games.

Linked regular-season NBA team histories compare results against the chosen
line with a player participating or missing. Positive minutes establish play.
Only complete team boxes within the current club stint establish nonparticipation.
A missed game can have many causes. The separate listed-out label requires
a saved pregame report within 24 hours. These season splits describe raw
outcomes and do not measure an individual player's causal effect.

## Player statistics

For Player B, estimate minutes (NBA) or passing attempts, rushing carries or
receiving targets (NFL) in games with and without Player A. Use only B's
current-club appearances and the same joint comparison/support rules. If a
teammate missed every observed appearance by B, that absence is already part
of B's baseline. Omit only that constant indicator. Keep all other support
checks, including the minimum number of joint absences. Convert
the estimated workload change into a production change using B's original
forecast mean divided by recent observed workload. This assumes production per
opportunity remains at the baseline rate; it does not estimate every possible
efficiency, opponent or defensive-personnel interaction.

The production change and its estimation uncertainty are convolved with the
original predictive distribution on integer outcomes. Fractional shifts split
mass between neighboring integers. Integrating this split over the normal
uncertainty distribution preserves the expected shift before censoring.
Push mass and Over/Under
settlement remain complementary. Empirical mass is retained exactly; analytic
tails are retained in boundary bins at least ten standard deviations out.
Nonnegative statistics are censored at zero; signed NFL yardage remains signed.
Combo props receive the common player workload change on their original joint
statistic distribution. Reported unavailable players are excluded, not assigned
an automatic Under win: nonparticipation and void settlement are separate.

These are marginal adjustments. They do not rebuild the joint UO/OAM/PGE team
allocation, promise conserved adjusted team minutes/targets, or introduce
validated cross-player parlay correlations.

## Evidence and validation

The game/player market page includes an **Injury & roster adjustment** section
with original-to-adjusted forecasts, playing/nonplaying averages, counts, win
rates where relevant, and recent absence share. Skipped/uncertain inputs remain
visible. Quick Filtering and the provider and summary pages share the **Injury impact**
cards. Box scores are restricted to regular-season appearances for the listed club
before the stats cutoff. Each share is the player's sum divided by the team's sum
over the same appearances. Missing denominators and ambiguous player identities
stay unavailable. NFL production rows do not establish games played without a
recorded appearance. The displayed sample can differ from an official games-played count.

The score comparison adds the recorded own and opponent adjustments from both
teams once per method. It shows the home margin and total. A selection reports
the margin for its named team, including on a No contract. Teammate changes
come from each adjusted distribution's original and final means. Multiple absences
can contribute to one change. The full shift cannot be assigned to each player.
Rotation and lineup methods may account for absences without recording a
before/after shift. Such methods have no numeric change shown here.

The injury-only view keeps the completed scan's order and restricts the list to
a named player's own prop or a recorded change from a selected method. A status
and a projection shift can appear on the same line. Counts can therefore overlap.
Historical production is descriptive and supplies no extra adjustment. Saved
results preserve the line context when the scan ran. Earlier reports without
that information stay blank. The [offline method audit](MARKET_FORECAST_AUDIT.md)
includes a separate comparison of PTR and ILA where archived reports exist.
Cache identities include the original forecast, input revisions, source packet
and implementation version; original model objects and saved quotes are not
mutated.

The mathematical baseline engines, research experiments and existing backtest
metrics remain unchanged. Their accuracy must not be presented as validation
of this overlay. Prospective evaluation needs archived pregame availability
and matched original/adjusted forecasts on the same games. Opponent/trend
controls and shrinkage reduce confounding but do not prove a causal injury
effect. Weather, uncertain participation mixtures, minutes restrictions,
transaction-specific workload redistribution and replacement-specific efficiency remain
future work.

Offline checks: `python scripts/check_availability.py` covers both sports,
all seven methods, source/cache concurrency, historical cutoffs, incomplete
participation, established absences, joint-support requirements, forecast
isolation and integer probability conservation.

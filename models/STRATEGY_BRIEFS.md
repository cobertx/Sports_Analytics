# Sports Analytics strategy briefs

Each supported method and sport has a strategy brief and a sport-specific implementation overview. The PDF build adds the detailed implementation notes from the method and sport documentation.

## WHP NBA

A prop can miss when minutes, opportunities or conversion fall short. Compare the raw estimate with the calibrated filter probability when shown. FanDuel and Kalshi Quick Filtering can reduce confidence only after testing the same method set on earlier games.

Check how much of the weighted minutes history came from the current rotation. A teammate absent throughout that history already contributes to the baseline.

Use Weighted Historical Performance as a transparent benchmark for NBA player props. It estimates the player's recent level with recency and season weights, shrinks sparse estimates toward prior history, and turns forecast uncertainty into probabilities at a saved line. Assess calibration across markets and sample sizes on held-forward appearances, especially after a sustained role change.

A high hit rate in prior appearances can outlast a starting role. Check the NBA roster panel before using a conditional estimate.

### Implementation

Prepare NBA player-game box scores, supplement the bulk archive with reconciled recent ESPN finals, and resolve player and team identity before applying the saved quote cutoff. The shared WHP engine fits weighted production or workload estimates and uses earlier forecast errors for uncertainty. The prediction service records probabilities, fair odds, edge, inputs, and the saved snapshot identity. In backtests, each walk-forward estimate selects prior values and minutes by game time and result availability. Older appearances remain separate from the recent window. Saved NBA boards group the individual player fits into one file and keep a separate quote audit.

The live NBA dashboard screens player eligibility before comparing prices. It preserves the distribution for eligible props and records the reason for withholding both sides of a line. See the shared roster rules below.

## WHP NFL

Check the player's usage with other backs or receivers unavailable. An absence shared by every appearance already contributes to the baseline.

Use Weighted Historical Performance as a baseline for football volume, yardage, receptions and other supported player markets. Recent comparable workloads are particularly important in an NFL sample with few games and frequent role shifts. Evaluate results by position and market using chronological replay and include eligible games in which the target statistic was zero.

### Implementation

The NFL history adapter supplies saved player boxes and workload fields after validating the game dates against the nflverse schedule. WHP uses expected workload where the market supports it and a weighted direct estimate where applicable. The pricing layer uses observed forecast errors and separates pushes from wins and losses at an integer line. Verify source availability and sample eligibility before interpreting a missing estimate. Replay aligns statistics with their historical workloads before estimating each held-out appearance. It excludes results that arrived after the forecast cutoff.

## WHP NCAAF

Use Weighted Historical Performance to benchmark player props for the selected college teams. Inspect school and player coverage at the quote date and pay particular attention to transfers and new-season roles. Evaluate position-appropriate workloads, eligible zero-stat appearances, and sample size by market.

### Implementation

Prepare saved college boxes and relevant transfer data. The college adapter supplies scoped player history to WHP and uses point-in-time eligibility. Completed ESPN player boxes and observed athlete IDs can fill missing school-season files or append missing current-season games. The saved-game prediction service prices supported props after the same college coverage checks. At each replay cutoff, the estimator uses the same eligible appearances for target values, season discounts and recorded workload, including gaps from late results.

## UO NBA

A prop can miss when minutes, opportunities or conversion fall short. Compare the raw estimate with the calibrated filter probability when shown. FanDuel and Kalshi Quick Filtering can reduce confidence only after testing the same method set on earlier games.

Check recent minutes and the number of games played without the absent rotation group. A teammate who missed every appearance cannot explain a further increase.

Usage & Opportunity separates team volume, player minutes and allocation, and conversion from opportunities to box-score production. Use it to diagnose whether a prop estimate changes because the expected role or conversion changes. Assess probability calibration and player workload accuracy across chronological NBA replays. Use the latest complete team totals when estimating opportunity shares. Check the last matched team game if the player has recently changed roles.

A temporary increase in minutes can inflate projected shares after a starter returns. Check the NBA roster panel for withheld props.

### Implementation

Build the NBA opportunity and efficiency inputs from saved team and player boxes. The model jointly samples team pools and player shares, allocates integer opportunities, and draws conversion and other rate uncertainty before settling simulated totals at the saved line. Shared scenarios preserve dependence across a player's component statistics. A replay prepares the season history once and checks availability and lookback at each tipoff. All scored players in a matchup share one joint simulation. A scan can reuse the unadjusted PGE baseline when the ordered inputs, seed and simulation settings match. Match current-season minutes to the same player and team appearances before sampling a role.

The live NBA dashboard screens player eligibility before comparing prices. It preserves the distribution for eligible props and records the reason for withholding both sides of a line. See the shared roster rules below.

## UO NFL

Compare opportunities in verified games with and without the absent teammate. A long-standing absence already shapes the opportunity baseline.

Usage & Opportunity models the path from team plays to pass or rush volume, player opportunities, and conversion or yards. Use the resulting distribution to compare players with different workload and efficiency profiles, especially where a high conversion rate rests on a small share of a team's offense. Check chronological calibration by position and market.

### Implementation

The NFL adapter prepares ordered team and player history. Team play and play-type scenarios feed position-appropriate carries, attempts, targets and receiving opportunities, then apply sampled efficiency and yardage. The per-event fit skips lateral yardage with zero credited receptions or carries. The saved-market service derives prop probabilities and fair odds from the simulated distribution at the recorded line. Backtests index the saved season history once and apply the publication cutoff and individual lookback at each kickoff.

## UO NCAAF

Use college Usage & Opportunity to separate team workload, a player's opportunity share, and conversion. The model is suitable for testing workload assumptions in selected-school samples. Review depth chart changes and coverage for transfers before comparing the output with WHP.

### Implementation

The college adapter bootstraps saved team workloads and player role shares with recency weights, then simulates conversion and yardage. Shared bootstrap quantiles couple the two teams' volume scenarios. Completed ESPN boxes can backfill missing player rows and observed team workloads. The method still requires sufficient workload and role history. Replay keeps the prepared inputs specific to the selected schools and seasons, then applies the kickoff cutoff to each player and team.

## OAM NBA

A prop can miss when minutes, opportunities or conversion fall short. Compare the raw estimate with the calibrated filter probability when shown. FanDuel and Kalshi Quick Filtering can reduce confidence only after testing the same method set on earlier games.

Check the absent rotation group separately from the defensive matchup. An unchanged absence must leave the other supported minute comparisons available.

Opponent-Adjusted Matchup estimates changes in opportunities and efficiency after accounting for the defenses a team has previously faced. Use it to test whether an upcoming opponent moves the estimate away from a context-neutral baseline. Monitor the strength of the fitted matchup evidence and compare against WHP and UO in chronological replays. Check that recent player minutes and the opposing team’s eligible boxes cover the same part of the season.

A favorable matchup does not establish playing time. Review the NBA roster check before interpreting adjusted opportunities.

### Implementation

The NBA adapter supplies earlier team and player boxes to the schedule-adjusted defense and opportunity models. Actual-versus-expected component histories are constructed chronologically. Shrunk defensive effects adjust neutralized opportunities and conversion when generating simulated outcomes. The saved prediction service records the applied matchup information and final probabilities. Replays preserve the full matchup pool for the joint simulation. Repeated season weights use the ordered season years of each defense window. Each new result updates the league and offense windows in publication order. The scan can share eligible box scores with other player methods. Reconcile team minutes before selecting the role sample for the baseline and opponent adjustment.

The live NBA dashboard screens player eligibility before comparing prices. It preserves the distribution for eligible props and records the reason for withholding both sides of a line. See the shared roster rules below.

## OAM NFL

Check the supporting snap records before attributing a workload change to the matchup. A teammate missing throughout the sample supplies no new workload information.

Opponent-Adjusted Matchup separates defensive effects on how many chances an offense gets from effects on what it gains from those chances. Use component and position profiles where there is support and inspect the degree of shrinkage when a matchup looks unusually strong. Evaluate against unadjusted player models out of sample.

### Implementation

Fit chronological schedule-adjusted actual-versus-expected football components from saved team and player data. Neutralize prior performance before applying the upcoming defense's shrunk effect once. The NFL implementation uses position-aware profiles where eligible. Its shared yardage simulation requires credited receptions or carries for observations with nonzero yards. Replay reuses recency weights for matching sequences of season years while retaining component and position histories for each defense. The league and offense windows retain the ordered production and exposure values used in each rate.

## OAM NCAAF

Use college Opponent-Adjusted Matchup to evaluate how the next defense changes a player's expected opportunities and conversion. The reference cohort comprises selected schools and their saved opponents. Treat sparse component profiles as limited evidence and compare the forecast with college UO on the same point-in-time sample.

### Implementation

The college path fits lagged actual-versus-expected defense components for pass share, completion, receiving and rushing efficiency, and interceptions. It neutralizes historical rates, then applies uncertain shrunk opponent effects using eligible defense games. Completed ESPN boxes can backfill missing history. Both upcoming defenses need usable profiles. The replay keeps school-specific inputs separate and reuses only weights that match the season sequence, half-life and prior-season discount. College production and exposure windows advance only when earlier results become available.

## PGE NBA

A prop can miss when minutes, opportunities or conversion fall short. Compare the raw estimate with the calibrated filter probability when shown. FanDuel and Kalshi Quick Filtering can reduce confidence only after testing the same method set on earlier games.

Distinguish a change in expected possessions from a change in minutes. Check whether the absent teammates have already missed the entire recent sample.

Pace & Game Environment estimates how expected possessions, game script and possible overtime alter NBA player opportunity. Use it for props sensitive to playing time and game volume. Check results against UO under the same quote cutoff and review calibration by projected pace and role. Verify that the team volume and minutes inputs include the latest eligible season before interpreting a pace change.

Faster pace can raise player volume only while the player is on court. Review the NBA roster check for participation concerns.

### Implementation

Fit regulation volume using lagged NBA team and opponent data, with historical duration and possession inputs. Sample paired volume and score-script scenarios, then condition player opportunity and conversion on each scenario. The saved service uses the simulated distribution to price the quote and records the settings and input fingerprint. Replay pairs team boxes once per game in each history and uses the later publication time. Prior date batches can be reused when their source rows and settings match. When the input histories and simulation settings agree, PGE can use the same baseline draws as UO. The pace scenarios still run separately. Reconcile NBA team minutes before drawing the shared usage baseline or adjusting for pace.

The live NBA dashboard screens player eligibility before comparing prices. It preserves the distribution for eligible props and records the reason for withholding both sides of a line. See the shared roster rules below.

## PGE NFL

Review changes in individual workload alongside the game script. An absence spanning every observed appearance cannot establish another increase in carries or targets.

Pace & Game Environment examines how team volume and lead or trail scenarios affect passing, rushing and player opportunities. Use it when the flow of the game may shift the prop distribution materially. Check which historical play source was available and evaluate model performance on chronological, point-in-time inputs.

### Implementation

The NFL path uses saved play-by-play to identify play types, sacks and scrambles when available, and labels the team box-score fallback. It fits regulation volume, samples paired opponent scenarios and allocates opportunities under the simulated game script. The per-event yardage fit skips lateral yardage with zero credited receptions or carries. Prop probabilities come from the final seeded distribution. A replay checks both team rows before selecting the play source. Changes to earlier inputs invalidate affected volume fits.

## PGE NCAAF

Use college Pace & Game Environment to test how paired play volume and score scripts affect player opportunities. It requires a larger joint cohort than a simple recent-workload baseline. Inspect which schools contribute to calibration and compare the output with college UO under identical cutoffs.

### Implementation

Fit the lagged and partially pooled college pace model on paired full-game NCAA plays and score margins. Reuse held-forward paired residuals to simulate volume and game script before sampling player roles. Completed ESPN boxes can backfill missing player and team observations. The full-game source includes college overtime within the recorded volume. Replay identifies each fitted date by the ordered college inputs through that date. Training still requires both an earlier kickoff and an earlier result.

## PTR NBA

A prop can miss when minutes, opportunities or conversion fall short. Compare the raw estimate with the calibrated filter probability when shown. FanDuel and Kalshi Quick Filtering can reduce confidence only after testing the same method set on earlier games.

Check the retrieval time of the injury report. If a refresh crosses the forecast cutoff, the rotation uses the latest eligible report from the preceding 30 minutes. An unavailable report leaves the baseline rotation in place.

Playing-Time Rotation treats a player's minutes and chance to appear as distinct drivers of NBA prop uncertainty. Compare projected minutes and conditional prop probabilities against observed appearances. Use the model as a rotation-sensitive alternative when recent team boxes support stable estimates of role. Check the latest complete rotation date. An older rotation can overstate a current reserve’s minutes.

The live dashboard withholds a prop when the player appears in fewer than half of rotation draws or the NBA roster check flags the role.

### Implementation

Sample complete historical team rotations, normalize recorded overtime and reallocate the 240 regulation minutes under per-player caps. Scale each player's shares with sampled minutes and allocate integer team event pools. Report participation and conditional minutes separately from the prop's win, loss, and push probabilities. Backtests prepare the season history once, then resolve rosters at each tipoff and share the matchup simulation across scored appearances. A scan can reuse eligible NBA player and team boxes while fitting its own rotations at the snapshot cutoff. Use both teams’ published player totals to recover missing team minutes before selecting the rotation window. Resolve corrected reports by player and club, using the Eastern game date for expected returns.

The live NBA dashboard screens player eligibility before comparing prices. It preserves the distribution for eligible props and records the reason for withholding both sides of a line. See the shared roster rules below.

## ILA NBA

A prop can miss when minutes, opportunities or conversion fall short. Compare the raw estimate with the calibrated filter probability when shown. FanDuel and Kalshi Quick Filtering can reduce confidence only after testing the same method set on earlier games.

Injury & Lineup Adjustment evaluates NBA player-prop sensitivity to teammates being available, absent or limited. Use timestamped evidence and review the weight of matching role samples. Compare alternative documented scenarios and inspect participation separately from conditional prop probabilities. Check recent rotation coverage and the date of each absence before comparing lineup scenarios.

Compare saved lineup scenarios with current roster evidence. The live dashboard withholds props for flagged roles and participation below half of simulated paths.

### Implementation

Resolve the latest eligible timestamped injury packet and an optional saved lineup scenario at the quote cutoff. Build feasible 240-minute rotations, infer role and shooting changes from historical teammate-presence cohorts, and shrink sparse evidence toward pooled rates. Save source timestamps, matched role weight, participation and minutes estimates for replay. Replay can reuse the season box scores while selecting injury evidence and lineup scenarios separately for each matchup cutoff. During Quick Filtering, ILA can share eligible boxes with PTR while applying its own lineup evidence and role adjustments. Use reconciled NBA team minutes before sampling lineup rotations. Resolve ESPN club codes and the latest unambiguous status at retrieval, and compare return dates against the Eastern game date.

The live NBA dashboard screens player eligibility before comparing prices. It preserves the distribution for eligible props and records the reason for withholding both sides of a line. See the shared roster rules below.

## PPP NBA

Alternate lines on the same game share a score. Compare the raw estimate with the calibrated filter probability when shown. FanDuel and Kalshi Quick Filtering can reduce confidence only after testing the same method set on earlier games.

For market forecasts, assess confirmed absences together. If the full comparison lacks support, exclude only absences already present in all five recent verified games and retry with the same evidence requirements. Review the reported sample before interpreting an edge.

Each selected method must clear both thresholds. Quick Filtering and Market Summary recheck the thresholds after any validated calibration. Assess accuracy across games because several lines can depend on one score.

Forecast NBA matchups by combining scoring efficiency per possession with a common possession forecast. Inspect whether a projected total reflects pace, efficiency, or both. Evaluate score, margin and total calibration on earlier-held-out NBA games, including integer spread and total pushes.

### Implementation

The NBA PPP module estimates possessions from team boxes, fits the NBA-specific opponent-adjusted efficiency baseline and projects a shared pace. The saved NBA service calibrates score errors chronologically and returns moneyline, spread and total probabilities with sport-specific settlement rules. Replay evaluates complete tipoff groups from newest to oldest until the calibration sample is full. Each fit still excludes results unavailable at its tipoff. The calibration step reads scores directly from the validated away and home pairs in each tipoff group. Games at the same tipoff share a league fit. A later validation step may reuse that fit only if the earlier rows, cutoff and model settings match. Newly published scores enter calibration in complete tipoff groups.

## PPP NFL

Forecast NFL scoring by separating offensive scoring per play from the chances created by projected drives and plays. Use the offense, defense and volume components to understand which assumptions drive the spread or total. Evaluate on chronologically held-forward games with realistic spread and total pushes.

### Implementation

Prepare NFL play and drive observations and fit the joint log-link offensive and defensive scoring-per-play ratings. Estimate shared drive and play opportunities, account for eligible non-offensive scoring, and fit chronological score errors for margin and total probabilities. The saved-market service prices the actual quote and stores the input context. Within a replay, matchups with identical eligible observations can share weekly validation errors. The scoring fit retains its own cutoff weights.

## PPP NCAAF

Use college PPP to compare opponent-adjusted scoreboard scoring per play and projected pace for the selected schools. Validate within the scope of the available school cohort and monitor how early-season samples affect the estimates. Compare with college PPA and Elo on the same cutoffs.

### Implementation

The college PPP module fits regularized log-link scoring per play from saved team rows. Its play forecast averages own offensive plays and opposing defensive plays. Completed ESPN boxes can backfill eligible game pairs using observed passing and rushing attempts. The college calibration path fits score errors chronologically and prices football margins and totals with integer pushes. Replay reuses weekly calibration only for identical college histories and settings. A changed school cohort or lookback can require a new fit.

## EPA NBA

Alternate lines on the same game share a score. Compare the raw estimate with the calibrated filter probability when shown. FanDuel and Kalshi Quick Filtering can reduce confidence only after testing the same method set on earlier games.

For market forecasts, assess confirmed absences together. If the full comparison lacks support, exclude only absences already present in all five recent verified games and retry with the same evidence requirements. Review the reported sample before interpreting an edge.

Use event-based expected possession value to evaluate how on-court events change the expected scoring of a possession, then apply adjusted team efficiency and pace to a pregame forecast. Inspect data reconstruction readiness and held-forward calibration before interpreting apparent matchup advantages.

### Implementation

Reconcile saved public event feeds with scoreboard and box totals before reconstructing possession labels. Fit expected remaining possession value from pre-action state, derive signed team residual rates, and combine the resulting efficiencies with a shared-pacing model. The NBA EPA service uses distinct inputs, archives and chronological score-error calibration. A replay can reuse validation errors only when the eligible rows, ordered game IDs, possession-state statistics and settings match. Each weekly fit aligns the reconciled games to possession states once and reads validation scores from the checked pairs. When a replay adds games partway through an ISO week, every new matchup uses the original first tipoff of that week as its training cutoff. The final pregame estimate still uses its own cutoff.

## EPA NFL

Expected Points Added measures changes in expected scoring across plays. Use separate passing and rushing components to explain matchup efficiency and the scoring bridge. Evaluate score and probability calibration at the saved quote rather than interpreting a raw EPA advantage as a spread on its own.

### Implementation

Aggregate signed NFL passing and rushing EPA with qualifying play exposures. Fit weighted ridge team effects and the EPA-specific scoring bridge, then combine projected play mix and volume. Earlier held-forward score errors determine uncertainty and support push-aware pricing of the saved line. Replay shares weekly validation errors across matching histories while each forecast retains its own time weights.

## EPA NCAAF

Use college PPA to translate signed provider play efficiency into pregame scoring estimates for a selected-school cohort. Monitor provider coverage and qualification rules before comparing teams. Validate college PPA independently from NFL EPA and NBA event-based EPV.

### Implementation

The NCAAF EPA module uses saved CFBD game PPA and provider-defined qualifying plays. It retains negative observations, estimates offense and opposing defense effects, and fits a nonnegative scoring-per-play bridge. A CFBD play archive can provide missing PPA after its counts and aggregates match saved official results. Chronological college calibration produces probability estimates from the saved quotes. Replay can share weekly validation errors across identical eligible PPA histories, including their season and week assignments.

## ELO NBA

Alternate lines on the same game share a score. Compare the raw estimate with the calibrated filter probability when shown. FanDuel and Kalshi Quick Filtering can reduce confidence only after testing the same method set on earlier games.

For market forecasts, assess confirmed absences together. If the full comparison lacks support, exclude only absences already present in all five recent verified games and retry with the same evidence requirements. Review the reported sample before interpreting an edge.

Use Elo and power ratings as a transparent NBA team-strength benchmark. The rating and point-margin signals inform winners and spreads, while a related scoring and pace model supplies totals. Validate calibration across season transitions and on held-forward NBA box scores.

### Implementation

The NBA configuration updates sequential neutral ratings from prior results and fits weighted regularized point margins. A separate positive scoring and shared-pacing model supplies the score and total signal. Chronological calibration reconciles the first-stage forecasts and keeps NBA archives and settings scoped to the sport. Replay checks the ordered game history before resuming Elo updates. It keeps simultaneous tipoffs together and releases pending scores only after their availability time. The margin and scoring fits use the same team indices, and the rating updates follow the validated tipoff order. Simultaneous matchups share one league fit. Validation can use that same fit only for matching inputs and cutoff. Each team keeps its own rating, and neutral games retain their own venue adjustment.

## ELO NFL

Use Elo to benchmark NFL win strength and compare how point-margin and per-opportunity scoring models respond to the same matchup. Examine season carryover and confidence in early-season ratings. Replay prior quotes with data available at the quoted time for a fair comparison with NFL PPP or EPA.

### Implementation

Run the NFL Elo configuration on saved results in chronological order with regularized power margins and a separate positive efficiency and drive-based scoring engine. Fit the reconciliation on earlier prediction errors. The NFL forecast service preserves season settings, archived inputs and push-aware outputs. Replay retains pending updates across a reusable stretch of identical games. Each weekly validation fit observes the original cutoff and season carry. The weekly power and scoring fits share one team index for the eligible games. A weekly holdout can reuse a fit computed at the same kickoff with identical ordered observations and settings. The held scores are evaluated separately.

## ELO NCAAF

Use college-specific Elo and power margins as a selected-school rating baseline. Compare spreads and totals against college PPP and PPA on a consistent cohort and evaluate the contribution of previous seasons. Sparse or changing schedules require particular care when comparing teams.

### Implementation

The college Elo configuration applies its own seasonal carry, ridge scoring margins, and reconciliation. Positive scoring rates are measured per play through a shared scoring adapter. Completed ESPN boxes can backfill paired team games using observed passing and rushing attempts. College CSV drive fields retain their original definitions and probabilities use the college chronological score errors. A replay can reuse sequential ratings for an unchanged stretch of college games, including delayed results and season transitions. The power and scoring fits use the same school index within each training window. A weekly fit can be reused within the replay only for the same school cohort, ordered observations, cutoff and settings. Each game keeps its own eligibility checks.

## PACE NBA

Alternate lines on the same game share a score. Compare the raw estimate with the calibrated filter probability when shown. FanDuel and Kalshi Quick Filtering can reduce confidence only after testing the same method set on earlier games.

For market forecasts, assess confirmed absences together. If the full comparison lacks support, exclude only absences already present in all five recent verified games and retry with the same evidence requirements. Review the reported sample before interpreting an edge.

Pace & Possession forecasts an NBA game's shared regulation pace and the two teams' scoring efficiencies. Use the joint score distribution to evaluate game totals, team totals, spreads and moneylines consistently. Inspect tradeoffs between pace uncertainty and scoring uncertainty in held-forward NBA games.

### Implementation

Prepare duration-aware team boxes and estimate possessions from shooting, rebounding and turnovers. Fit regularized team tempo and log-efficiency regressions, estimate held-forward pace errors and correlated scoring errors, then simulate seeded score pairs with time-scaled overtime. Store integer score and margin counts for probability, push and interval calculations. Replay visits the latest regulation tipoff groups first and finishes the entire boundary group before selecting calibration errors. Quick Filtering can share duration-aware boxes with AODE and Four Factors. Each method estimates its own scoring effects. The replay validates newly added games separately when the earlier observations remain unchanged. It fits one league model for simultaneous matchups and generates the complete seeded score sample for each game.

## AODE NBA

Alternate lines on the same game share a score. Compare the raw estimate with the calibrated filter probability when shown. FanDuel and Kalshi Quick Filtering can reduce confidence only after testing the same method set on earlier games.

For market forecasts, assess confirmed absences together. If the full comparison lacks support, exclude only absences already present in all five recent verified games and retry with the same evidence requirements. Review the reported sample before interpreting an edge.

Adjusted Offensive & Defensive Efficiency expresses offense and defense in points per 100 possessions around a league baseline. It is useful for explaining whether a matchup forecast comes from scoring production, defensive suppression, or volume. Compare it with NBA PACE and Four Factors using identical point-in-time replays.

### Implementation

Fit additive ridge offense, opposing defense and venue terms to duration-aware NBA observations. Use the shared PACE estimator for possessions and held-forward regulation games for paired scoring-rate calibration. Simulate score pairs, shared volume and time-scaled overtime, then archive rated inputs, settings and push-aware market outputs. Replay selects regulation calibration games in complete tipoff groups and reuses their errors only when the underlying observations and settings agree. The scan shares prepared boxes with PACE and Four Factors when source revisions agree. A backtest shares the fitted league efficiencies across games with an identical cutoff. Each matchup retains its own scoring rates, venue and full sequence of regulation and overtime draws.

## FF NBA

Alternate lines on the same game share a score. Compare the raw estimate with the calibrated filter probability when shown. FanDuel and Kalshi Quick Filtering can reduce confidence only after testing the same method set on earlier games.

For market forecasts, assess confirmed absences together. If the full comparison lacks support, exclude only absences already present in all five recent verified games and retry with the same evidence requirements. Review the reported sample before interpreting an edge.

Four Factors explains NBA scoring through shooting, turnovers, offensive rebounds and free-throw pressure. Use it when understanding the components of a matchup matters alongside the final price. Check each factor's held-forward errors and compare market calibration against AODE and PACE.

### Implementation

Fit factor-specific exposure-weighted regularized offense, defense and venue effects. Combine projected factors and free-throw accuracy with the box-score scoring and possession identities. Draw paired factor and pace errors from held-forward games, reconcile efficiency with shared pace, and simulate seeded full-game score pairs for pricing. Replay checks factor exposures for the entire tipoff group before selecting the most recent eligible paired errors. Quick Filtering can reuse prepared duration-aware boxes. Four Factors still validates its own counts and requires positive exposures for held-out errors. The replay checks new boxes separately only when prior boxes remain unchanged and the games are disjoint. A shared tipoff fit still produces a separate paired-error simulation for every matchup.

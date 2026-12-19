# Playing-Time Rotation (PTR)

PTR forecasts NBA player props from saved player and team box scores. Choose
**Playing-Time Rotation (PTR)** in the NBA player forecast selector or Quick
Filtering. **Backtesting → Player Stats** and **Strategy & Research** also list PTR.

The model samples recent complete team rotations with recency and season weights.
It shrinks positive minutes toward comparable historical roles and reallocates
the sampled minutes under a 48-minute player cap. Every rotation contains 240
regulation minutes, including players whose props are absent from the snapshot.
Historical overtime is normalized to regulation time. Confirmed absences from a
supplied injury packet can change the rotation when its report and retrieval
timestamps are at or before the quote cutoff.

If a live availability refresh finishes after the analysis cutoff, PTR checks
the local archive for the latest eligible packet within the prior 30 minutes.
This preserves valid absence information without using a later correction.
The lookup makes no additional network request. With no eligible packet,
the rotation uses the existing baseline. A replay with availability disabled
continues to exclude injury packets.

When team minutes are missing, the shared NBA history loader verifies both
published player boxes before using their duration. This keeps current-season
rotations available when ESPN supplies only individual minutes. A five-minute
overtime adds 25 team minutes before normalization. A partial or late box
cannot supply the missing duration. The rotation window still requires a
complete per-player minute allocation. The game date for a scheduled return
is the Eastern date of tipoff. ESPN club abbreviations use the box-score mapping.

Player opportunity shares scale with minutes before the simulation draws from
integer team pools. It projects points, rebounds, assists, made threes, steals,
blocks, turnovers, and supported combinations. The probability of playing and
minutes conditional on playing are reported separately. Prop win, loss, and push
probabilities use draws in which the player participated. A nonappearance is
outside that distribution.

Replay uses the same saved-box model with injury packets disabled and evaluates
recorded appearances. Saved reports include actual minutes, projected minutes
conditional on playing, and the modeled share of rotation paths played. The
reported participation share is based on complete historical team boxes and
recent team membership inferred from appearances. These inputs do not provide
timestamped starting lineups, substitution paths, minutes restrictions, or an
overtime forecast.

## Run against a saved snapshot

NBA Quick Filtering shares eligible boxes across methods for the same sources, revisions, matchup and cutoff. PTR reads its own copy, resolves roster membership and exclusions, and runs the full rotation simulation. Team observation checks for the diagnostics run once per team.

For an all-player backtest, each matchup uses one joint rotation simulation. The replay indexes individual histories only for players still to score. All players in the original matchup pool remain eligible for the simulation, including when a run resumes mid-game. Roster resolution still uses the full eligible league history.

```powershell
python -m models.Player_Stats.Playing_Time_Rotation saved_snapshot.json
```

Provide NBA `game_id`, `home_team`, `away_team`, timezone-aware `commence_time`
and `pulled_at`, and the normal player market `rows`. Use `--prepare` to download
the public historical player and team boxes if they are missing. Both the
appearance and its publication timestamp, or the repository's conservative
publication proxy, must precede the forecast cutoff.

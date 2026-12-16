"""Paired, regulation-equivalent team volume with observed game scripts."""
import numpy as np
import pandas as pd
from models.season_weights import season_ids


def volume_rows(sport, teams):
    teams = teams.assign(season=season_ids(teams, sport))
    # Extract the small set of inputs once. Group positions preserve the two
    # teams' original order even if the source index is duplicated or shuffled.
    fields = ['team', 'opponent', 'event_date', 'available_at', 'season', 'pts', 'pf', 'plus_minus']
    needed = ['fga', 'fta', 'oreb', 'tov', 'min']
    proxy = ['attempts', 'carries', 'sacks_suffered']
    fields += needed if sport == 'NBA' else [*proxy, 'pge_reg_plays', 'pge_ot_plays']
    records = list(teams[[c for c in fields if c in teams]].itertuples(index=False))
    has_boxes = set(needed) <= set(teams)
    has_proxy = set(proxy) <= set(teams)
    output = []
    for game_id, positions in teams.groupby('game_id', sort=False).indices.items():
        if len(positions) != 2:
            continue
        a, b = records[positions[0]], records[positions[1]]
        if (pd.isna(a.team) or pd.isna(b.team) or a.team == b.team
                or 'opponent' not in teams or a.opponent != b.team or b.opponent != a.team
                or a.event_date != b.event_date):
            continue
        if sport == 'NBA':
            if not has_boxes:
                continue
            inputs = [getattr(r, field) for r in (a,b) for field in needed]
            if any(value is pd.NA for value in inputs) or not np.isfinite(np.asarray(inputs, float)).all():
                continue
            duration = (float(a.min)+float(b.min))/10
            if duration < 47.9 or abs(float(a.min)-float(b.min)) > 1:
                continue
            if not np.isclose((duration-48)/5, round((duration-48)/5), atol=.03):
                continue
            possessions = np.mean([r.fga+.44*r.fta-r.oreb+r.tov for r in [a,b]])
            volumes = [possessions*48/duration]*2
            extra = [duration-48]*2
            mode = 'estimated possessions / actual minutes'
        else:
            pbp = 'pge_reg_plays' in teams and pd.notna(a.pge_reg_plays) and pd.notna(b.pge_reg_plays)
            if pbp:
                volumes = [float(r.pge_reg_plays) for r in [a,b]]
                extra = [float(r.pge_ot_plays) for r in [a,b]]
                mode = 'saved nflverse play-by-play'
            else:
                if not has_proxy:
                    continue
                volumes = [float(r.attempts+r.carries+r.sacks_suffered) for r in [a,b]]
                extra = [0., 0.]
                mode = 'box-score plays proxy; overtime unseparated'
            duration = 60.
        scores = [float(getattr(r, 'pts', getattr(r, 'pf', np.nan))) for r in [a,b]]
        # A supplied margin is preferable to inferring a missing score.
        margins = [float(getattr(r, 'plus_minus',np.nan)) for r in [a,b]]
        margins = [value if np.isfinite(value) else scores[i]-scores[1-i] for i,value in enumerate(margins)]
        if not np.isfinite([*volumes, *extra, *margins]).all() or min(volumes) <= 0:
            continue
        if not np.isclose(margins[0], -margins[1], atol=.1):
            continue
        for i,r in enumerate([a,b]):
            output.append(dict(game_id=str(game_id),team=r.team,opponent=[b,a][i].team,
                event_date=r.event_date,available_at=max(a.available_at,b.available_at),
                volume=volumes[i],allowed_volume=volumes[1-i],extra=extra[i],duration=duration,
                margin=margins[i],source=mode,season=r.season))
    result = pd.DataFrame(output)
    if result.empty:
        raise ValueError('PGE needs paired team boxes with opponents, scoring margins and valid volume. Prepare both seasons.')
    return result.sort_values(['event_date','game_id','team']).reset_index(drop=True)

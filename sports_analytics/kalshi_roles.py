"""Pregame Quick Filtering checks. Never rescale a fitted prop probability."""
import math

import pandas as pd

from models.Player_Stats.Weighted_Historical_Performance.historical_data import identity_name, seasons_for
from .availability import nba_reports
from .availability_adjustment import club, confirmed_out
from .data import DataSourceError


def _absences(source, packet):
    sport = source['sport']
    teams = {club(source[key], sport): {} for key in ('home_team', 'away_team')}
    rows = nba_reports(packet, teams) if sport == 'NBA' else packet['reports']
    for row in rows:
        team = club(row.get('team_code') or row.get('team'), sport)
        if team not in teams or not confirmed_out(row, sport, source['commence_time']):
            continue
        teams[team][identity_name(row['player'])] = row['player']
    return teams


def _roles(source, history, absences, subjects):
    players, _, ledger = history
    sport = source['sport']
    season = seasons_for(sport, source['commence_time'])[-1]
    names = subjects.union(*(set(team) for team in absences.values()))
    rows = players.loc[players.season.eq(season) & players['_name'].isin(names)]
    rows = rows.sort_values(['event_date', 'game_id'])
    stints = {}
    for name, appearances in rows.groupby('_name'):
        if appearances.entity_id.nunique() != 1:
            continue
        team = appearances.iloc[-1].team
        if team not in absences:
            continue
        other = appearances.loc[appearances.team.ne(team)]
        if not other.empty:
            appearances = appearances.loc[appearances.event_date.gt(other.iloc[-1].event_date)]
        if not appearances.empty:
            stints[name] = appearances

    roles = {}
    for name in subjects.intersection(stints):
        own = stints[name]
        team = own.iloc[-1].team
        position = str(own.iloc[-1].get('position', ''))
        field = 'min' if sport == 'NBA' else {'RB':'carries', 'QB':'attempts', 'WR':'targets', 'TE':'targets'}.get(position)
        role = roles[name] = dict(team=team)
        if name in absences[team]:
            role['reason'] = f'{team} lists this player as unavailable.'
            continue
        if field not in own:
            continue
        values = pd.to_numeric(own[field], errors='coerce').dropna()
        if sport == 'NBA':
            values = values[values.gt(0)]
        if values.empty:
            continue
        role.update(field=field, recent=float(values.tail(5).mean()), recent_n=min(5,len(values)))
        missing = {}
        higher = False
        for key, label in absences[team].items():
            mate = stints.get(key)
            if mate is None or mate.iloc[-1].team != team:
                continue
            load = pd.to_numeric(mate[field], errors='coerce').dropna()
            if sport == 'NBA':
                load = load[load.gt(0)]
            if len(load) < 3:
                continue
            same_position = position and position == str(mate.iloc[-1].get('position',''))
            # A rotation change can span multiple positions. Count games
            # without all established rotation players together, using the
            # same 12-minute minimum as the availability overlay.
            if sport == 'NBA' and load.mean() >= 12:
                missing[key] = label
            if same_position and load.mean() > values.mean() and (sport != 'NBA' or key in missing):
                missing[key] = label
                higher = True
        if not missing:
            continue
        # Require verified participation by the subject. A missing box or
        # incomplete snap ledger cannot establish a teammate's absence.
        count = 0
        if not ledger.empty:
            start = max(stints[key].event_date.min() for key in missing)
            active = ledger.loc[ledger.season.eq(season) & ledger.team.eq(team)
                                & ledger.event_date.ge(start) & ledger.played]
            played = set(active.loc[active['_name'].eq(name), 'game_id']).intersection(own.game_id)
            together = set(active.loc[active['_name'].isin(missing), 'game_id'])
            count = len(played - together)
        label = ', '.join(sorted(missing.values()))
        role['sample'] = f"{count} game{'s' if count != 1 else ''} without {label} this season"
        if higher and count < 3:
            role['reason'] = f"{team} · {role['sample']}. Need 3 to verify the changed workload."
    return roles


def screen(ranked, source, availability, packet, fits):
    props = [item for item in ranked['matches'] if item['target']['market_key'].startswith('player_')]
    if not props:
        return
    subjects = {identity_name(item['target']['subject']) for item in props}
    roles, absences = {}, {}
    problem = None
    if packet is None:
        problem = 'No current pregame injury report. Refresh and rerun Quick Filtering.'
    else:
        absences = _absences(source, packet)
        try:
            history = availability._inputs(source, pd.Timestamp(source['pulled_at']))
            roles = _roles(source, history, absences, subjects)
        except (DataSourceError, OSError, ValueError, KeyError):
            problem = 'Could not verify current player workloads from saved participation history.'

    withheld, skipped = {}, set()
    for item in props:
        subject = item['target']['subject']
        role = roles.get(identity_name(subject), {})
        reason = problem or role.get('reason')
        if not reason and not role and any(absences.values()):
            reason = 'Could not verify this player’s current team and workload.'
        if reason:
            withheld[subject] = reason
            skipped.add(id(item))
            continue
        if not role:
            continue
        parts = [role['team']]
        if 'recent' in role:
            parts.append(f"Last {role['recent_n']} appearances averaged {role['recent']:.1f} {role['field']}")
        for estimate in item['estimates']:
            method = estimate['method']
            if method not in {'PTR','ILA'}:
                continue
            key = (subject, item['target']['market_key'].removesuffix('_alternate'))
            forecast = fits.get(method)
            info = getattr(forecast, 'availability', {}) or {}
            expected = set(absences[role['team']])
            excluded = {name for team,name in info.get('excluded',[]) if team == role['team']}
            if expected and (info.get('fetched_at') != packet['fetched_at'] or not expected <= excluded):
                withheld[subject] = f"{role['team']} · {method} could not verify all current rotation exclusions."
                skipped.add(id(item))
                break
            fit = getattr(forecast, 'forecasts', {}).get(key)
            minutes = getattr(fit, 'diagnostics', {}).get('minutes_if_playing')
            if minutes is not None and math.isfinite(minutes):
                parts.append(f'{method} {minutes:.1f} min if playing')
        if role.get('sample'):
            item.setdefault('injury_impact', {})['workload_sample'] = role['sample']
        item['role_context'] = ' · '.join(parts)
    if withheld:
        ranked['withheld'] = withheld
        ranked['withheld_count'] = len(skipped)
        ranked['matches'] = [item for item in ranked['matches'] if id(item) not in skipped]

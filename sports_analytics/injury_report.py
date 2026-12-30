"""Display-only NBA and NFL availability context from saved regular-season boxes."""
from copy import copy
import math
import sqlite3

import pandas as pd

from models.Player_Stats.Usage_Opportunity.historical_data import eligible
from models.Player_Stats.Weighted_Historical_Performance.historical_data import identity_name, seasons_for
from .availability import OUT, nba_reports, nba_still_out
from .availability_adjustment import club, summary
from .data import DataSourceError, Query
from .history_freshness import scan_inputs
from .information import timestamp


NBA_STATS = {'pts':'Points', 'reb':'Rebounds', 'ast':'Assists', 'fg3m':'Threes', 'stl':'Steals',
             'blk':'Blocks', 'tov':'Turnovers'}
NFL_STATS = {'attempts':'Pass attempts', 'passing_yards':'Pass yards', 'carries':'Carries',
             'rushing_yards':'Rush yards', 'targets':'Targets', 'receptions':'Catches',
             'receiving_yards':'Rec. yards', 'def_tackles_solo':'Solo tackles', 'def_sacks':'Sacks'}


def contributions(players, teams, injuries, cutoff, sport='NBA'):
    """Use the ratio of totals over matched appearances, never team averages over a different schedule."""
    clubs = {item['team'] for item in injuries}

    def boxes(frame):
        frame = frame.assign(team=frame['team'].map(lambda name:club(name,sport)))
        return eligible(frame[frame.team.isin(clubs)], cutoff, sport)

    players = boxes(players)
    if sport=='NBA':
        minutes = pd.to_numeric(players['min'], errors='coerce')
        players = players[minutes.gt(0) & minutes.lt(math.inf)].copy()
    players['_name'] = players['entity_name'].map(identity_name)
    keys = ['team', 'game_id']
    if teams is not None:
        teams = boxes(teams).drop_duplicates(keys, keep=False).set_index(keys)
    results = {}
    for injury in injuries:
        key = injury['team'], identity_name(injury['player'])
        own = players[players.team.eq(key[0]) & players['_name'].eq(key[1])]
        if not key[1] or own.empty or own.entity_id.nunique() != 1:
            continue
        games = own.set_index(keys)
        totals = teams.reindex(games.index) if teams is not None else {}
        stats = {}
        for stat in NBA_STATS if sport=='NBA' else NFL_STATS:
            if stat not in games:
                continue
            values = pd.to_numeric(games[stat], errors='coerce')
            if values.isna().any() or not values.ge(0).all() or not math.isfinite(values.sum()):
                continue
            share = None
            if stat in totals:
                team = pd.to_numeric(totals[stat], errors='coerce')
                if team.notna().all() and team.ge(values).all() and 0 < team.sum() < math.inf:
                    share = float(values.sum() / team.sum())
            stats[stat] = dict(average=float(values.mean()), share=share)
        result = dict(games=len(own),stats=stats)
        if sport=='NBA':
            result['minutes']=float(own['min'].astype(float).mean())
        else:
            # Omit irrelevant zero production columns, especially for defenders.
            result['stats']={key:value for key,value in stats.items() if value['average']>0}
        if 'position' in own and own.position.notna().any():
            result['position']=str(own.position.dropna().iloc[-1])
        results[key]=result
    return results


def build_report(data, snapshot, info):
    injuries = info['injuries']
    start, pulled = timestamp(snapshot.get('commence_time')), timestamp(snapshot.get('pulled_at'))
    if not injuries or not start or not pulled:
        return None
    sport = snapshot.get('sport','NBA')
    season = seasons_for(sport, start)[-1]
    cutoff = min(start, pulled)

    def load():
        players, teams = [data.cached(data.key(Query(sport, season, kind, 'regular'))) for kind in ('player', 'team')]
        if players is None:
            return {}
        return contributions(players.frame, teams.frame if teams is not None else None, injuries, cutoff, sport)

    inputs = scan_inputs()
    key = ('injury cards', sport, season, cutoff, tuple(sorted((i['team'], i['player']) for i in injuries)))
    try:
        records = inputs.get(key, load) if inputs else load()
    except (DataSourceError, sqlite3.Error, OSError, ValueError, TypeError, KeyError):
        # A missing or incompatible box score must never block a forecast or hide a status.
        records = {}
    players = [{**item, **records.get((item['team'], identity_name(item['player'])), {})} for item in injuries]
    for player in players:
        if player['status'].casefold() in OUT and player.get('return_date'):
            returning=pd.to_datetime(player['return_date'],errors='coerce')
            if pd.notna(returning):
                player['return_by_game']=(not nba_still_out(player,start) if sport=='NBA' else
                                          returning.date()<=pd.Timestamp(snapshot['commence_time']).date())

    def usage(item):
        if sport=='NBA':
            return item.get('minutes',0)
        return max((stat.get('share') or 0 for stat in item.get('stats',{}).values()),default=0)
    players.sort(key=lambda p: (-usage(p),p['team'],p['player']))
    return dict(players=players,sport=sport,season=season,cutoff=cutoff.isoformat(),fetched_at=info.get('fetched_at'),
                teams=[club(snapshot[k],sport) for k in ('away_team','home_team') if snapshot.get(k)])


def method_effects(forecast, info, method):
    """Keep only recorded model changes. A player's historical output is never a deduction."""
    changes=[]
    names_by_key={identity_name(p['player']):p['player'] for p in info['injuries']}
    for item in info.get('applied',[]):
        names=[entry['player'].removeprefix('absent:') for entry in item.get('players',[]) if entry.get('player')]
        names=[names_by_key.get(identity_name(name),name) for name in names]
        if item.get('team') and item.get('score_change'):
            own,other=item['score_change']
            if all(math.isfinite(x) for x in (own,other)):
                changes.append(dict(team=item['team'],own=float(own),opponent=float(other),absences=names))
        elif item.get('player') and item.get('market'):
            fit=getattr(forecast,'forecasts',{}).get((item['player'],item['market']))
            evidence=getattr(fit,'diagnostics',{}).get('availability') or {}
            delta=evidence.get('mean_change')
            if delta is not None and math.isfinite(delta) and delta:
                change=dict(subject=item['player'],market=item['market'].removesuffix('_alternate'),
                            delta=float(delta),absences=names)
                before=evidence.get('original_mean')
                if before is not None and math.isfinite(before):
                    change.update(before=float(before),after=float(before+delta))
                workload=evidence.get('workload_change')
                if workload is not None and math.isfinite(workload) and evidence.get('workload'):
                    change.update(workload=evidence['workload'],workload_change=float(workload))
                changes.append(change)
    return {method:changes} if changes else {}


def score_changes(report):
    """Add each team's scoring and opponent-scoring shifts once, by method."""
    teams=report.get('teams',[])
    if len(teams)!=2 or len(set(teams))!=2:
        return {}
    scores={}
    for method,changes in report.get('effects',{}).items():
        for effect in changes:
            team=effect.get('team')
            if team not in teams:
                continue
            shifts=scores.setdefault(method,dict.fromkeys(teams,0.))
            shifts[team]+=effect['own']
            shifts[teams[1] if team==teams[0] else teams[0]]+=effect['opponent']
    return scores


def player_stat(item,market,sport):
    from models.Player_Stats.Weighted_Historical_Performance.markets import stat_spec
    spec=stat_spec(sport,market)
    if not spec or len(spec.fields)!=1:
        return None
    key=spec.fields[0]
    stat=item.get('stats',{}).get(key)
    if not stat or stat.get('share') is None:
        return None
    label=(NBA_STATS if sport=='NBA' else NFL_STATS).get(key,key.replace('_',' '))
    return f"{stat['share']:.1%} of {item['team']} {label.lower()}"


def projection_label(key):
    spec=key.removeprefix('player_').split('_')
    labels={'yds':'yards','tds':'TDs','pass':'passing','rush':'rushing','reception':'receiving'}
    return (' + ' if len(spec)>1 and spec[0] in ('points','rebounds') else ' ').join(labels.get(x,x) for x in spec)


def annotate(ranked):
    """Attach quote-specific context after ranking, scoped to each prompt's selected methods."""
    report=ranked.get('injury_report')
    if not report or not report.get('players'):
        return
    sport=report.get('sport','NBA')
    scores=score_changes(report)
    roster={}
    for player in report['players']:
        roster.setdefault(identity_name(player['player']),[]).append(player)
    player_effects={}
    for method,effects in report.get('effects',{}).items():
        for effect in effects:
            if 'subject' in effect:
                player_effects[method,identity_name(effect['subject']),effect['market']]=effect
    for item in ranked['matches']:
        item.pop('injury_impact',None)
        target=item.get('target') or item.get('row') or {}
        key=target.get('market_key','').removesuffix('_alternate')
        subject=target.get('subject','')
        methods=[e['method'] for e in item.get('estimates',[])] or [item.get('method')]
        context={}
        changes=[]
        if key.startswith('player_'):
            name=identity_name(subject)
            listed=roster.get(name,[])
            if name and len(listed)==1:
                player=listed[0]
                context.update(player=player['player'],team=player['team'],status=player['status'],
                               share=player_stat(player,key,sport),return_by_game=bool(player.get('return_by_game')))
            for method in methods:
                effect=player_effects.get((method,name,key))
                if effect:
                    changes.append(dict(method=method,**{k:effect[k] for k in ('before','after','delta','absences') if k in effect}))
            label='Projected '+projection_label(key)
        elif key in {'alternate_totals','alternate_spreads','team_totals'}:
            team=club(subject,sport)
            for method in methods:
                shifts=scores.get(method)
                if not shifts:
                    continue
                if key=='alternate_totals':
                    label,delta='Game total',sum(shifts.values())
                elif team not in shifts:
                    continue
                elif key=='team_totals':
                    label,delta=team+' points',shifts[team]
                else:
                    # Identify the team explicitly. Both the Yes and No contracts use this margin.
                    label,delta=team+' margin',2*shifts[team]-sum(shifts.values())
                if math.isclose(delta,0.,abs_tol=1e-12):
                    continue
                names=[name for effect in report['effects'][method] for name in effect.get('absences',[])]
                changes.append(dict(method=method,delta=delta,absences=list(dict.fromkeys(names))))
        if changes:
            context.update(label=label,changes=changes)
        if context:
            item['injury_impact']=context


def with_report(data, snapshot, record, *, method=None):
    """Attach presentation data to a shallow copy, leaving cached model outputs alone."""
    forecast = record[0]
    info = summary(forecast)
    check = getattr(forecast, 'role_check', None)
    if 'injuries' not in info and not check:
        return record
    display = copy(forecast)
    display.injury_report = (build_report(data, snapshot, info) if info.get('injuries') else
                             dict(message='No injuries reported for these teams.', fetched_at=info.get('fetched_at')))
    if check and display.injury_report:
        if 'injuries' not in info:
            display.injury_report['message'] = 'No injury report at the model cutoff.'
        display.injury_report['role_checks'] = {method: check}
    if method and display.injury_report and info.get('injuries'):
        display.injury_report['effects']=method_effects(forecast,info,method)
        if info.get('team_notes'):
            display.injury_report['team_notes'] = info['team_notes']
        if info.get('excluded') and (info.get('rotation') or info.get('lineup')):
            display.injury_report['exclusions']={method:info['excluded']}
        evidence={}
        for effect in info.get('applied',[]):
            if not effect.get('team') or effect.get('targets',[])[:1]!=['points']:
                continue
            for player in effect.get('players',[]):
                if all(player.get(key,{}).get('target_means') for key in ('playing','not_playing')):
                    name=identity_name(player['player'].removeprefix('absent:'))
                    evidence.setdefault(effect['team'],{})[name]=player
        if evidence:
            display.injury_report['evidence']=evidence
    return (display, *record[1:])


def latest(*reports):
    # Methods can use different historical cutoffs. Never union conflicting statuses.
    def retrieved(report):
        stamp = timestamp(report.get('fetched_at'))
        return stamp.timestamp() if stamp else -math.inf
    available=[r for r in reports if isinstance(r,dict) and r]
    # Rotation packets do not expose return dates. Prefer the fuller display
    # record for identical fetch times without borrowing from an older report.
    chosen=max(available,key=lambda r:(retrieved(r),sum(bool(p.get('return_date')) for p in r.get('players',[]))),
               default=None)
    checks={method:check for report in available for method,check in report.get('role_checks',{}).items()}
    if checks:
        chosen={**chosen,'role_checks':checks}
    if not chosen or not chosen.get('players'):
        return chosen
    # Retain the individual methods' evidence for the same report only.
    effects={}
    evidence={}
    exclusions={}
    notes=[]
    for report in available:
        if (report.get('fetched_at'),report.get('teams'))==(chosen.get('fetched_at'),chosen.get('teams')):
            effects.update(report.get('effects',{}))
            exclusions.update(report.get('exclusions',{}))
            evidence.update(report.get('evidence',{}))
            notes.extend(report.get('team_notes',[]))
    return {**chosen,'effects':effects,'evidence':evidence,'exclusions':exclusions,
            **({'team_notes':list(dict.fromkeys(notes))} if notes else {})}


def from_forecasts(*forecasts):
    return latest(*(getattr(forecast, 'injury_report', None) for forecast in forecasts))


def for_game(data, store, game, now):
    """Additional Information has no selected quote and uses its own pregame cutoff."""
    sport=game.get('sport','NBA')
    snapshot=dict(sport=sport,commence_time=game['start'],pulled_at=now.isoformat(),
                  home_team=game['home']['name'],away_team=game['away']['name'])
    packet, error = store.load(snapshot)
    if error or not packet:
        return dict(message='No eligible pregame injury report for this game.')
    clubs={club(game[side]['name'],sport) for side in ('home','away')}
    rows=nba_reports(packet,clubs) if sport=='NBA' else packet.get('reports',[])
    injuries=[]
    for row in rows:
        team=club(row.get('team_code') or row.get('team',''),sport)
        if team in clubs and row['status'].casefold() not in {'active','healthy'}:
            injuries.append(dict(team=team,player=row['player'],status=row['status'],return_date=row.get('return_date')))
    if not injuries:
        return dict(message='No injuries reported for these teams.', fetched_at=packet['fetched_at'])
    return build_report(data, snapshot, dict(injuries=injuries, fetched_at=packet['fetched_at']))

"""Participation splits for a linked NBA team market, using only local records."""
from html import escape

import pandas as pd

from app.sections.markets.prompt_history import outcomes
from models.Player_Stats.Weighted_Historical_Performance.historical_data import identity_name
from sports_analytics.availability import nba_reports
from sports_analytics.availability_adjustment import club, confirmed_out
from sports_analytics.historical_links import normalized_name
from sports_analytics.injury_history import nba_participation


def _summary(games, metric, target):
    if games.empty:
        return 'No verified games'
    result = outcomes(games, metric, target)
    n, hits, pushes = result.notna().sum(), result.eq('Hit').sum(), result.eq('Push').sum()
    if not n:
        return 'No recorded results'
    mean = games[metric].mean()
    average = f'{mean:+.1f} avg margin' if metric == 'scoring_margin' else f'{mean:.1f} average'
    return f'{hits}/{n} hits ({hits/n:.1%}) · {average}' + (f' · {pushes} pushes' if pushes else '')


def team_history(path, store, dataset, target, games, metric, selection, pregame):
    if games.empty or not target.get('as_of') or dataset.get('phase','regular') != 'regular':
        return None
    team = club(games.iloc[0].team, 'NBA')
    start = pd.Timestamp(target['as_of'])
    cutoff = min(pd.Timestamp(store.now()), start)
    roster = nba_participation(path, dataset['season'], team, cutoff)
    if not roster:
        return None
    source = dict(sport='NBA', commence_time=start.isoformat(), pulled_at=cutoff.isoformat())
    packet, _ = store.at_cutoff(source, minutes=24*60)
    out = {identity_name(r['player']) for r in nba_reports(packet, {team})
           if confirmed_out(r, 'NBA', start)} if packet else set()
    ids = set(games.game_id.astype(str))
    reports = {gid: by_team.get(team, {}) for gid, (_, by_team) in pregame.items()}
    # Prioritize reported absences with observed scoring history, never
    # the size or direction of the historical spread difference.
    order = sorted(roster, key=lambda key:(key not in out, -roster[key]['points'], key))
    choices, options, reported_misses = {}, [], {}
    for key in order:
        row = roster[key]
        played, missed = ids.intersection(row['played']), ids.intersection(row['missed'])
        if not (played or missed) or (not missed and key not in out):
            continue
        label = row['name']
        name_key = normalized_name(label)
        listed = {gid for gid in missed if name_key in reports.get(gid, ())}
        reported_misses[key] = listed
        for mode, text, subset in [('all','Compare · listed out' if key in out else 'Compare',None),
                                   ('missed','Did not play',missed),('out','DNP · listed out',listed),
                                   ('played','Played',played)]:
            if subset is not None and not subset:
                continue
            value = f'{team}|{key}|{mode}'
            choices[value] = key, subset
            options.append(dict(label=f'{label} · {text}' + (f' ({len(subset)})' if subset else ''),value=value))
    if not choices:
        return None
    active = selection if isinstance(selection,str) and selection in choices else None
    key, subset = choices[active or next(iter(choices))]
    row = roster[key]
    name = row['name']
    states = {}
    for gid in ids:
        if gid in row['played']:
            states[gid] = f"Played · {row['played'][gid]:g} min"
        elif gid in row['missed']:
            states[gid] = 'Did not play · listed out' if gid in reported_misses[key] else 'Did not play'
    played = games[games.game_id.astype(str).isin(row['played'])]
    missed = games[games.game_id.astype(str).isin(row['missed'])]
    unknown = len(games)-len(played)-len(missed)
    status = 'Listed out for this matchup. ' if key in out else ''
    note = (status+'Striped bars mark missed games. A missed game alone does not establish an injury. '
            '“Listed out” uses a saved pregame report within 24 hours.')
    if unknown:
        note += f' {unknown} unknown excluded from both groups.'
    label = 'Did not play'
    if active and active.endswith('|out'):
        label = 'Did not play · listed out'
        missed = missed[missed.game_id.astype(str).isin(subset)]
    info = dict(options=options,active=active,player=name,field='Player participation',
                summary=f'{name} · {label} · {_summary(missed,metric,target)}',
                baseline=f'{name} · Played · {_summary(played,metric,target)}',note=note)
    return states, info, games[games.game_id.astype(str).isin(subset)] if subset is not None else None


def mark_participation(figure, history, states, player):
    bar = figure.data[0]
    labels = [states.get(str(game),'Unknown') for game in history.game_id]
    bar.marker.pattern.shape = ['/' if label.startswith('Did not play') else '' for label in labels]
    bar.customdata = [[*details,label] for details,label in zip(bar.customdata,labels)]
    bar.hovertemplate = bar.hovertemplate.replace('<extra>', '<br>'+escape(player)+' · %{customdata[3]}<extra>')

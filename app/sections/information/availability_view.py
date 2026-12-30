"""Reviewable status, historical contributions and recorded forecast effects."""
from dash import html
from models.Player_Stats.Weighted_Historical_Performance.historical_data import identity_name
from sports_analytics.availability import OUT
from sports_analytics.information import time_text
from sports_analytics.injury_report import NBA_STATS, NFL_STATS, projection_label, score_changes


def change_text(value):
    return f'{value:+.2f}' if abs(value)>=.005 else f'{value:+.2g}' if value else '0.00'


def impact_text(context):
    """A compact description shared by the live and saved filter tables."""
    if not context:
        return ''
    pieces=[]
    if context.get('status'):
        status=context['status']
        if context.get('return_by_game'):
            status+=' (return listed by game day)'
        pieces.append(status+' · '+(context.get('share') or context['team']))
    changes=context.get('changes',[])
    if changes:
        values=[change['delta'] for change in changes]
        span=change_text(min(values))
        if change_text(max(values))!=span:
            span+=' to '+change_text(max(values))
        pieces.append(f"{context['label']} {span}")
    if context.get('workload_sample'):
        pieces.append(context['workload_sample'])
    return ' · '.join(pieces)


def effect_details(context):
    for change in context.get('changes',[]):
        names=', '.join(change['absences'])
        shift=change_text(change['delta'])
        if 'before' in change and 'after' in change:
            shift=f"{change['before']:.2f} → {change['after']:.2f} ({shift})"
        yield f"{change['method']} {shift}"+(f" · {names}" if names else '')


HISTORY_NOTE = ("Current regular season before the quote. With and without refer to recorded participation, "
                "regardless of why a player missed a game. Props count only appearances by the selected player. "
                "Each team is compared separately. These differences do not establish cause.")


def history_text(split, *, compact=False):
    a,b=split['playing'],split['missing']
    label=split['label']
    field='stat' if 'stat' in a else label
    def shift(key):
        if key=='win':
            return f"wins {a[key]:.0%} → {b[key]:.0%} ({100*(b[key]-a[key]):+.1f} pp)"
        return f"{label if key=='stat' else key} {a[key]:.1f} → {b[key]:.1f} ({b[key]-a[key]:+.1f})"
    metrics=[shift(field)]
    if not compact and field!='stat':
        metrics.extend(shift(k) for k in ('win','margin','points','total') if k!=field)
    sample=f"with {a['n']} · without {b['n']}"
    if min(a['n'],b['n'])<5:
        sample+=' · small sample'
    return f"{split['team']} · {', '.join(split['names'])} · {sample} · "+' · '.join(metrics)


def line_impact(item):
    splits=item.get('injury_history')
    impact=_projection_impact(item)
    if not splits:
        return impact
    return html.Div([impact,html.Details([
        html.Summary('History · '+history_text(splits[0],compact=True)),
        *[html.Div(history_text(split)) for split in splits],
        html.Small(HISTORY_NOTE),
    ],className='injury-line')])


def _projection_impact(item):
    context=item.get('injury_impact')
    if not context:
        return None
    text=impact_text(context)
    if not context.get('changes'):
        return html.Span(text,className='injury-line injury-line-status')
    return html.Details([
        html.Summary(text),
        html.Small('Change in projected units after the availability adjustment.'),
        *[html.Div(line) for line in effect_details(context)]
    ],className='injury-line')


def stat_rows(item,sport):
    values=item.get('stats',{})
    if sport=='NBA':
        return [(NBA_STATS[key],values.get(key,{})) for key in ('pts','reb','ast')]
    if item.get('position')=='QB':
        fields=('attempts','passing_yards','rushing_yards')
    elif item.get('position') in {'RB','FB'}:
        fields=('carries','rushing_yards','targets','receiving_yards')
    elif item.get('position') in {'WR','TE'}:
        fields=('targets','receptions','receiving_yards','rushing_yards')
    else:
        fields=tuple(NFL_STATS)
    return [(NFL_STATS[key],values[key]) for key in fields if key in values][:3]


def player_card(item, sport='NBA', *, evidence=None, flags=0, exclusions=()):
    status=item['status']
    games=item.get('games')
    rows=[]
    for label,stat in stat_rows(item,sport):
        share=stat.get('share')
        rows.append(html.Div([
            html.Span(label),
            html.Strong(f"{stat['average']:.1f}" if 'average' in stat else '—'),
            html.Span(html.Span(style={'width': f'{100*share:.2f}%'}) if share is not None else None,
                      className='injury-track', **{'aria-hidden':'true'}),
            html.Span(f'{share:.1%}' if share is not None else '—'),
        ],className='injury-stat'))
    sample=[]
    if item.get('position'):
        sample.append(item['position'])
    if games:
        sample.append(f"{games} game{'s' if games!=1 else ''}")
        if games<3:
            sample.append('Small sample')
        if item.get('minutes') is not None:
            sample.append(f"{item['minutes']:.1f} min/game")
        if not rows:
            sample.append('No comparable workload stats')
    else:
        sample.append('No matching appearances in saved team history.')
    if item.get('return_date'):
        sample.append('Reported return '+str(item['return_date'])[:10])
        if item.get('return_by_game'):
            sample.append('Return listed by game day. Verify availability.')
    out=status.casefold() in OUT
    split=None
    if evidence:
        present,absent=evidence['playing'],evidence['not_playing']
        split=html.Div([
            html.Strong('Team scoring with and without this player'),
            html.Div([html.Span(f"With · {present['games']} games"),html.B(f"{present['target_means'][0]:.1f} pts")]),
            html.Div([html.Span(f"Without · {absent['games']} games"),html.B(f"{absent['target_means'][0]:.1f} pts")]),
            html.Small('Weighted historical averages. Other lineup changes can affect this comparison.'),
        ],className='injury-split')
    return html.Article([
        html.Div([html.Strong([html.Span(item['team']),item['player']]),
                  html.Span(status,className='injury-status',**{'data-out':str(out).lower()})],className='injury-name'),
        html.Div(' · '.join(sample),className='injury-sample'),
        html.Div([html.Span('Per game'),html.Span('Team share')],className='injury-labels') if rows else None,
        *rows,
        html.Div(f"{flags} qualifying line{'s' if flags!=1 else ''} for this player",className='injury-flag') if flags else None,
        html.Div('Excluded from rotation by '+', '.join(exclusions),className='injury-flag') if exclusions else None,
        split,
    ],className='injury-card',**{'data-out':str(out).lower()})


def change_table(report, scores):
    if not scores:
        return None
    away,home=report['teams']
    columns=['Method',away+' pts',home+' pts',home+' margin','Total']
    body=[]
    for method,shift in scores.items():
        a,h=shift[away],shift[home]
        body.append(html.Tr([html.Th(method,scope='row'),*[
            html.Td(change_text(n),**{'data-direction':'up' if n>0 else 'down' if n<0 else 'flat'})
            for n in (a,h,h-a,h+a)]]))
    return html.Details([
        html.Summary('Projected score changes by method'),
        html.Div(html.Table([
            html.Thead(html.Tr([html.Th(text,scope='col') for text in columns])),html.Tbody(body)
        ]),className='injury-table',tabIndex=0,role='region',**{'aria-label':'Availability changes in points'}),
        html.P('Changes in points from all supported absences combined. Positive values raise the projection. '
               'Only methods with recorded score adjustments appear here.',className='injury-context')
    ],className='injury-adjustments')


def teammate_changes(report, matches):
    """One row per affected teammate and method, even for multiple lines or providers."""
    selected=None
    if matches is not None:
        selected=set()
        for item in matches:
            target=item.get('target') or item.get('row') or {}
            market=target.get('market_key','').removesuffix('_alternate')
            if market.startswith('player_'):
                for change in (item.get('injury_impact') or {}).get('changes',[]):
                    selected.add((identity_name(target.get('subject','')),market,change['method']))
    groups={}
    for method,effects in report.get('effects',{}).items():
        for effect in effects:
            if 'subject' not in effect:
                continue
            name,market=effect['subject'],effect['market']
            if selected is not None and (identity_name(name),market,method) not in selected:
                continue
            key=(name,method,effect.get('workload'),effect.get('workload_change'),tuple(effect['absences']))
            groups.setdefault(key,{})[market]=effect
    if not groups:
        return None
    rows=[]
    names=sorted({key[0] for key in groups})
    for (name,method,workload,delta,absent),markets in sorted(groups.items(),key=lambda x:x[0][:2]):
        shifts=[]
        for market,effect in markets.items():
            shift=change_text(effect['delta'])
            if 'before' in effect:
                shift=f"{effect['before']:.2f} → {effect['after']:.2f} ({shift})"
            shifts.append(html.Div([html.Span(projection_label(market).capitalize()),html.Strong(shift)]))
        context=', '.join(absent)
        if delta is not None:
            unit='minutes' if workload=='min' else workload
            context=f'{change_text(delta)} {unit}'+(' · '+context if context else '')
        rows.append(html.Div([
            html.Div([html.Strong(name+' · '+method),html.Small(context)]),
            html.Div(shifts,className='injury-shifts'),
        ],className='injury-teammate'))
    preview=', '.join(names[:2])+(f' +{len(names)-2} more' if len(names)>2 else '')
    return html.Details([
        html.Summary('Teammate projections · '+preview),
        html.P(('Qualifying props only. ' if selected is not None else '')+
               'Each row shows the workload change, listed absences and resulting projections. '
               'Multiple absences are estimated together.',className='injury-context'),*rows,
    ],className='injury-adjustments')


def role_checks(report):
    checks=report.get('role_checks',{})
    if not checks:
        return None
    withheld={}
    missing=set()
    for method,check in checks.items():
        missing.update(check['missing'])
        for player,reason in check['withheld'].items():
            withheld.setdefault((player,reason),[]).append(method)
    stamp=max((check['fetched_at'] for check in checks.values() if check.get('fetched_at')),default=None)
    count=len({player for player,_ in withheld})
    return html.Details([
        html.Summary(f"NBA roster check · Props withheld for {count} player{'s' if count!=1 else ''}"
                     + (' · Partial coverage' if missing else '')),
        html.P('ESPN rosters and depth charts checked '+time_text(stamp)+'. '
               'A reserve role can change expected minutes. It does not confirm an absence.') if stamp else None,
        html.P('Unavailable inputs include '+', '.join(sorted(missing))+'.') if missing else None,
        html.Ul([html.Li([html.Strong(player+' · '+', '.join(methods)), ' — '+reason])
                 for (player,reason),methods in sorted(withheld.items())]) if withheld else None,
    ],className='injury-adjustments')


def injury_cards(report, *, expanded=True, matches=None, sport=None):
    if not report and sport=='NCAAF':
        return html.P('Player injury reports are unavailable for college football.',className='ppp-comparison-note')
    if not report:
        return None
    stamp='ESPN · Retrieved '+time_text(report['fetched_at']) if report.get('fetched_at') else ''
    if report.get('message'):
        message=html.P(' '.join([report['message'],stamp]),className='ppp-comparison-note injury-message')
        return html.Div([message,role_checks(report)]) if report.get('role_checks') else message
    players=report['players']
    sport=report.get('sport','NBA')
    season=report['season']
    season_text=f"{season}–{str(season+1)[-2:]}" if sport=='NBA' else str(season)
    scores=score_changes(report)
    flags={}
    adjusted=0
    for item in matches or []:
        impact=item.get('injury_impact') or {}
        if impact.get('player'):
            key=impact['team'],impact['player']
            flags[key]=flags.get(key,0)+1
        adjusted+=bool(impact.get('changes'))
    out=sum(player['status'].casefold() in OUT for player in players)
    other=len(players)-out
    teams=list(dict.fromkeys([*report.get('teams',[]),*(p['team'] for p in players)]))
    evidence=report.get('evidence',{})
    excluded={}
    for method,identities in report.get('exclusions',{}).items():
        for team,name in identities:
            excluded.setdefault((team,name),[]).append(method)

    def card(player):
        key=player['team'],player['player']
        return player_card(player,sport,evidence=evidence.get(player['team'],{}).get(identity_name(player['player'])),
                           flags=flags.get(key,0),exclusions=excluded.get((key[0],identity_name(key[1])),()))

    # Prioritize direct prop flags independently within each team.
    def priority(player):
        return ((player['team'],player['player']) not in flags,
                identity_name(player['player']) not in evidence.get(player['team'],{}),
                (player['team'],identity_name(player['player'])) not in excluded,
                player.get('games',0)<3)
    ordered=sorted(players,key=priority)
    groups={team:[p for p in ordered if p['team']==team] for team in teams}
    featured=[items[0] for items in groups.values() if items]
    quick=matches is not None
    note=None
    if quick:
        direct=sum(flags.values())
        note=html.Div([
            html.Strong(f"{direct} listed-player line{'s' if direct!=1 else ''}"),
            html.Span(f"{adjusted} qualifying line{'s' if adjusted!=1 else ''} with a recorded projection change"),
            html.Span('Check player availability before interpreting a prop.' if direct else
                      'Shares describe past production. Teammates can take on some of that workload.')
        ],className='injury-scan')
    def team_section(team,items):
        count=sum(p['status'].casefold() in OUT for p in items)
        return html.Section([
            html.Div([html.Strong(team),html.Span(f"{count} out · {len(items)} listed")],
                     className='injury-team-heading'),
            card(items[0]) if items else html.P("No players listed.",className='injury-context'),
            html.Details([
                html.Summary(f"More {team} players ({len(items)-1})"),
                *[card(p) for p in items[1:]],
            ],className='injury-more') if len(items)>1 else None,
        ],className='injury-team',**{'aria-label':team+' injury report'})
    return html.Section([
        html.Div([html.Strong('Injury impact'),html.Span(f'{out} listed out',className='injury-count'),
                  html.Span(f'{other} other status'+('es' if other!=1 else '')) if other else None,
                  html.Small(stamp)],className='injury-heading'),
        note,
        role_checks(report),
        html.P('Rotation exclusions appear on the player cards. These methods do not report a separate before-and-after change.',
               className='injury-context') if excluded else None,
        change_table(report,scores),
        *[html.P(text,className='injury-context') for text in report.get('team_notes',[])],
        teammate_changes(report,matches),
        html.Details([
            html.Summary('Key players and team shares' + (' · '+', '.join(p['player'] for p in featured) if not expanded else '')),
            html.Div([team_section(team,items) for team,items in groups.items()],className='injury-grid'),
            html.P(f"{season_text} regular season · Stats through {time_text(report['cutoff'])}. "
                   "Team shares use the same games as the player averages. A dash means incomplete data. "
                   "Uncertain statuses do not establish an absence.",className='injury-context')
        ],open=expanded),
    ],className='injury-report',**{'aria-label':'Injury impact'})


def panel(forecast):
    details = _adjustment(forecast)
    cards = injury_cards(getattr(forecast,'injury_report',None))
    if cards is None:
        return details
    return html.Div([cards, details])


def _adjustment(forecast):
    if forecast is None:return None
    info = getattr(forecast,'availability',None)
    if info is None:info = getattr(forecast,'diagnostics',{}).get('availability')
    if not isinstance(info,dict) or not info:return None
    if info.get('rotation') or info.get('lineup'):
        excluded = set(map(tuple, info.get('excluded', [])))
        from models.Player_Stats.Weighted_Historical_Performance.historical_data import identity_name
        names = [item['player'] for item in info.get('injuries', [])
                 if (item['team'], identity_name(item['player'])) in excluded]
        scenarios = info.get('scenarios', [])
        return html.Details([
            html.Summary('Injury & Lineup Adjustment' if info.get('lineup') else 'Playing-Time Rotation availability'),
            html.P('Confirmed absences excluded: '+', '.join(names)+'.' if names else
                   'Saved rotation scenarios use the pregame roster history.'),
            html.P('Injury report retrieved '+info['fetched_at']+'.') if info.get('fetched_at') else
            html.P('No eligible injury report at the forecast cutoff.'),
            html.Ul([html.Li(f"{scenario['label']} · {scenario['probability']:.1%}") for scenario in scenarios]) if scenarios else None,
            html.P(f"Lineup scenarios available {info['scenarios_at']}.") if scenarios else None,
        ],className='panel availability-adjustment')
    applied = info.get('applied',[])
    rows = []
    for item in applied:
        target = item.get('player') or item.get('team')
        for evidence in item.get('players',[]):
            present, absent = evidence['playing'],evidence['not_playing']
            def averages(group):return ', '.join(f'{label}: {value:.2f}' for label,value in zip(item['targets'],group['target_means']))
            def win(group):return f"; wins {group['win_rate']:.1%}" if 'win_rate' in group else ''
            rows.append(html.Tr([
                html.Td(target),html.Td(evidence['player'].removeprefix('absent:')),
                html.Td(f"{present['games']} games; "+averages(present)+win(present)),
                html.Td(f"{absent['games']} games; "+averages(absent)+win(absent)),
                html.Td(f"{evidence['baseline_absence']:.0%}"),
            ]))
    return html.Details([
        html.Summary('Injury & roster adjustment · '+(f'{len(applied)} supported changes' if applied else 'baseline retained')),
        html.P(' '.join(item['description']+'.' for item in applied) if applied else info.get('reason','No supported change.'),role='status'),
        html.P('Status retrieved '+info['fetched_at']+'. Current availability can be newer than the saved odds; historical statistics keep the original forecast cutoff.') if info.get('fetched_at') else None,
        html.A('Structured status source',href=info['source_url'],target='_blank',rel='noopener noreferrer') if info.get('source_url') else None,
        html.Div(html.Table([
            html.Thead(html.Tr([html.Th(x) for x in ['Forecast','Absent player','When playing','When not playing','Recent absence share']])),
            html.Tbody(rows),
        ],className='mispricing-table'),className='mispricing-table-scroll') if rows else None,
        html.P('These are historical associations, not causal injury valuations. The adjustment controls for opponent, venue, season and time, shrinks small samples, '
               'and compares today’s absence with recent availability to reduce double-counting. It adds estimation uncertainty. '
               'Player workload adjustments are marginal forecasts, not a new jointly conserved team allocation. Historical baseline backtests do not validate this overlay.',className='ppp-comparison-note'),
        html.P('Uncertain statuses left at baseline: '+', '.join(info['uncertain'])) if info.get('uncertain') else None,
        html.Ul([html.Li(item) for item in info.get('skipped',[])]) if info.get('skipped') else None,
    ],className='panel availability-adjustment',open=bool(applied))

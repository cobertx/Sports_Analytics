"""Published ESPN box scores for seasons not yet available from NBA Stats."""
import ast
from datetime import datetime, timedelta
from functools import lru_cache
from io import StringIO
from zoneinfo import ZoneInfo

import pandas as pd

from .data import DataSourceError, normalize
from .historical_links import normalized_name

ARCHIVE='https://github.com/sportsdataverse/sportsdataverse-data/releases/download/'
IDENTITIES='https://raw.githubusercontent.com/swar/nba_api/master/src/nba_api/stats/library/data.py'
IDENTITIES_MIRROR='https://cdn.jsdelivr.net/gh/swar/nba_api@master/src/nba_api/stats/library/data.py'
ESPN_API='https://site.api.espn.com/apis/site/v2/sports/basketball/nba/'
ALIASES={'GS':'GSW','NY':'NYK','NO':'NOP','SA':'SAS','UTAH':'UTA','WSH':'WAS','PHO':'PHX','BRK':'BKN','CHO':'CHA'}
STATS={'minutes':'min','points':'pts','team_score':'pts','rebounds':'reb','total_rebounds':'reb',
       'assists':'ast','steals':'stl','blocks':'blk','turnovers':'tov','fouls':'pf','plus_minus':'plus_minus',
       'field_goals_made':'fgm','field_goals_attempted':'fga','three_point_field_goals_made':'fg3m',
       'three_point_field_goals_attempted':'fg3a','free_throws_made':'ftm','free_throws_attempted':'fta',
       'offensive_rebounds':'oreb','defensive_rebounds':'dreb'}
SHOOTING={
    'fieldGoalsMade-fieldGoalsAttempted':('field_goals_made','field_goals_attempted'),
    'threePointFieldGoalsMade-threePointFieldGoalsAttempted':('three_point_field_goals_made','three_point_field_goals_attempted'),
    'freeThrowsMade-freeThrowsAttempted':('free_throws_made','free_throws_attempted'),
}
BOX_STATS={'minutes':'minutes','points':'points','rebounds':'rebounds','totalRebounds':'total_rebounds',
           'assists':'assists','steals':'steals','blocks':'blocks','turnovers':'turnovers',
           'fouls':'fouls','plusMinus':'plus_minus','offensiveRebounds':'offensive_rebounds',
           'defensiveRebounds':'defensive_rebounds'}


def box_counts(values):
    stats={target:int(values[key]) for key,target in BOX_STATS.items() if key in values}
    for field,(made,attempted) in SHOOTING.items():
        stats[made],stats[attempted]=map(int,values[field].split('-'))
    return stats


def final_box(event, summary, kind):
    competition=event['competitions'][0]
    teams={side['id']:side for side in competition['competitors']}
    header=summary['header']['competitions'][0]
    scores={side['id']:int(side['score']) for side in teams.values()}
    if (len(teams)!=2 or set(side['homeAway'] for side in teams.values())!={'home','away'}
            or len(set(scores.values()))!=2 or header['id']!=event['id']
            or header['status']['type']['name']!='STATUS_FINAL'
            or scores!={side['id']:int(side['score']) for side in header['competitors']}):
        raise ValueError('Final score could not be reconciled.')
    box=summary['boxscore']
    entries=box['players' if kind=='player' else 'teams']
    if sorted(entry['team']['id'] for entry in entries)!=sorted(teams):
        raise ValueError('Expected one complete box per team.')
    rows=[]
    for entry in entries:
        team_id=entry['team']['id']
        side=teams[team_id]
        opponent=next(other for key,other in teams.items() if key!=team_id)
        score,opponent_score=scores[team_id],scores[opponent['id']]
        common=dict(game_id=event['id'],game_date_time=event['date'],team_id=team_id,
            team_abbreviation=side['team']['abbreviation'],team_display_name=side['team']['displayName'],
            opponent_team_abbreviation=opponent['team']['abbreviation'],team_score=str(score),
            opponent_team_score=str(opponent_score),team_winner=str(score>opponent_score).lower())
        if kind=='team':
            values={stat['name']:stat['displayValue'] for stat in entry['statistics']}
            stats=box_counts(values)
            if (2*stats['field_goals_made']+stats['three_point_field_goals_made']+stats['free_throws_made']!=score
                    or not {'offensive_rebounds','defensive_rebounds','turnovers'}<=set(stats)):
                raise ValueError('Incomplete final team box.')
            rows.append(dict(common,team_home_away=side['homeAway'],**stats))
            continue
        table,=entry['statistics']
        published_totals=dict(zip(table['keys'],table['totals'],strict=True))
        totals=box_counts({field:published_totals[field] for field in SHOOTING})
        players=[]
        for player in table['athletes']:
            if player['didNotPlay']:
                continue
            stats=box_counts(dict(zip(table['keys'],player['stats'],strict=True)))
            athlete=player['athlete']
            players.append(dict(common,home_away=side['homeAway'],athlete_id=athlete['id'],
                athlete_display_name=athlete['displayName'],
                athlete_position_abbreviation=athlete.get('position',{}).get('abbreviation'),**stats))
        participants=[player for player in players if player['minutes']>0]
        counts=['field_goals_made','field_goals_attempted','three_point_field_goals_made',
                'three_point_field_goals_attempted','free_throws_made','free_throws_attempted']
        if (len(participants)<5 or len({p['athlete_id'] for p in players})!=len(players)
                or sum(p['points'] for p in participants)!=score
                or any(sum(p[field] for p in participants)!=totals[field] for field in counts)):
            raise ValueError('Incomplete final player box.')
        rows.extend(participants)
    return rows


def recent_final_boxes(query, client, archive):
    """Fill the bulk release delay from ESPN's completed, reconciled boxes."""
    eastern=ZoneInfo('America/New_York')
    today=datetime.now(eastern).date()
    last=pd.to_datetime(archive.game_date_time,utc=True,format='mixed',errors='coerce').max()
    first=max(last.tz_convert(eastern).date(),today-timedelta(days=2)) if pd.notna(last) else today
    known=set(archive.game_id.astype(str))
    season_type=2 if query.season_type=='regular' else 3
    records=[]
    for offset in range((today-first).days+1):
        day=first+timedelta(days=offset)
        try:
            events=client.json(ESPN_API+'scoreboard',params={'dates':day.strftime('%Y%m%d')})['events']
            if not isinstance(events,list):
                continue
        except (DataSourceError,KeyError,TypeError):
            continue
        for event in events:
            try:
                identity=event['id']
                if (identity in known or event['season']['year']!=query.season+1 or event['season']['type']!=season_type
                        or event['status']['type']['name']!='STATUS_FINAL'
                        or any('championship' in note.get('headline','').casefold()
                               for note in event['competitions'][0].get('notes',[]) if season_type==2)):
                    continue
                summary=client.json(ESPN_API+'summary',params={'event':identity})
                records.extend(final_box(event,summary,query.entity_type))
                known.add(identity)
            except (DataSourceError,KeyError,IndexError,TypeError,ValueError):
                continue
    return pd.DataFrame(records)


@lru_cache(maxsize=2)
def identities(text):
    # The registry is Python source, but only literal data is read; never execute it.
    tables={}
    for node in ast.parse(text).body:
        if isinstance(node,ast.Assign) and len(node.targets)==1 and isinstance(node.targets[0],ast.Name):
            name=node.targets[0].id
            if name in {'players','teams'}:tables[name]=ast.literal_eval(node.value)
    exact={};normalized={}
    for row in tables['players']:
        if not isinstance(row[0],int) or not isinstance(row[3],str):raise ValueError('Invalid player identity')
        exact.setdefault(row[3].casefold(),set()).add(str(row[0]))
        normalized.setdefault(normalized_name(row[3]),set()).add(str(row[0]))
    teams={row[1]:str(row[0]) for row in tables['teams'] if isinstance(row[0],int)}
    return exact,normalized,teams


def load(query,client):
    kind=query.entity_type
    url=f'{ARCHIVE}espn_nba_{kind}_boxscores/{kind}_box_{query.season+1}.csv'
    try:
        raw=pd.read_csv(StringIO(client.get(url).text),dtype=str,low_memory=False)
        raw=raw[pd.to_numeric(raw['season'],errors='coerce').eq(query.season+1) &
                pd.to_numeric(raw['season_type'],errors='coerce').eq(2 if query.season_type=='regular' else 3)].copy()
        # Check both reported sides of a final result; live games and DNPs are not appearances.
        teams=raw[['game_id','team_id','team_winner','team_score','opponent_team_score']].drop_duplicates()
        scored=teams[['team_score','opponent_team_score']].apply(pd.to_numeric,errors='coerce')
        winner=teams.team_winner.str.lower().map({'true':True,'false':False})
        teams=teams.assign(valid=scored.notna().all(axis=1) & scored.ge(0).all(axis=1) &
                           scored.mod(1).eq(0).all(axis=1) & scored.team_score.ne(scored.opponent_team_score) &
                           winner.notna() & winner.eq(scored.team_score.gt(scored.opponent_team_score)),winner=winner)
        completed=teams.groupby('game_id').agg(sides=('team_id','nunique'),rows=('team_id','size'),
                                              valid=('valid','all'),winners=('winner','sum'))
        completed=completed[completed.sides.eq(2)&completed.rows.eq(2)&completed.valid&completed.winners.eq(1)].index
        raw=raw[raw.game_id.isin(completed)].copy()
        if kind=='player':
            raw=raw[raw.did_not_play.str.lower().eq('false') & pd.to_numeric(raw.minutes,errors='coerce').gt(0)].copy()
        recent=recent_final_boxes(query,client,raw)
        if not recent.empty:
            raw=pd.concat([raw,recent],ignore_index=True)
        if raw.empty:return normalize(raw,query)
        exact,canonical,team_ids={}, {}, {}
        for registry in (IDENTITIES, IDENTITIES_MIRROR):
            try:
                exact,canonical,team_ids=identities(client.get(registry).text)
                break
            except (DataSourceError,KeyError,TypeError,ValueError,SyntaxError,IndexError):
                continue
        def player_id(row):
            found=exact.get(row['athlete_display_name'].casefold()) or canonical.get(normalized_name(row['athlete_display_name']),set())
            return next(iter(found)) if len(found)==1 else 'espn:'+row['athlete_id']
        team=raw.team_abbreviation.replace(ALIASES)
        opponent=raw.opponent_team_abbreviation.replace(ALIASES)
        home=raw['home_away' if kind=='player' else 'team_home_away']
        frame=pd.DataFrame(dict(game_id='espn:'+raw.game_id,event_date=raw.game_date_time,team=team,opponent=opponent,
            entity_id=raw.apply(player_id,axis=1) if kind=='player' else team.map(team_ids).fillna('espn:'+raw.team_id),
            entity_name=raw.athlete_display_name if kind=='player' else raw.team_display_name,
            position=raw.athlete_position_abbreviation if kind=='player' else None,
            matchup=(opponent+' @ '+team).where(home.eq('home'),team+' @ '+opponent)))
        for original,name in STATS.items():
            if original in raw and not (kind=='player' and original=='team_score'):
                frame[name]=pd.to_numeric(raw[original],errors='coerce')
        for made,attempted,percentage in [('fgm','fga','fg_pct'),('fg3m','fg3a','fg3_pct'),('ftm','fta','ft_pct')]:
            if made in frame and attempted in frame:frame[percentage]=frame[made].div(frame[attempted].where(frame[attempted].ne(0)))
        if kind=='team':frame['plus_minus']=frame.pts-pd.to_numeric(raw.opponent_team_score,errors='coerce')
        frame=normalize(frame,query)
        if frame.event_date.isna().any():
            raise DataSourceError('The ESPN NBA feed is missing completed game dates. Saved results were preserved.')
        frame.attrs['source']='ESPN box scores via SportsDataverse'
        return frame
    except (KeyError,TypeError,ValueError) as exc:
        raise DataSourceError('The ESPN NBA archive returned an unexpected box-score schema.') from exc

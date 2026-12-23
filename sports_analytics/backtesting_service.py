"""Chronological, local-data-only replay of the actual forecasting models.

No source preparation, sportsbook request or synthetic market price is used.
Evaluation targets are final outcomes; they are never passed into a forecast.
"""
from dataclasses import asdict,replace
from copy import copy
from datetime import datetime,timezone
from hashlib import sha256
from importlib import import_module
from functools import lru_cache
import json,math,threading,re,unicodedata
from os import walk
from statistics import NormalDist
from uuid import uuid4
from pathlib import Path
import numpy as np
import pandas as pd
from models.replay import replay_scope,fingerprint,repository_scope

from .data import DataSourceError
from .nba_model_data import NBA_PACE_INPUT_METHODS
from .service import DataService
from .ncaaf_model_data import NcaafModelData
from .display_time import EASTERN
from .research_config import configured,player_config
from .metrics import ROLE_POSITIONS,metric_group
from .backtest_checkpoint import (ACTIVE_STATES,BacktestInterrupted,BacktestJournal,BacktestPaused,
                                  ReplayCheckpoint,job_lock)
from models.Player_Stats.backtest_eligibility import (
    NBA_MINUTES,FOOTBALL_SNAPS,MIN_PASS_ATTEMPTS,MIN_CARRIES,MIN_RECEIVING_OPPORTUNITIES,
    receiving_opportunities,recorded_count,recorded_workload_rows,
)
from models.Player_Stats.Weighted_Historical_Performance.historical_data import model_frame,atomic_json,identity_name
from models.Player_Stats.Weighted_Historical_Performance.markets import NBA,FOOTBALL,stat_spec
from models.Player_Stats.Usage_Opportunity.markets import market_spec

ROOT=Path(__file__).resolve().parents[1]
PREDICTIVE_INTERVAL=.8
PREDICTIVE_Z=NormalDist().inv_cdf((1+PREDICTIVE_INTERVAL)/2)
CALIBRATION_BINS=50
NFL_PLAYER_COHORT='nfl-regular-contributors-v4'
PLAYER_COHORTS={'NBA':'nba-rotation-minutes-v1','NFL':NFL_PLAYER_COHORT,'NCAAF':'ncaaf-regular-contributors-v1'}
NFL_POSITION_ALIASES={
    'QB':ROLE_POSITIONS['passer'],'RB':ROLE_POSITIONS['runner'],
    'TE':{'TE','TIGHTEND'},'WR':ROLE_POSITIONS['receiver']-{'TE','TIGHTEND'},
}
# (workload fields, minimum per team game, maximum players per position).
# Rank opportunities rather than yards, scores or the held-out game's output.
NFL_PRIMARY_USAGE={
    'passing':{'QB':(('attempts',),15,2)},
    'rushing':{'QB':(('carries',),3,1),'RB':(('carries',),5,2)},
    'receiving':{'RB':(('targets',),2,2),'WR':(('targets',),3,3)},
    'scoring':{'QB':(('carries',),3,1),'RB':(('carries','targets'),7,2),
               'WR':(('targets',),3,3),'TE':(('targets',),2,1)},
}
COLLEGE_PRIMARY_USAGE={
    'passing':(('attempts',),MIN_PASS_ATTEMPTS),
    'rushing':(('carries',),MIN_CARRIES),
    'receiving':(('receiving_opportunities',),MIN_RECEIVING_OPPORTUNITIES),
    'scoring':(('carries','receiving_opportunities'),MIN_CARRIES),
}


def football_market_group(market):
    spec=stat_spec('NFL',market or '')
    return ('scoring' if spec.fields==('touchdowns',) else metric_group(spec.fields[0])) if spec else None


def player_backtest_criteria(sport,market):
    if sport=='NBA':
        return f'Only appearances with at least {NBA_MINUTES} recorded minutes are evaluated.'
    group=football_market_group(market)
    if sport=='NFL':
        rules=NFL_PRIMARY_USAGE.get(group,{})
        if not rules:return ''
        criteria=', '.join(f'{position} ≥ {minimum} {" + ".join(fields)}/game (top {maximum})'
                          for position,(fields,minimum,maximum) in rules.items())
        return ('NFL regular contributors only, using recorded positions and averages over up to 3 prior completed team games '
                f'({criteria}). FB/HB count as RB. When snap counts are available, '
                f'at least {FOOTBALL_SNAPS} offensive snaps are required. Eligible zero-stat games remain included.')
    if group not in COLLEGE_PRIMARY_USAGE:return ''
    fields,minimum=COLLEGE_PRIMARY_USAGE[group]
    workload=' + '.join(fields).replace('receiving_opportunities','targets (receptions where targets are unavailable)')
    return (f'College football replay requires at least {minimum} {workload} per game on average over up to '
            f'3 prior completed team games. When snap counts are available, at least {FOOTBALL_SNAPS} offensive snaps are '
            'required. Eligible zero-stat games remain included.')


def player_position_rows(frame,sport,market):
    """Select evaluation appearances by recorded role, never by realized output.

    Leave the training/league inputs intact. A relevant player's zero attempts,
    yards or scores are genuine outcomes and must remain in the evaluation.
    """
    if sport!='NFL':return frame
    spec=stat_spec(sport,market or '')
    if spec is None or 'position' not in frame:return frame.iloc[:0]
    group=football_market_group(market)
    positions=set().union(*(NFL_POSITION_ALIASES[role] for role in NFL_PRIMARY_USAGE.get(group,{})))
    labels=frame.position.astype('string').fillna('')
    relevant=[label for label in labels.unique() if any(
        re.sub(r'\s+','',part) in positions for part in re.split(r'[/,;\-]',label.upper()))]
    return frame[labels.isin(relevant)]


def player_backtest_rows(frame,sport,market,*,history=None,limit=None):
    """Select appearances for scoring using observed participation and prior role."""
    candidates=recorded_workload_rows(player_position_rows(frame,sport,market),sport,prior_workload=True)
    if sport=='NBA' or candidates.empty:return candidates
    return football_contributor_rows(candidates,sport,market,history if history is not None else frame,limit=limit)


def football_contributor_rows(candidates,sport,market,source,*,limit=None):
    """Evaluate football contributors using strictly pregame team-wide usage.

    Absent players contribute zero to a team-game average. Rank against the
    whole saved team, even for a single-player request, before applying limits.
    This is a workload proxy, not a claim to have historical depth charts.
    """
    required={'team','entity_id','game_id','event_date','available_at'}
    nfl=sport=='NFL'
    if not (required|({'position'} if nfl else set()))<=set(source):return candidates.iloc[:0]
    group=football_market_group(market)
    if nfl:
        rules=NFL_PRIMARY_USAGE.get(group,{})
    elif group in COLLEGE_PRIMARY_USAGE:
        fields,minimum=COLLEGE_PRIMARY_USAGE[group]
        rules={None:(fields,minimum,None)}
    else:
        return candidates.iloc[:0]
    columns=set().union(*(fields for fields,_,_ in rules.values()))
    def position(label):
        for part in re.split(r'[/,;\-]',label.upper()):
            compact=re.sub(r'\s+','',part)
            for role,aliases in NFL_POSITION_ALIASES.items():
                if compact in aliases:return role
    usage=source[list(sorted(required))].copy()
    for column in columns:
        usage[column]=(receiving_opportunities(source) if column=='receiving_opportunities' else recorded_count(source,column))
    if nfl:
        labels=source.position.astype('string').fillna('')
        usage['_cohort_position']=labels.map({label:position(label) for label in labels.unique()})
    source=usage
    source['entity_id']=source.entity_id.astype(str)
    keep=np.zeros(len(candidates),dtype=bool)
    targets=candidates.assign(_cohort_row=np.arange(len(candidates)))
    histories={team:rows.sort_values(['event_date','game_id','entity_id']) for team,rows in source.groupby('team',sort=False)}
    found=set()
    # Evaluate newest dates first. A short requested replay should not rank
    # players for every older game in multiple saved seasons.
    for cutoff,date_targets in targets.sort_values('event_date',ascending=False).groupby('event_date',sort=False):
        for team,batch in date_targets.groupby('team',sort=False):
            team_history=histories.get(team)
            if team_history is None:continue
            prior=team_history[team_history.event_date.lt(cutoff)&team_history.available_at.lt(cutoff)]
            games=prior.drop_duplicates('game_id',keep='last').tail(3).game_id
            if games.empty:continue
            recent=prior[prior.game_id.isin(games)]
            if nfl:
                latest=recent.drop_duplicates('entity_id',keep='last').set_index('entity_id')['_cohort_position']
                sizes=recent.groupby('entity_id').size()
            summaries={}
            selected=set()
            for role,(fields,minimum,maximum) in rules.items():
                if fields not in summaries:
                    usage=recent[list(fields)].sum(axis=1,min_count=len(fields) if nfl else 1)
                    totals=usage.groupby(recent.entity_id).sum(min_count=1)/len(games)
                    # CFBD rows record only the categories in which a player
                    # appeared. Unlisted opportunities make no contribution
                    # to the workload estimate over those team games.
                    summaries[fields]=totals[usage.groupby(recent.entity_id).count().eq(sizes)] if nfl else totals
                totals=summaries[fields]
                scores=totals[totals.ge(minimum)]
                if not nfl:
                    selected.update(scores.index)
                    continue
                scores=scores[scores.index.to_series().map(latest).eq(role)]
                # Stable identity tie-breaks keep cohorts reproducible in workers.
                top=scores.rename('usage').rename_axis('entity_id').reset_index().sort_values(
                    ['usage','entity_id'],ascending=[False,True]).head(maximum)
                selected.update(top.entity_id)
            eligible=batch[batch.entity_id.astype(str).isin(selected)]
            keep[eligible._cohort_row.to_numpy()]=True
            found.update(eligible.game_id)
        if limit is not None and len(found)>=limit:break
    return candidates.iloc[np.flatnonzero(keep)]


def current_player_cohort(report):
    context=report['context']
    return (context['group']!='player-stats'
            or context.get('player_cohort')==PLAYER_COHORTS[context['sport']])


def file_revision(path):
    stamp=path.stat()
    return str(path.resolve()),stamp.st_size,stamp.st_mtime_ns,stamp.st_ctime_ns,stamp.st_ino


@lru_cache(maxsize=4)
def implementation_signature(revisions):
    return sha256(b''.join(Path(revision[0]).read_bytes() for revision in revisions)).hexdigest()


def source_revisions(root=ROOT, *, injury_reports=False):
    """Repository inputs only; never enumerate generated forecast/audit trees."""
    sources=[]
    directories = [root/'data/cache', root/'data/modeling']
    if injury_reports:
        availability = root/'data/information_variable/availability'
        directories.append(availability/'archive/nba')
        if (availability/'nba.json').is_file():
            sources.append(availability/'nba.json')
    for directory in directories:
        for folder,children,names in walk(directory):
            children[:]=[name for name in children if name not in {'forecasts','evaluations'}]
            sources.extend(Path(folder)/name for name in names if Path(name).suffix in {'.csv','.sqlite3','.npz','.json'})
    for path in list(sources):
        if path.suffix=='.sqlite3' and Path(str(path)+'-wal').exists():sources.append(Path(str(path)+'-wal'))
    revisions=[]
    for path in sorted(sources):
        try:revisions.append((str(path.relative_to(root)),*file_revision(path)[1:]))
        except FileNotFoundError:pass  # SQLite can checkpoint/remove its WAL between the scan and stat.
    return revisions


@lru_cache(maxsize=16)
def input_csv(revision,dtypes,columns):
    return pd.read_csv(revision[0],dtype=dict(dtypes),usecols=columns)


def read_input_csv(path,dtype,columns=None):
    # Cache parsing, never mutable caller frames. File edits invalidate immediately.
    return input_csv(file_revision(path),tuple(dtype.items()),tuple(columns) if columns else None).copy(deep=True)


def nfl_workload(frame,directory):
    """Attach saved offensive snap counts for unambiguous player/game matches."""
    from .availability_adjustment import club

    keys=['game_id','_club','_name']
    game_ids=frame.game_id.astype(str)
    seasons={game.split('_',1)[0] for game in game_ids}
    parts=[]
    for path in sorted(directory.glob('snap_counts_*.csv')):
        if path.stem.removeprefix('snap_counts_') not in seasons:continue
        try:
            parts.append(read_input_csv(path,{'game_id':str},['game_id','team','player','offense_snaps']))
        except (OSError,ValueError):
            continue
    if not parts:return frame
    snaps=pd.concat(parts,ignore_index=True).dropna(subset=['player','team'])
    snaps['_club']=snaps.team.map(lambda team:club(team,'NFL'))
    snaps['_name']=snaps.player.map(identity_name)
    snaps=snaps[snaps['_name'].ne('')].drop_duplicates(keys,keep=False).set_index(keys)
    names=frame.entity_name.map(identity_name)
    match=pd.MultiIndex.from_arrays([game_ids,frame.team.map(lambda team:club(team,'NFL')),names])
    counts=pd.Series(snaps['offense_snaps'].reindex(match).to_numpy(),index=frame.index).mask(match.duplicated(keep=False))
    return frame.assign(offense_snaps=recorded_count(frame,'offense_snaps').combine_first(counts))


def valid_report_page(sport,group,key):
    return (sport in {'NBA','NFL','NCAAF'} and group in {'game-outcome','player-stats'}
            and (key in ({'ppp','epa','elo'} if group=='game-outcome' else {'whp','uo','oam','pge'})
                 or (sport=='NBA' and group=='game-outcome' and key in NBA_PACE_INPUT_METHODS)
                 or (sport=='NBA' and group=='player-stats' and key in {'ptr','ila'})))


def read_report(path,sport,group,key):
    """Read full JSON archives and older cache wrappers without refitting."""
    try:
        payload=json.loads(path.read_text(encoding='utf-8'))
        if not isinstance(payload,dict):return None
        result=payload.get('result',payload)
        if not isinstance(result,dict) or not isinstance(result.get('context'),dict):return None
        if not all(result['context'].get(k)==v for k,v in [('sport',sport),('group',group),('model',key)]):return None
        if not isinstance(result.get('records'),list):return None
        # Early reports used only the cache filename as their persistent ID.
        run_id=result.get('run_id') or (path.stem if re.fullmatch(r'[0-9a-f]{64}',path.stem) else None)
        if not isinstance(run_id,str) or not re.fullmatch(r'[0-9a-f]{64}',run_id):return None
        return {**result,'run_id':run_id}
    except (ValueError,OSError):return None


@lru_cache(maxsize=256)
def report_summary(path,size,modified,sport,group,key):
    """Cache small summaries by file revision, never full prediction arrays."""
    result=read_report(Path(path),sport,group,key)
    if not result or not result['records']:return None
    try:
        created=pd.Timestamp(completed_timestamp(result))
        if pd.isna(created):return None
        created=(created.tz_localize('UTC') if created.tzinfo is None else created).tz_convert('UTC')
        context=result['context']
        label=context.get('entity_label') or ('All teams' if context.get('entity')=='__all__' else context.get('entity','All teams'))
        if group=='player-stats' and not context.get('entity_label') and isinstance(result['records'][0].get('label'),str):
            label=result['records'][0]['label'].split(' · ')[0]
        return dict(run_id=result['run_id'],created_at=created.isoformat(),
            workspace=context.get('workspace','backtesting'),
            entity=context.get('entity'),team_filter=context.get('team_filter'),
            entity_label=label,
            market=context.get('market'),limit=context.get('limit') or len(result['records']),
            lookback=context.get('lookback'),include_playoffs=context.get('include_playoffs'),line=context.get('line'),
            start=context.get('start'),end=context.get('end'),evaluated=len(result['records']),
            skipped=len(result.get('skipped',[])),attempted=result.get('attempted',len(result['records'])+len(result.get('skipped',[]))))
    except (KeyError,TypeError,ValueError):return None


def completed_timestamp(report):
    return report.get('completed_at') or report.get('created_at')


def default_evaluation_games(sport,entity='__all__'):
    return ({'NBA':1000,'NFL':250,'NCAAF':1000} if entity=='__all__' else
            {'NBA':82,'NFL':34,'NCAAF':24})[sport]


def parse_evaluation_limit(value):
    if isinstance(value,str):
        value=value.strip().lower()
        if value in {'','all'}:return 'all'
        if re.fullmatch(r'\d{1,5}',value):value=int(value)
    if value is None:return 'all'
    if (isinstance(value,bool) or not isinstance(value,(int,float)) or not 1<=value<=10000 or int(value)!=value):
        raise ValueError('Enter All or 1–10,000 whole evaluation games.')
    return int(value)


def evaluation_sample(limit):
    return 'All eligible saved games' if limit=='all' else f'Last {limit:,} eligible games'


def default_lookback(sport,group,key):
    from app.sections.backtesting.backtesting_view import find_model,model_config
    config=model_config(find_model(sport,(group,key)),sport)
    if group=='game-outcome':
        return 'All available (Model Default)','This model has no fixed game-count window; it uses eligible saved history with recency weighting.'
    if key=='whp':
        return f'{config["window"]} (Model Default)','Target window in appearances. Older eligible games also support model priors and calibration.'
    baseline=config.get('baseline',config)
    if key in {'ptr','ila'}:
        return (f'{config["rotation_window"]} / {baseline["role_window"]} / {baseline["efficiency_window"]} (Model Default)',
                'Default rotation / opportunity role / efficiency windows. Enter a whole number to cap all input histories.')
    return (f'{baseline["role_window"]} / {baseline["efficiency_window"]} / {baseline["team_window"]} (Model Default)',
        'Default role / efficiency / team windows. League priors and calibration retain their model settings. Enter a whole number to cap all input histories.')


def parse_lookback(value,sport,group,key):
    if value is None or value=='':return None
    if isinstance(value,str):
        if value=='Model Default':return None
        if value==default_lookback(sport,group,key)[0]:return None
        if re.fullmatch(r'\d+',value.strip()):value=int(value.strip())
    if isinstance(value,bool) or not isinstance(value,int) or not 2<=value<=10000:
        raise ValueError('Training lookback must be 2–10,000 whole games, blank, or the displayed Model Default.')
    return value


def slug(value):
    value=unicodedata.normalize('NFKD',str(value)).encode('ascii','ignore').decode()
    return re.sub(r'[^a-z0-9]+','_',value.lower()).strip('_')[:70] or 'all'


def export_filename(result,target='margin'):
    c=result['context'];created=pd.Timestamp(result['created_at']).strftime('%Y%m%dT%H%M%SZ')
    statistic=target if c['group']=='game-outcome' else c['market']
    return (f'{c["sport"].lower()}_{c["model"]}_{slug(c.get("entity_label",c["entity"]))[:12]}_{slug(statistic)[:12]}'
            f'_backtest{c["limit"]}games_lookback{c.get("lookback") or "model_default"}'
            f'_{"post" if c.get("include_playoffs") else "reg"}'
            f'_{created}_{result.get("run_id","legacy")[:8]}.csv')


def evaluated_records(result,target='margin'):
    records=[dict(r) for r in result['records']];context=result['context']
    if context['group']=='game-outcome':
        for row in records:
            row.update(actual=row['actual_'+target],predicted=row['predicted_'+target],baseline=row['baseline_'+target],
                lower=row['predicted_'+target]-PREDICTIVE_Z*row[target+'_sd'],
                upper=row['predicted_'+target]+PREDICTIVE_Z*row[target+'_sd'],interval_level=PREDICTIVE_INTERVAL)
            if target+'_interval' in row:
                row['lower'],row['upper']=row[target+'_interval']
    else:
        for row in records:
            # Older saved reports did not retain the distribution/80% quantiles.
            row.setdefault('interval_level',context.get('interval_level',.9))
    return records


def _eligible_matchups(frame,entity,lower,upper,now):
    """Rank complete games without constructing a DataFrame per matchup."""
    candidates=frame[frame.event_date.ge(lower)&frame.event_date.lt(upper)&frame.available_at.lt(now)]
    if entity!='__all__':
        candidates=candidates[candidates.game_id.isin(candidates[candidates.team.eq(entity)].game_id)]
    sides=candidates[['game_id','event_date']].assign(home=candidates.is_home.eq(1),away=candidates.is_home.eq(0))
    grouped=sides.groupby('game_id')
    dates=grouped.event_date.agg(['min','max'])
    complete=grouped.size().eq(2)&grouped.home.sum().eq(1)&grouped.away.sum().eq(1)
    dates=dates.loc[complete]
    return candidates,dates.assign(tie=dates.index.map(str)).sort_values(['min','tie'])


def eligible_pairs(frame,entity,lower,upper,now,limit=None):
    """Cap only the team's complete games, keeping both sides in source order."""
    candidates,dates=_eligible_matchups(frame,entity,lower,upper,now)
    ids=dates.index if limit is None else dates.index[-limit:]
    selected=candidates[candidates.game_id.isin(ids)]
    pairs={key:rows for key,rows in selected.groupby('game_id',sort=False)}
    return [pairs[key] for key in ids]


def season_phases(frame,sport,known=None,default=None):
    """Normalize verified source phases; unknown phases are never assumed regular."""
    result=frame.copy()
    aliases={'reg':'regular','regular':'regular','regular season':'regular',
             'post':'postseason','postseason':'postseason','playoffs':'postseason',
             'playoff':'postseason','playin':'postseason','play-in':'postseason',
             'wc':'postseason','div':'postseason','con':'postseason','sb':'postseason',
             'pre':'preseason','preseason':'preseason'}
    phase=pd.Series(index=result.index,dtype='object')
    for column in ['season_type','seasonType','game_type']:
        if column in result:phase=phase.fillna(result[column].astype(str).str.lower().str.strip().map(aliases))
    if known:phase=phase.fillna(result.game_id.astype(str).map(known))
    if default:phase=phase.fillna(default)
    if sport=='NBA':
        # NBA IDs: 002 regular season, 004 playoffs, 005 play-in.
        ids=result.game_id.astype(str).str.fullmatch(r'00[245]\d{7}')
        inferred=result.game_id.astype(str).str[:3].map({'002':'regular','004':'postseason','005':'postseason'})
        phase=phase.fillna(inferred.where(ids))
    result['season_type']=phase.fillna('unknown')
    return result


def estimation_history(frame,cutoff,lookback=None,*,entity='team',paired=False):
    """Strict pre-game availability, then at most N appearances per identity.

    Paired models keep a game only when both sides survive their own window.
    This can leave fewer than N appearances; it never imports an older opponent
    row just to complete a pair. Calibration uses this same bounded input pool.
    """
    result=frame[frame.event_date.lt(cutoff)&frame.available_at.lt(cutoff)].sort_values(['event_date','game_id'])
    return bound_history(result,lookback,entity,paired)


def bound_history(result,lookback,entity,paired):
    if lookback is not None:result=result.groupby(entity,sort=False,dropna=False).tail(lookback)
    if paired:result=result[result.groupby('game_id').game_id.transform('size').eq(2)]
    return result.copy()


class ReplayHistory:
    """Index immutable input rows in the same order as estimation_history."""
    def __init__(self,frame):
        self.rows=frame.sort_values(['event_date','game_id'])
        self.events=pd.DatetimeIndex(self.rows.event_date)
        self.available=pd.DatetimeIndex(self.rows.available_at)
        self.pair_codes=None

    def before(self,cutoff,lookback,*,entity='team',paired=False):
        end=self.events.searchsorted(cutoff,side='left')
        rows=self.rows.iloc[:end]
        eligible=self.available[:end]<cutoff
        if paired and lookback is None:
            # Factorize once, but count only published sides at this cutoff.
            # Code zero is a missing game ID, excluded by groupby as well.
            if self.pair_codes is None:
                self.pair_codes=pd.factorize(self.rows.game_id,sort=False)[0]+1
            codes=self.pair_codes[:end]
            counts=np.bincount(codes[eligible],minlength=len(self.rows)+1)
            counts[0]=0
            eligible &= counts[codes]==2
            return rows.copy() if eligible.all() else rows.iloc[eligible]
        if not eligible.all():rows=rows.iloc[eligible]
        return bound_history(rows,lookback,entity,paired)


def _bounded_player_loader(load,phases,lookback,include_playoffs):
    """Index a single repository snapshot, then apply each pregame cutoff."""
    allowed=['regular','postseason'] if include_playoffs else ['regular']
    prepared=None

    def prepare(rows,sport):
        rows=season_phases(model_frame(rows),sport,phases)
        return ReplayHistory(rows[rows.season_type.isin(allowed)])

    def bounded_load(sport,start,teams):
        nonlocal prepared
        # Only repositories that declare the same seasonal scope as the raw
        # input cache can reuse an index. Custom loaders can vary by kickoff.
        scope=(repository_scope(sport,start,teams)
               if getattr(load,'repository_scope',None) is repository_scope else None)
        if scope is None or prepared is None or prepared[0]!=scope:
            players,clubs=load(sport,start,teams)
            prepared=scope,prepare(players,sport),prepare(clubs,sport)
        _,players,clubs=prepared
        cutoff=pd.Timestamp(start)-pd.Timedelta(microseconds=1)
        return (players.before(cutoff,lookback,entity='entity_id'),
                clubs.before(cutoff,lookback,entity='team'))

    return bounded_load


def evaluation_bounds(start,end,now):
    def parsed(value):
        result=pd.Timestamp(value)
        if pd.isna(result):raise ValueError('Choose valid evaluation dates.')
        return (result.tz_localize(EASTERN) if result.tzinfo is None else result).tz_convert('UTC')
    lower=parsed(start) if start else pd.Timestamp('1900-01-01',tz='UTC')
    upper=parsed(end)+pd.Timedelta(days=1) if end else now
    if lower>=upper:raise ValueError('Evaluation start must be on or before evaluation end.')
    return lower,upper


def game_model(sport,key):
    source={('NBA','ppp'):('PPP.NBA_PPP','NBAPPPModel'),('NFL','ppp'):('PPP.PPP','PPPModel'),
        ('NCAAF','ppp'):('PPP.NCAAF_PPP','NCAAFPPPModel'),('NBA','epa'):('EPA.NBA_EPA','NBAEPAModel'),
        ('NFL','epa'):('EPA.EPA','EPAModel'),('NCAAF','epa'):('EPA.NCAAF_EPA','NCAAFEPAModel'),
        ('NBA','elo'):('ELO.ELO','ELOModel'),('NFL','elo'):('ELO.ELO','ELOModel'),
        ('NCAAF','elo'):('ELO.NCAAF_ELO','NCAAFELOModel'),
        ('NBA','pace'):('Pace_Possession.NBA_PACE','NBAPaceModel'),
        ('NBA','aode'):('Adjusted_Offensive_Defensive_Efficiency.NBA_AODE','NBAAdjustedEfficiencyModel'),
        ('NBA','ff'):('Four_Factors.NBA_FF','NBAFourFactorsModel')}
    module,name=source[sport,key];module=import_module('models.Game_Outcome.'+module)
    return getattr(module,name)(module.ELOConfig.nba()) if sport=='NBA' and key=='elo' else getattr(module,name)()


def calibration_bins(probabilities,outcomes):
    """Group settled forecasts by predicted probability, including exact 0 and 1."""
    p=np.asarray(probabilities,dtype=float);y=np.asarray(outcomes,dtype=float)
    return [dict(predicted=float(p[mask].mean()),observed=float(y[mask].mean()),n=int(mask.sum()),
                 lower=i/CALIBRATION_BINS,upper=(i+1)/CALIBRATION_BINS)
            for i in range(CALIBRATION_BINS)
            for mask in [(p>=i/CALIBRATION_BINS)&(p<((i+1)/CALIBRATION_BINS) if i<CALIBRATION_BINS-1 else p<=1)] if mask.any()]


def diagnostics(records,tolerance):
    """One point forecast per evaluated game/target, not per alternate line."""
    if not records:return {}
    error=np.array([r['predicted']-r['actual'] for r in records],float)
    result=dict(samples=len(error),mae=float(np.abs(error).mean()),rmse=float(np.sqrt(np.mean(error**2))),
        bias=float(error.mean()),error_variance=float(error.var(ddof=1)) if len(error)>1 else None,
        error_sd=float(error.std(ddof=1)) if len(error)>1 else None,
        within_tolerance=float(np.mean(np.abs(error)<=tolerance)),tolerance=tolerance)
    baseline=[abs(r['baseline']-r['actual']) for r in records if r.get('baseline') is not None]
    result['baseline_mae']=float(np.mean(baseline)) if baseline else None
    covered=[r['lower']<=r['actual']<=r['upper'] for r in records if r.get('lower') is not None and r.get('upper') is not None]
    result['interval_coverage']=float(np.mean(covered)) if covered else None
    level=records[0].get('interval_level',PREDICTIVE_INTERVAL)
    result[f'coverage_{round(100*level)}']=result['interval_coverage']
    settled=[r for r in records if r.get('probability') is not None and r.get('event_actual') is not None]
    result['probability_samples']=len(settled)
    result['pushes']=sum(r.get('push',False) for r in records)
    if settled:
        p=np.array([r['probability'] for r in settled]);y=np.array([r['event_actual'] for r in settled])
        result.update(accuracy=float(np.mean((p>=.5)==y)),brier=float(np.mean((p-y)**2)),
            log_loss=float(-np.mean(y*np.log(p.clip(1e-12,1-1e-12))+(1-y)*np.log1p(-p.clip(1e-12,1-1e-12)))),
            reliability=calibration_bins(p,y))
    return result


def player_quantile(forecast,q):
    if hasattr(forecast,'quantile'):return float(forecast.quantile(q))
    # Invert the model's actual integer CDF, including count/empirical WHP.
    sd=math.sqrt(forecast.variance)
    lo=int(math.floor(forecast.mean-12*sd-20));hi=int(math.ceil(forecast.mean+12*sd+20))
    if forecast.nonnegative:lo=0
    while lo<hi:
        mid=(lo+hi)//2;price=forecast.market(mid,'Under')
        if price.win+price.push>=q:hi=mid
        else:lo=mid+1
    return float(lo)


class BacktestingService:
    def __init__(self,root=None,data=None,now=None,*,isolated=False,publish_latest=True,history_updater=None):
        self.root=Path(root or ROOT/'data/backtesting')
        self.data=data or DataService()
        self.now=now or (lambda:pd.Timestamp.now(tz='UTC'))
        self._jobs={};self._jobs_lock=threading.RLock()
        self._workers=set()
        self._journal=BacktestJournal(self.root)
        self._frozen_root=None
        self._frozen_revisions=None
        self._report_lock=threading.Lock()
        self._publish_latest=publish_latest
        self.history_updater=history_updater
        self._processes=None
        if isolated:
            from .backtest_process import BacktestProcesses
            self._processes=BacktestProcesses()
        if publish_latest:
            for job in self._journal.active():
                if job['state']=='running':self._launch(job)

    def _remember_report(self,cache):
        if self._publish_latest:
            # Dashboard workers send completed reports to the parent; only the
            # parent writes this shared marker, including on Windows.
            with self._report_lock:atomic_json(cache.parent/'last_run.json',dict(report=cache.name))

    def start(self,*,display_label=None,force=False,**parameters):
        """Run independently of other jobs and the HTTP request thread."""
        if parameters.get('limit') is not None:
            parameters['limit']=parse_evaluation_limit(parameters['limit'])
        job_id=uuid4().hex
        # Equivalent active reruns share a worker. The job ID gives each finished rerun a separate report.
        signature=sha256(json.dumps({**parameters,'force':True} if force else parameters,sort_keys=True).encode()).hexdigest()
        if force:parameters['rerun_id']=job_id
        label=display_label or ('All teams' if parameters.get('entity','__all__')=='__all__' else str(parameters['entity']))
        job_id=self._journal.create(job_id,signature,parameters,label,self.now().isoformat())
        job=self._journal.read(job_id)
        if job and job['state']=='running':self._launch(job)
        return job_id

    def _launch(self, request):
        job_id=request['id']
        with self._jobs_lock:
            if job_id in self._workers:return
            completed=[k for k,v in self._jobs.items() if v['state'] not in ACTIVE_STATES]
            for old in completed[:-31]:self._jobs.pop(old,None)
            self._jobs[job_id]=dict(request)
            self._workers.add(job_id)

        def progress(done,total,message):
            with self._jobs_lock:
                job=self._jobs[job_id]
                if done>=job['completed']:
                    job.update(completed=done,total=total,percent=min(99,int(100*done/total)) if total else 0)
                if job['state']=='running':job['message']=message

        def work():
            try:
                directory=self._journal.job_dir(job_id)
                with job_lock(directory/'controller.lock') as owned:
                    if not owned:return
                    current=self._journal.read(job_id)
                    if current['state']!='running':return
                    parameters=dict(current['parameters'])
                    if self.history_updater is not None and not (directory/'inputs').exists():
                        progress(0,0,'Checking for newly published historical results')
                        failed=self.history_updater.refresh_for_analysis(parameters['sport'])
                        if failed:
                            with self._jobs_lock:
                                self._jobs[job_id]['history_notice']='Source refresh needs attention: '+', '.join(failed)
                    if parameters.get('sport')=='NBA' and parameters.get('group')=='game-outcome':
                        parameters.setdefault('prepare_history',True)
                    as_of=pd.Timestamp(current['as_of'])
                    if self.history_updater is not None and not (directory/'inputs').exists():
                        as_of=self.now()
                        self._journal.set_as_of(job_id,as_of.isoformat())
                    if self._processes is None:
                        replay=copy(self)
                        replay.now=lambda:as_of
                        with self._journal.connect() as db:
                            result=replay.run(**parameters,progress=progress,
                                              _checkpoint=ReplayCheckpoint(db,job_id))
                    else:
                        result=self._processes.run(self.root,self.data,as_of,parameters,progress,job_id=job_id)
                        context=result['context']
                        self._remember_report(self.root/context['sport'].lower()/context['group']/context['model']/(result['run_id']+'.json'))
                    with self._jobs_lock:
                        job=self._jobs[job_id]
                        reused=job['message']=='Loaded saved results'
                        message='Completed'+(' · '+job['history_notice'] if job.get('history_notice') else '')
                    self._journal.finish(job_id,'completed',message,run_id=result.get('run_id'),reused=reused)
                    from .backtest_inputs import release_inputs
                    release_inputs(directory)
                    with self._jobs_lock:
                        job.update(state='completed',percent=100,result=result,reused=reused,message=message)
            except BacktestPaused:
                pass
            except BacktestInterrupted:
                from .backtest_process import shutting_down
                if not shutting_down():
                    self._journal.set_state(job_id,'running','paused','Worker stopped. Resume from the saved checkpoint.')
            except Exception as exc:
                self._journal.finish(job_id,'failed',str(exc))
                with self._jobs_lock:self._jobs[job_id].update(state='failed',message=str(exc))
            finally:
                with self._jobs_lock:
                    self._workers.discard(job_id)
                    if self._jobs.get(job_id,{}).get('state') in ACTIVE_STATES:self._jobs.pop(job_id,None)
        threading.Thread(target=work,name='backtest-'+job_id[:8],daemon=True).start()

    def pause(self, job_id):
        if not self._journal.path.exists():return False
        with self._jobs_lock:
            if not self._journal.set_state(job_id,'running','paused','Paused. Resume from this checkpoint.'):return False
            if job_id in self._workers:
                self._jobs[job_id].update(state='pausing',message='Pausing after the current replay step.')
            return True

    def resume(self, job_id):
        if not self._journal.path.exists():return False
        with self._jobs_lock:
            if job_id in self._workers:return False
            if not self._journal.set_state(job_id,'paused','running','Resuming saved backtest'):return False
            self._launch(self._journal.read(job_id))
            return True

    def progress(self,job_id):
        with self._jobs_lock:
            if job_id in self._jobs:return dict(self._jobs[job_id])
        job=self._journal.read(job_id)
        if job and job['state']=='completed':
            params=job['parameters']
            result=self.saved(params['sport'],params['group'],params['key'],job['run_id'])
            if result is None:
                job.update(state='failed',message='The completed backtest report is unavailable.')
            else:job['result']=result
        return job

    def active_jobs(self):
        """Small independent snapshots for the global monitor, without reports."""
        with self._jobs_lock:
            jobs={job['id']:job for job in self._journal.active()}
            jobs.update(self._jobs)
            return [dict(id=job_id,state=job['state'],percent=job['percent'],completed=job['completed'],
                total=job['total'],message=job['message'],display_label=job['display_label'],
                parameters=dict(job['parameters'])) for job_id,job in jobs.items() if job['state'] in ACTIVE_STATES]

    def active_job_for_page(self,context):
        for job in reversed(self._journal.active()):
            params=job['parameters']
            if ((params.get('sport'),params.get('group'),params.get('key'),params.get('workspace','backtesting'))
                    ==(context['sport'],context['group'],context['model'],context.get('workspace','backtesting'))):
                return job['id']
        return None

    def available_games(self,sport,group,key,entity,market=None,start=None,end=None,include_playoffs=False,team_filter=None,*,coverage=False):
        lower,upper=evaluation_bounds(start,end,self.now())
        frame=(self.game_inputs(sport,'ppp' if sport=='NBA' else key)[0] if group=='game-outcome' else self.player_inputs(sport))
        frame=season_phases(frame,sport)
        frame=frame[frame.season_type.isin(['regular','postseason'] if include_playoffs else ['regular'])]
        if group=='game-outcome':
            _,dates=_eligible_matchups(frame,team_filter or entity,lower,upper,self.now())
            return (dict(games=len(dates),through=dates['max'].iloc[-1].isoformat() if len(dates) else None)
                    if coverage else len(dates))
        spec=stat_spec(sport,market or '')
        if spec is None or not set(spec.fields)<=set(frame):return dict(games=0,through=None) if coverage else 0
        selected=frame if entity=='__all__' else frame[frame.entity_id.eq(str(entity))]
        if team_filter:selected=selected[selected.team.eq(team_filter)]
        complete=selected[list(spec.fields)].apply(pd.to_numeric,errors='coerce').notna().all(axis=1)
        eligible=selected[complete&selected.event_date.ge(lower)&selected.event_date.lt(upper)]
        eligible=self._player_evaluation_rows(eligible,sport,market,frame)
        count=int(eligible.game_id.nunique()) if entity=='__all__' else len(eligible)
        return dict(games=count,through=eligible.event_date.max().isoformat() if count else None) if coverage else count

    def _player_evaluation_rows(self,candidates,sport,market,history,limit=None):
        if sport=='NFL' and not candidates.empty:
            candidates=nfl_workload(candidates,self.input_root/'data/modeling/nfl/raw')
        return player_backtest_rows(candidates,sport,market,history=history,limit=limit)

    @property
    def input_root(self):
        return self._frozen_root or ROOT

    def game_inputs(self,sport,key):
        directory=self.input_root/'data/modeling'/sport.lower()
        dataset=None
        if sport=='NBA' and key=='epa':directory=directory/'epa'
        if sport=='NBA' and key in NBA_PACE_INPUT_METHODS:directory=directory/'pace'
        paths=sorted(directory.glob('team_games_*.csv'),key=lambda p:p.stat().st_mtime_ns)
        if not paths:raise DataSourceError(f'No saved {sport} {key.upper()} team history. Load historical data or prepare this model’s inputs first.')
        frames=[]
        for path in paths:
            phase=next((p for p in ['regular','postseason'] if path.stem.endswith('_'+p)),None)
            frames.append(season_phases(read_input_csv(path,{'game_id':str}),sport,default=phase))
        frame=pd.concat(frames,ignore_index=True)
        frame=season_phases(frame,sport,self.phase_map(sport))
        frame=frame.drop_duplicates(['game_id','team'],keep='last')
        for c in ['event_date','available_at']:frame[c]=pd.to_datetime(frame[c],utc=True,errors='coerce',format='mixed')
        if sport=='NBA' and key=='epa':
            from models.Game_Outcome.EPA.nba_epa_training import NBAEPADataset
            ids=[];xx=[];xy=[]
            for path in sorted(directory.glob('state_statistics_*.npz')):
                with np.load(path,allow_pickle=False) as state:
                    ids.extend(state['game_ids'].astype(str).tolist());xx.extend(state['xx']);xy.extend(state['xy'])
            if not ids or len(ids)!=len(set(ids)):raise DataSourceError('NBA EPA needs unique saved possession state statistics. Prepare NBA EPA inputs.')
            dataset=NBAEPADataset(frame,ids,np.asarray(xx),np.asarray(xy),{})
        return frame,dataset

    def _player_source_frames(self,sport,columns=None):
        paths=[]
        if sport=='NCAAF':
            paths=sorted((self.input_root/'data/modeling/ncaaf').glob('player_games_*.csv'),key=lambda p:p.stat().st_mtime_ns)
        else:
            with self.data.connect() as db:
                saved=db.execute('SELECT key, query FROM datasets ORDER BY fetched_at, rowid').fetchall()
            for key,raw in saved:
                query=json.loads(raw)
                if query.get('sport')==sport and query.get('entity_type')=='player':
                    cached=self.data.cached(key)
                    if cached is not None:
                        yield cached.frame if columns else season_phases(cached.frame,sport,default=query.get('season_type'))
        imported=self.input_root/'data/modeling/player_stats/whp/imports'/f'{sport.lower()}.csv'
        if imported.exists():paths.append(imported)
        for path in paths:
            try:
                yield read_input_csv(path,{'entity_id':str,'game_id':str},columns)
            except (OSError,ValueError):
                if columns is None:raise

    def saved_player_metadata(self,sport,game_ids):
        """Read identity and position from local box scores for legacy reports."""
        columns=['game_id','entity_name','team','entity_id','position']
        rows=[frame.loc[frame.game_id.astype(str).isin(game_ids),columns]
              for frame in self._player_source_frames(sport,columns) if set(columns)<=set(frame)]
        return pd.concat(rows,ignore_index=True) if rows else pd.DataFrame(columns=columns)

    def player_inputs(self,sport):
        frames=list(self._player_source_frames(sport))
        if not frames:raise DataSourceError(f'No saved {sport} player history. Load a player in Historical Data or prepare player inputs first.')
        frame=pd.concat(frames,ignore_index=True)
        # Recover dates from the saved NFL schedule, as the forecast repository does.
        schedule=self.input_root/'data/modeling/nfl/raw/games.csv'
        if sport=='NFL' and schedule.exists():
            dates=read_input_csv(schedule,{'game_id':str},['game_id','gameday']).drop_duplicates('game_id').set_index('game_id').gameday
            frame['event_date']=pd.to_datetime(frame.event_date,utc=True,errors='coerce',format='mixed').fillna(
                pd.to_datetime(frame.game_id.astype(str).map(dates),utc=True,errors='coerce'))
        frame=model_frame(frame)
        frame=season_phases(frame,sport,self.phase_map(sport))
        frame['entity_id']=frame.entity_id.astype(str);frame['game_id']=frame.game_id.astype(str)
        frame=frame.drop_duplicates(['entity_id','game_id'],keep='last')
        return frame[frame.available_at.lt(self.now())&frame.event_date.lt(self.now())].sort_values(['event_date','game_id'])

    def phase_map(self,sport):
        """Recover phase metadata for older prepared files without downloading."""
        directory=self.input_root/'data/modeling'/sport.lower()
        paths=list(directory.glob('team_games_*.csv'))
        if sport=='NFL' and (directory/'raw/games.csv').exists():paths.append(directory/'raw/games.csv')
        if sport=='NCAAF':paths.extend((directory/'raw').glob('games_*.json'))
        revision=tuple(file_revision(path) for path in paths)
        return dict(self._phase_map(sport,revision))

    @lru_cache(maxsize=8)
    def _phase_map(self,sport,revision):
        known={};directory=self.input_root/'data/modeling'/sport.lower()
        for path in directory.glob('team_games_*.csv'):
            data=read_input_csv(path,{'game_id':str})
            phase=next((p for p in ['regular','postseason'] if path.stem.endswith('_'+p)),None)
            data=season_phases(data,sport,default=phase)
            known.update(data[data.season_type.ne('unknown')].set_index('game_id').season_type.to_dict())
        if sport=='NFL' and (directory/'raw/games.csv').exists():
            data=season_phases(read_input_csv(directory/'raw/games.csv',{'game_id':str}),sport)
            known.update(data[data.season_type.ne('unknown')].set_index('game_id').season_type.to_dict())
        if sport=='NCAAF':
            for path in (directory/'raw').glob('games_*.json'):
                raw=json.loads(path.read_text(encoding='utf-8'))
                if isinstance(raw,list):
                    for game in raw:
                        phase=game.get('seasonType')
                        if phase in {'regular','postseason'}:known[str(game['id'])]=phase
        return known

    def options(self,sport,group,key,player=None):
        if group=='game-outcome':
            frame,_=self.game_inputs(sport,'ppp' if sport=='NBA' and key in NBA_PACE_INPUT_METHODS else key)
            return [dict(label='All teams',value='__all__'),*[dict(label=t,value=t) for t in sorted(frame.team.unique())]],[],None
        frame=self.player_inputs(sport)
        latest=frame.drop_duplicates('entity_id',keep='last').sort_values('entity_name')
        options=[dict(label=f'{r.entity_name} · {r.team}',value=r.entity_id) for r in latest.itertuples()]
        selected=(frame if player=='__all__' else frame[frame.entity_id.eq(str(player or (options[0]['value'] if options else '')))])
        markets=[]
        for market,spec in (NBA if sport=='NBA' else FOOTBALL).items():
            if key!='whp' and market_spec(sport,market) is None:continue
            relevant=player_position_rows(selected,sport,market)
            if set(spec.fields)<=set(relevant) and relevant[list(spec.fields)].notna().all(axis=1).any():
                name=market.removeprefix('player_').replace('_',' ').title()
                markets.append(dict(label=name,value=market))
        return options,markets,frame

    def player_service(self,key):
        module,name={'uo':('Usage_Opportunity','UsageOpportunityMarketService'),
                     'oam':('Opponent_Adjusted_Matchup','OpponentAdjustedMarketService'),
                     'pge':('Pace_Game_Environment','PaceGameEnvironmentMarketService'),
                     'ptr':('Playing_Time_Rotation','PlayingTimeRotationMarketService'),
                     'ila':('Injury_Lineup_Adjusted','InjuryLineupMarketService')}[key]
        service_class=getattr(import_module('models.Player_Stats.'+module+'.prediction_service'),name)
        if key in {'ptr','ila'}:
            from models.Player_Stats.Usage_Opportunity.historical_data import UsageHistoryRepository
            service=service_class(repository=UsageHistoryRepository(data=self.data))
        else:
            service=service_class()
        if self._frozen_root is not None:
            data=self._frozen_role_data if key in {'uo','oam','pge'} else self.data
            repository=service.repository
            repository.data=repository.players.data=data
            modeling=self.input_root/'data/modeling'
            repository.players.root=modeling/'player_stats/whp'
            repository.players.college_directory=modeling/'ncaaf'
            repository.players.schedule_path=modeling/'nfl/raw/games.csv'
            if key=='pge':repository.pbp_root=modeling/'nfl/raw'
            if key=='ila':
                from .availability import AvailabilityStore
                service.availability=AvailabilityStore(self.input_root/'data/information_variable/availability')
                service.lineup_directory=modeling/'player_stats/injury_lineup_adjusted/lineups'
        service.repository.root=self.root/'model_cache'/key
        return service

    def _frozen_replay(self, checkpoint, sport, group, key):
        from .backtest_inputs import pin_inputs
        directory=self._journal.job_dir(checkpoint.job_id)
        role_data=DataService() if group=='player-stats' and key in {'uo','oam','pge'} else self.data
        revisions=(source_revisions(injury_reports=key=='ila')
                   if group=='player-stats' and key!='whp' and not (directory/'inputs').exists() else [])
        root=pin_inputs(directory,ROOT,self.data.path.resolve(),role_data.path.resolve(),sport,group,key,
                        revisions,checkpoint.check_running)
        manifest=json.loads((root/'sources.json').read_text(encoding='utf-8'))
        replay=copy(self)
        replay._frozen_root=root
        replay._frozen_revisions=manifest['revisions']
        if group=='player-stats':
            replay.data=DataService(root/'primary.sqlite3')
            replay._frozen_role_data=DataService(root/'roles.sqlite3') if manifest['separate_role_cache'] else replay.data
        return replay

    def saved(self,sport,group,key,run_id):
        """Restore one page's report by its opaque ID, including after restart."""
        if (not valid_report_page(sport,group,key)
                or not isinstance(run_id,str) or not re.fullmatch(r'[0-9a-f]{64}',run_id)):
            return None
        directory=self.root/sport.lower()/group/key
        result=read_report(directory/(run_id+'.json'),sport,group,key)
        if result and result['run_id']==run_id:return result
        # The report archive is independently usable if its cache was removed.
        for path in (directory/'runs').glob('*/report.json'):
            try:
                stat=path.stat()
                summary=report_summary(str(path),stat.st_size,stat.st_mtime_ns,sport,group,key)
            except OSError:continue
            if summary and summary['run_id']==run_id:return read_report(path,sport,group,key)
        return None

    def history(self,sport,group,key):
        """Newest-first completed simulations for exactly one sport and method."""
        if not valid_report_page(sport,group,key):return []
        directory=self.root/sport.lower()/group/key
        paths=[p for p in sorted(directory.glob('*.json')) if re.fullmatch(r'[0-9a-f]{64}',p.stem)]
        paths.extend(sorted((directory/'runs').glob('*/report.json')))
        reports={}
        for path in paths:
            try:
                stat=path.stat()
                summary=report_summary(str(path),stat.st_size,stat.st_mtime_ns,sport,group,key)
            except OSError:continue
            if summary:reports.setdefault(summary['run_id'],dict(summary))
        return sorted(reports.values(),key=lambda r:(r['created_at'],r['run_id']),reverse=True)

    def ensure_exports(self,result):
        """Materialize CSVs and an independent report for current/legacy runs."""
        context=result['context'];sport,group,key=(context[k] for k in ['sport','group','model'])
        run_id=result.get('run_id')
        if not valid_report_page(sport,group,key) or not isinstance(run_id,str) or not re.fullmatch(r'[0-9a-f]{64}',run_id):
            raise ValueError('Choose a saved simulation with a valid report ID.')
        directory=self.root/sport.lower()/group/key/'runs'/(slug(context.get('entity_label',context.get('entity','all')))[:8]+'_'+run_id[:8])
        result['saved_directory']=str(directory.relative_to(self.root))
        from .nfl_model_data import atomic_text
        for target in (['margin','total'] if group=='game-outcome' else ['player']):
            path=directory/export_filename(result,target)
            if not path.exists():atomic_text(path,pd.DataFrame(evaluated_records(result,target)).to_csv(index=False))
        if not (directory/'report.json').exists():atomic_json(directory/'report.json',result)
        return directory

    def latest(self,sport,group,key):
        if not valid_report_page(sport,group,key):return None
        directory=self.root/sport.lower()/group/key
        paths=sorted(directory.glob('*.json'),key=lambda p:p.stat().st_mtime_ns,reverse=True)
        marker=directory/'last_run.json'
        if marker.exists():
            try:
                with self._jobs_lock:name=json.loads(marker.read_text(encoding='utf-8'))['report']
                if len(name)==69 and name.endswith('.json') and all(c in '0123456789abcdef' for c in name[:-5]):
                    paths.insert(0,directory/name)
            except (ValueError,KeyError,OSError,TypeError):pass
        for path in paths:
            result=read_report(path,sport,group,key)
            if result:return result
        history=self.history(sport,group,key)
        if history:return self.saved(sport,group,key,history[0]['run_id'])
        return None

    def run(self,sport,group,key,entity='__all__',market=None,start=None,end=None,limit=None,tolerance=5,line=None,
            include_playoffs=False,lookback=None,progress=None,config_overrides=None,team_filter=None,workspace='backtesting',prepare_history=False,
            _checkpoint=None,rerun_id=None):
        if sport not in {'NBA','NFL','NCAAF'} or group not in {'game-outcome','player-stats'}:raise ValueError('Choose a valid sport and model.')
        if workspace not in {'backtesting','research'}:raise ValueError('Choose a valid backtesting workspace.')
        if team_filter is not None and not isinstance(team_filter,str):raise ValueError('Choose one saved team or all teams.')
        if group=='game-outcome':
            market=None;line=None
            if team_filter:entity=team_filter;team_filter=None
        limit=default_evaluation_games(sport,entity) if limit is None else parse_evaluation_limit(limit)
        cap=None if limit=='all' else limit
        lookback=parse_lookback(lookback,sport,group,key)
        if not isinstance(include_playoffs,bool):raise ValueError('Choose whether to include playoffs.')
        if not isinstance(tolerance,(int,float)) or not math.isfinite(tolerance) or tolerance<0:raise ValueError('Tolerance must be a finite nonnegative number.')
        if line is not None and (not isinstance(line,(int,float)) or not math.isfinite(line)):raise ValueError('Reference line must be a finite number.')
        lower,upper=evaluation_bounds(start,end,self.now())
        if _checkpoint:
            report=progress
            def progress(done,total,message):
                _checkpoint.check_running()
                if report:report(done,total,message)
        if progress:progress(0,0,'Preparing saved inputs')
        if group=='game-outcome':
            model=game_model(sport,key)
            model.config=configured(model.config,config_overrides)
            pinned=_checkpoint and (self._journal.job_dir(_checkpoint.job_id)/'inputs').exists()
            if prepare_history and sport=='NBA' and not pinned:
                from .backtest_history import NBAReplayHistory
                history=NBAReplayHistory(self)
                if cap is None:
                    history.prepare_saved(key,include_playoffs,progress)
                else:
                    history.ensure(key,entity,cap,lower,upper,include_playoffs,model.config,progress)
            if _checkpoint:self=self._frozen_replay(_checkpoint,sport,group,key)
            frame,dataset=self.game_inputs(sport,key)
            frame=season_phases(frame,sport)
            frame=frame[frame.season_type.isin(['regular','postseason'] if include_playoffs else ['regular'])]
            # A complete pair must be known today, including both result lags.
            targets=self.game_inputs(sport,'ppp')[0] if sport=='NBA' and key in NBA_PACE_INPUT_METHODS | {'epa'} else frame
            targets=season_phases(targets,sport)
            targets=targets[targets.season_type.isin(['regular','postseason'] if include_playoffs else ['regular'])]
            games=eligible_pairs(targets,entity,lower,upper,self.now(),limit=cap)
            config=asdict(model.config)
        else:
            if not valid_report_page(sport,group,key):raise ValueError('Choose an available player model.')
            if _checkpoint:self=self._frozen_replay(_checkpoint,sport,group,key)
            frame=season_phases(self.player_inputs(sport),sport);dataset=None
            frame=frame[frame.season_type.isin(['regular','postseason'] if include_playoffs else ['regular'])]
            spec=stat_spec(sport,market or '')
            if spec is None or (key!='whp' and market_spec(sport,market or '') is None):raise ValueError('Choose a supported player statistic.')
            selected=(frame if entity=='__all__' else frame[frame.entity_id.eq(str(entity))]).copy()
            if not set(spec.fields)<=set(selected):raise DataSourceError('The selected statistic is missing from saved player data.')
            selected['value']=selected[list(spec.fields)].apply(pd.to_numeric,errors='coerce').sum(axis=1,min_count=len(spec.fields))
            if spec.opportunity and spec.opportunity in selected:selected['opportunity']=selected[spec.opportunity]
            candidates=selected[selected.value.notna()&selected.event_date.ge(lower)&selected.event_date.lt(upper)]
            if team_filter:candidates=candidates[candidates.team.eq(team_filter)]
            candidates=self._player_evaluation_rows(candidates,sport,market,frame,cap)
            candidates=candidates.sort_values(['event_date','game_id','entity_id'])
            if cap is not None and entity=='__all__':
                ids=candidates.drop_duplicates('game_id',keep='last').tail(cap).game_id
                candidates=candidates[candidates.game_id.isin(ids)]
            elif cap is not None:candidates=candidates.tail(cap)
            games=[g for _,g in candidates.iterrows()]
            config=asdict(configured(player_config(sport,key),config_overrides))
        if not games:
            if group=='player-stats':
                reason=(' with a relevant recorded position and regular pregame workload' if sport=='NFL' else '')
                raise DataSourceError(f'No completed saved appearances{reason} meet these backtest filters. '
                                      +player_backtest_criteria(sport,market))
            raise DataSourceError('No completed saved games with verified season type match these filters. Load more historical data or adjust the dates/playoff selection.')
        if progress:progress(0,len(games),'Checking saved runs')
        signature=implementation_signature(tuple(file_revision(p) for p in sorted([Path(__file__),*ROOT.joinpath('models').rglob('*.py'),
            ROOT/'sports_analytics/ncaaf_model_data.py'])))
        # Game models and WHP use the frames hashed here. Joint player models
        # additionally read league/team histories from their repositories.
        source_state=(self._frozen_revisions if self._frozen_revisions is not None else
                      source_revisions(injury_reports=key=='ila') if group=='player-stats' and key!='whp' else [])
        identity=dict(sport=sport,group=group,model=key,entity=entity,market=market,start=start,end=end,limit=limit,
                      tolerance=tolerance,line=line,include_playoffs=include_playoffs,lookback=lookback,
                      interval_level=PREDICTIVE_INTERVAL,config=config,implementation=signature,
                      inputs=sha256((repr(fingerprint(frame))+json.dumps(source_state)).encode()).hexdigest())
        if workspace=='research' or team_filter is not None:identity.update(workspace=workspace,team_filter=team_filter)
        if group=='player-stats':identity['player_cohort']=PLAYER_COHORTS[sport]
        identity['evaluation_games']=[str(g.game_id.iloc[0] if group=='game-outcome' else g.game_id) for g in games]
        if group=='player-stats':identity['evaluation_inputs']=repr(fingerprint(candidates))
        if sport=='NBA' and group=='game-outcome' and key in NBA_PACE_INPUT_METHODS | {'epa'}:
            identity['evaluation_inputs']=repr(fingerprint(targets))
        if rerun_id is not None:identity['rerun_id']=rerun_id
        cache=self.root/sport.lower()/group/key/(sha256(json.dumps(identity,sort_keys=True).encode()).hexdigest()+'.json')
        result=dict(context={k:identity[k] for k in ['sport','group','model','entity','market','start','end','limit','tolerance','line','include_playoffs','lookback','interval_level']},
            records=[],skipped=[],created_at=datetime.now(timezone.utc).isoformat(),config=config,run_id=cache.stem)
        if group=='game-outcome':
            result['coverage']=dict(games=len(games),through=games[-1].event_date.max().isoformat())
        else:
            count=int(candidates.game_id.nunique()) if entity=='__all__' else len(candidates)
            result['coverage']=dict(games=count,through=candidates.event_date.max().isoformat())
        if workspace=='research' or team_filter is not None:result['context'].update(workspace=workspace,team_filter=team_filter)
        if 'player_cohort' in identity:result['context']['player_cohort']=identity['player_cohort']
        result['context']['entity_label']=(('All teams' if entity=='__all__' else str(entity)) if group=='game-outcome' else
            ('All players'+(' · '+team_filter if team_filter else '') if entity=='__all__' else str(selected.iloc[-1].entity_name)))
        done=_checkpoint.restore(identity,result,len(games)) if _checkpoint else 0
        if cache.exists():
            saved=json.loads(cache.read_text(encoding='utf-8'))
            if saved.get('identity')==identity:
                result={**saved['result'],'run_id':cache.stem}
                self.ensure_exports(result)
                self._remember_report(cache)
                if progress:progress(len(games),len(games),'Loaded saved results')
                return result
        if done and progress:progress(done,len(games),'Continuing from saved predictions')
        resume=dict(checkpoint=_checkpoint,start_at=done) if _checkpoint else {}
        if group=='game-outcome':self._games(result,model,frame,dataset,games,progress,**resume)
        else:self._players(result,sport,key,frame,selected,games,spec,market,line,progress,**resume)
        if not result['records']:
            reasons=list(dict.fromkeys(r['reason'] for r in result['skipped']))[:3]
            raise DataSourceError('No out-of-sample predictions could be evaluated. '+' '.join(reasons))
        result['attempted']=len(games)
        if progress:progress(len(games),len(games),'Calculating accuracy metrics')
        result['metrics']=diagnostics(result['records'],tolerance)
        result['completed_at']=datetime.now(timezone.utc).isoformat()
        if progress:progress(len(games),len(games),'Saving reports')
        self.ensure_exports(result)
        atomic_json(cache,dict(identity=identity,result=result))
        self._remember_report(cache)
        return result

    @replay_scope
    def _games(self,result,model,frame,dataset,games,progress=None,*,checkpoint=None,start_at=0):
        history=ReplayHistory(frame)
        prepare=(model.prepare_replay(dataset) if result['context'].get('sport')=='NBA'
                 and hasattr(model,'prepare_replay') else None)
        previous_cutoff=None
        for number,pair in enumerate(games[start_at:],start_at+1):
            previous_records,previous_skips=len(result['records']),len(result['skipped'])
            # eligible_pairs has already checked there is exactly one of each.
            h,a=pair.iloc[0],pair.iloc[1]
            if h.is_home!=1:h,a=a,h
            try:
                cutoff=h.event_date
                # Only model inputs and schedule identities go into predict.
                if cutoff!=previous_cutoff:
                    prior=history.before(cutoff,result['context']['lookback'],paired=True)
                    home=prior[prior.is_home.eq(1)]
                    baseline_margin=float((home.points-home.points_allowed).mean()) if len(home) else None
                    baseline_total=float((home.points+home.points_allowed).mean()) if len(home) else None
                    inputs=replace(dataset,games=prior) if dataset is not None and prepare is None else prior
                    matchup=None
                    previous_cutoff=cutoff
                if progress:progress(number-1,len(games),f'Calculating forecast: {a.team} @ {h.team} ({number:,}/{len(games):,})')
                neutral=bool(h.get('neutral',False))
                if prepare is not None:
                    # Share only the league fit at this exact cutoff. Score and
                    # checkpoint every matchup independently, including skips.
                    if matchup is None:matchup=prepare(inputs,cutoff.isoformat())
                    forecast=matchup(h.team,a.team,neutral)
                else:
                    forecast=model.predict(inputs,h.team,a.team,cutoff.isoformat(),neutral)
                margin=float(h.points-a.points);total=float(h.points+a.points)
                prob=forecast.spread(forecast.home_team,0).probability
                common=dict(game_id=str(h.game_id),date=cutoff.isoformat(),label=f'{a.team} @ {h.team}',
                    home_team=str(h.team),away_team=str(a.team),
                    probability=prob,event_actual=int(margin>0) if margin else None,push=margin==0,
                    actual_margin=margin,predicted_margin=forecast.margin_mean,
                    actual_total=total,predicted_total=forecast.total_mean,
                    margin_sd=forecast.margin_sd,total_sd=forecast.total_sd,
                    baseline_margin=baseline_margin,baseline_total=baseline_total,
                    latest_training=forecast.diagnostics.get('last_game_date'))
                common.update(actual=margin,predicted=forecast.margin_mean,baseline=baseline_margin,
                              lower=forecast.margin_mean-PREDICTIVE_Z*forecast.margin_sd,
                              upper=forecast.margin_mean+PREDICTIVE_Z*forecast.margin_sd,interval_level=PREDICTIVE_INTERVAL)
                if hasattr(forecast, 'predictive_interval'):
                    for target in ('margin','total'):
                        common[target+'_interval']=forecast.predictive_interval(target,PREDICTIVE_INTERVAL)
                    common['lower'],common['upper']=common['margin_interval']
                result['records'].append(common)
            except (ValueError,RuntimeError,OSError,np.linalg.LinAlgError) as exc:
                result['skipped'].append(dict(game_id=str(h.game_id),date=h.event_date.isoformat(),reason=str(exc)))
            if checkpoint:checkpoint.record(number,result,previous_records,previous_skips)
            if progress:progress(number,len(games),f'Evaluated {number:,} of {len(games):,} games')

    @replay_scope
    def _players(self,result,sport,key,frame,selected,games,spec,market,line,progress=None,*,checkpoint=None,start_at=0):
        from models.Player_Stats.Weighted_Historical_Performance.core import WHPConfig,WeightedHistoricalPerformance
        service=self.player_service(key) if key!='whp' else None
        remaining=games[start_at:]
        whp=WeightedHistoricalPerformance(configured(WHPConfig.for_sport(sport),result['config'])) if key=='whp' else None
        if service:
            team_games,_=self.game_inputs(sport,'ppp')
            ids={row.game_id for row in remaining}
            targets=team_games[team_games.game_id.astype(str).isin({str(game_id) for game_id in ids})]
            pairs={str(game_id):pair for game_id,pair in targets.groupby('game_id')}
            service.config=configured(player_config(sport,key),result['config'])
            service.persist=False
            # Overlapping replays can forecast the same historical matchup.
            # Keep their intermediate files independent, as well as their fits.
            service.repository.root=service.repository.root/result['run_id']
        context=result['context'];lookback=context['lookback']
        aggregate=context.get('entity')=='__all__'
        subjects={}
        if service and aggregate:
            # Preserve the joint forecast's original player pool. A held-out
            # minutes or snaps threshold only decides which forecasts are scored.
            pool=selected[selected.game_id.isin(ids)&selected.value.notna()]
            if context.get('team_filter'):pool=pool[pool.team.eq(context['team_filter'])]
            if sport=='NFL':
                pool=football_contributor_rows(player_position_rows(pool,sport,market),sport,market,frame)
            subjects={str(game_id):sorted(rows.entity_name.unique()) for game_id,rows in pool.groupby('game_id')}
        joint_id=None;joint_forecast=None;joint_error=None
        if service:
            phases=self.phase_map(sport)
            phases.update(frame.set_index('game_id').season_type.to_dict())
            service.repository.load=_bounded_player_loader(service.repository.load,phases,lookback,context['include_playoffs'])
        if sport in {'NBA','NFL'}:
            module=import_module('.nba_markets' if sport=='NBA' else '.nfl_markets',package='sports_analytics')
            codes=getattr(module,sport+'_TEAM_CODES');names={v:k for k,v in codes.items()}
        else:names={}
        # Only the individual baseline and WHP consume these histories. Keep
        # the league and the joint simulation's subject pool above intact.
        players={row.entity_id for row in remaining}
        columns=['game_id','entity_id','event_date','available_at','value']
        if whp:columns.extend(c for c in ('season','opportunity') if c in selected)
        individual=selected.loc[selected.entity_id.isin(players)&selected.value.notna(),columns]
        player_histories={str(entity):ReplayHistory(rows) for entity,rows in individual.groupby('entity_id',sort=False)}
        for number,game in enumerate(remaining,start_at+1):
            previous_records,previous_skips=len(result['records']),len(result['skipped'])
            try:
                cutoff=game.event_date
                own=player_histories[str(game.entity_id)]
                past=own.before(cutoff,lookback,entity='entity_id')
                if key=='whp':
                    if progress:progress(number-1,len(games),f'Calculating WHP: {game.entity_name} ({number:,}/{len(games):,})')
                    fitted=whp.forecast(past,cutoff,nonnegative=spec.nonnegative,count=spec.count)
                else:
                    if not aggregate or joint_id!=str(game.game_id):
                        pair=pairs.get(str(game.game_id))
                        if pair is None or len(pair)!=2:raise DataSourceError('No saved paired matchup teams for this player appearance.')
                        h=pair[pair.is_home.eq(1)].iloc[0];a=pair[pair.is_home.eq(0)].iloc[0]
                        row=dict(subject=game.entity_name,market_key=market,market=market,line=line if line is not None else 0,
                                 selection='Over',odds=None,group='Player Stats',updated='Not reported')
                        rows=[dict(row,subject=name) for name in subjects[str(game.game_id)]] if aggregate else [row]
                        snapshot=dict(sport=sport,game_id=str(game.game_id),home_team=names.get(h.team,h.team),
                            away_team=names.get(a.team,a.team),pulled_at=(cutoff-pd.Timedelta(microseconds=1)).isoformat(),
                            commence_time=cutoff.isoformat(),rows=rows)
                        if progress:progress(number-1,len(games),f'Calculating {key.upper()}: {a.team} @ {h.team} ({number:,}/{len(games):,} appearances)')
                        joint_id=str(game.game_id);joint_error=None
                        try:
                            joint_forecast=service.forecast(snapshot)
                        except (ValueError,RuntimeError,OSError,IndexError,np.linalg.LinAlgError) as exc:
                            joint_error=exc
                    if joint_error is not None:raise joint_error
                    forecast=joint_forecast;fitted=forecast.forecasts.get((game.entity_name,market))
                    if fitted is None:raise DataSourceError(forecast.errors.get((game.entity_name,market),'Required opportunity history is unavailable.'))
                price=fitted.market(line,'Over') if line is not None else None
                baseline=float(past.value.tail(5).mean()) if len(past) else None
                position=game.get('position')
                actual=float(game.value);mean=float(getattr(fitted,'mean'))
                record=dict(game_id=str(game.game_id),date=cutoff.isoformat(),
                    label=f'{game.entity_name} · {game.team} vs {game.get("opponent","")}',
                    player_id=str(game.entity_id),player_name=str(game.entity_name),team=str(game.team),
                    position=str(position).strip() if pd.notna(position) else None,actual=actual,predicted=mean,
                    lower=player_quantile(fitted,(1-PREDICTIVE_INTERVAL)/2),
                    upper=player_quantile(fitted,(1+PREDICTIVE_INTERVAL)/2),interval_level=PREDICTIVE_INTERVAL,
                    baseline=baseline,
                    probability=price.probability if price else None,
                    event_actual=int(actual>line) if line is not None and actual!=line else None,
                    push=bool(line is not None and actual==line),latest_training=fitted.diagnostics.get('last_game_date'))
                if line is None and baseline is not None and math.isfinite(baseline):
                    # Keep the chart event separate from explicitly requested line metrics.
                    reference=math.floor(baseline)+.5
                    record.update(calibration_line=reference,calibration_probability=fitted.market(reference,'Over').probability)
                if key in {'ptr','ila'}:
                    minutes=pd.to_numeric(game.get('min'),errors='coerce')
                    record.update(actual_minutes=float(minutes) if pd.notna(minutes) and np.isfinite(minutes) else None,
                                  projected_minutes=fitted.diagnostics['minutes_if_playing'],
                                  participation_probability=fitted.diagnostics['play_probability'])
                if key=='ila':
                    availability = forecast.availability
                    record.update(injury_report_at=availability.get('fetched_at'),
                                  lineup_scenarios_at=availability.get('scenarios_at'),
                                  lineup_role_weight=fitted.diagnostics.get('lineup_evidence',{}).get('role_conditioned_weight',0.))
                result['records'].append(record)
            except (ValueError,RuntimeError,OSError,IndexError,np.linalg.LinAlgError) as exc:
                result['skipped'].append(dict(game_id=str(game.game_id),date=game.event_date.isoformat(),
                    reason=(str(game.entity_name)+': ' if aggregate else '')+str(exc)))
            if checkpoint:checkpoint.record(number,result,previous_records,previous_skips)
            if progress:progress(number,len(games),f'Evaluated {number:,} of {len(games):,} '+('player appearances' if aggregate else 'games'))

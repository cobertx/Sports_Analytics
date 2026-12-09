"""School-scoped CFBD history reused by Historical Data, models and markets.

Only explicitly requested schools, the current season and two prior seasons are
downloaded. CSVs include both sides of completed games, never future results.
"""
from datetime import datetime,timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import threading
from time import monotonic
import unicodedata
import pandas as pd
from .data import DataSourceError,DataSourceRateLimit,HttpClient,numeric_stats
from .history_freshness import ACTIVE_REFRESH_SECONDS,active_season,source_fresh
from .nfl_model_data import atomic_text

DIRECTORY=Path(__file__).resolve().parents[1]/'data/modeling/ncaaf'
API='https://api.collegefootballdata.com'
LOCK=threading.RLock()
VERSION=1


def identity(value):
    text=unicodedata.normalize('NFKD',str(value)).encode('ascii','ignore').decode().lower()
    return re.sub(r'[^a-z0-9]+',' ',text).strip()


def school_token(school):
    return re.sub(r'[^a-z0-9]+','_',school.lower()).strip('_')+'_'+sha256(identity(school).encode()).hexdigest()[:8]


def seasons_for_start(start):
    t=pd.Timestamp(start)
    season=t.year-int(t.month<3)
    return list(range(max(2001,season-2),season+1))


def save_results(path, frame, keys):
    from .history_freshness import retain_first_availability

    now=pd.Timestamp.now(tz='UTC')
    event=pd.to_datetime(frame.event_date,utc=True,format='mixed')
    available=pd.to_datetime(frame.available_at,utc=True,format='mixed')
    frame['available_at']=available.where(event.gt(now),available.clip(upper=now))
    if path.is_file():
        previous=pd.read_csv(path,dtype={key:str for key in keys})
        frame=retain_first_availability(frame,previous,keys)
    atomic_text(path,frame.to_csv(index=False))


def paired_school_frames(paths):
    rows = pd.concat([pd.read_csv(path, dtype={'game_id': str, 'entity_id': str, 'team_id': str})
                      for path in sorted(paths, key=lambda path: path.stat().st_mtime_ns)], ignore_index=True)
    if 'history_source' in rows:
        espn = rows.history_source.eq('ESPN')
        # Keep both sides from the same source and prefer the prepared CFBD pair.
        rows = rows.loc[~espn | ~rows.game_id.isin(rows.loc[~espn, 'game_id'])]
    return rows.drop_duplicates(['game_id', 'team'], keep='last')


def aggregate_games(games,advanced,boxes=()):
    """A queried school's defense supplies the actual other side of each pair."""
    complete={str(g['id']):g for g in games if g.get('completed') is True}
    stats={}
    for entry in advanced:
        gid=str(entry['gameId'])
        for club,side in [(entry['team'],'offense'),(entry['opponent'],'defense')]:
            source=entry.get(side) or {}
            stats[(gid,club)]=dict(plays=source.get('plays'),drives=source.get('drives'),
                                  ppa=source.get('ppa'),ppa_sum=source.get('totalPPA'))
    fallback={}
    for box in boxes:
        for club in box.get('teams',[]):
            values=numeric_stats({r['category']:r['stat'] for r in club.get('stats',[])})
            fallback[(str(box['id']),club['team'])]=values
    rows=[]
    for gid,g in complete.items():
        pair=[]
        for home in [True,False]:
            team,other=(g['homeTeam'],g['awayTeam']) if home else (g['awayTeam'],g['homeTeam'])
            source=stats.get((gid,team),{})
            box=fallback.get((gid,team),{})
            plays=source.get('plays')
            if plays is None and {'attempts','rushing_attempts'}<=set(box):
                # NCAA box rushing attempts already include sacks.
                plays=box['attempts']+box['rushing_attempts']
            points=g.get('homePoints' if home else 'awayPoints')
            allowed=g.get('awayPoints' if home else 'homePoints')
            if plays is None or points is None or allowed is None:
                break
            event=pd.Timestamp(g['startDate'])
            if event.tzinfo is None:raise DataSourceError('CFBD game start must include a timezone.')
            pair.append(dict(game_id=gid,season=int(g['season']),season_type=g.get('seasonType','regular'),
                week=g['week'],event_date=event.isoformat(),available_at=(event+pd.Timedelta(hours=8)).isoformat(),
                team=team,opponent=other,team_id=str(g.get('homeId' if home else 'awayId',team)),
                is_home=int(home),neutral=int(bool(g.get('neutralSite',False))),
                points=float(points),points_allowed=float(allowed),offensive_plays=float(plays),
                offensive_drives=source.get('drives'),off_ppa=source.get('ppa'),off_ppa_sum=source.get('ppa_sum'),
                volume_source='CFBD advanced plays' if source.get('plays') is not None else 'NCAA box attempts + rushing attempts'))
        if len(pair)!=2:continue
        for i,r in enumerate(pair):
            r.update(defensive_plays=pair[1-i]['offensive_plays'],defensive_drives=pair[1-i]['offensive_drives'],
                     def_ppa=pair[1-i]['off_ppa'],def_ppa_sum=pair[1-i]['off_ppa_sum'])
        rows.extend(pair)
    frame=pd.DataFrame(rows)
    if not frame.empty:
        frame=frame[(frame.offensive_plays>0)&(frame.defensive_plays>0)]
        counts=frame.groupby('game_id').size()
        frame=frame[frame.game_id.isin(counts[counts.eq(2)].index)]
    return frame


def college_player_team_rows(games,boxes):
    """Map explicit CFBD team totals; an absent statistic stays unavailable."""
    complete={str(g['id']):g for g in games if g.get('completed') is True}
    fields={'attempts':'attempts','completions':'completions','net_passing_yards':'passing_yards',
            'rushing_attempts':'carries','rushing_yards':'rushing_yards','interceptions':'interceptions'}
    rows=[]
    for box in boxes:
        game=complete.get(str(box['id']))
        if game is None:continue
        for side in box.get('teams',[]):
            team=side['team']
            if team not in {game['homeTeam'],game['awayTeam']}:continue
            home=team==game['homeTeam']
            values=numeric_stats({r['category']:r['stat'] for r in side.get('stats',[])})
            event=pd.Timestamp(game['startDate'])
            if event.tzinfo is None:raise DataSourceError('CFBD game start must include a timezone.')
            row=dict(game_id=str(box['id']),entity_id=str(side['teamId']),entity_name=team,team=team,
                opponent=game['awayTeam'] if home else game['homeTeam'],season=game['season'],
                event_date=event.isoformat(),available_at=(event+pd.Timedelta(hours=8)).isoformat(),
                points=game.get('homePoints' if home else 'awayPoints'))
            row.update({target:values.get(source) for source,target in fields.items()})
            rows.append(row)
    return pd.DataFrame(rows)


class NcaafModelData:
    def __init__(self,directory=None,client=None):
        self.directory=Path(directory or DIRECTORY)
        self.client=client or HttpClient(retry_rate_limit=False)
        self._limited_key=None
        self._retry_at=0

    def _request(self,endpoint,params):
        key=os.getenv('CFBD_API_KEY','').strip()
        if not key:raise DataSourceError('Set CFBD_API_KEY in .env to prepare college history.')
        message='CollegeFootballData returned HTTP 429. New history downloads are temporarily paused.'
        with LOCK:
            if self._limited_key==key and monotonic()<self._retry_at:raise DataSourceRateLimit(message)
            try:
                result=self.client.json(API+endpoint,params=params,headers={'Authorization':'Bearer '+key})
            except DataSourceRateLimit as exc:
                self._limited_key=key
                self._retry_at=monotonic()+max(exc.retry_after or 0,ACTIVE_REFRESH_SECONDS)
                raise DataSourceRateLimit(message) from None
        if not isinstance(result,list):raise DataSourceError('CFBD returned an unexpected history schema.')
        return result

    def resolve_school(self,display):
        path=self.directory/'schools.json'
        if path.exists():
            teams=json.loads(path.read_text(encoding='utf-8'))
        else:
            teams=self._request('/teams/fbs',{})
            atomic_text(path,json.dumps(teams))
        matches=set()
        for t in teams:
            school=t['school']
            aliases=[school,f"{school} {t.get('mascot') or ''}",t.get('abbreviation'),
                     t.get('altName1'),t.get('altName2'),t.get('altName3')]
            if identity(display) in {identity(a) for a in aliases if a}:matches.add(school)
        if len(matches)!=1:raise DataSourceError(f'Could not uniquely map {display} to a CFBD school.')
        return next(iter(matches))

    def _raw(self,name,endpoint,params,refresh,*,prefer_saved=False):
        path=self.directory/'raw'/name
        # Reference lookups have no season; only game-result feeds expire.
        fresh=(path.is_file() if prefer_saved or 'year' not in params else source_fresh(path,'NCAAF',params['year']))
        if fresh and not refresh:return json.loads(path.read_text(encoding='utf-8'))
        rows=self._request(endpoint,params)
        atomic_text(path,json.dumps(rows,allow_nan=False))
        return rows

    def team_path(self,year,school):return self.directory/f'team_games_{year}_{school_token(school)}.csv'
    def player_path(self,year,school):return self.directory/f'player_games_{year}_{school_token(school)}.csv'
    def player_team_path(self,year,school):return self.directory/f'player_team_games_{year}_{school_token(school)}.csv'

    def saved_seasons(self, prefix, through):
        years = (path.stem.removeprefix(prefix+'_').split('_',1)[0]
                 for path in self.directory.glob(prefix+'_*.csv'))
        return sorted({int(year) for year in years if year.isdigit() and int(year)<=through})

    def cached_opponent_player_games(self,year,school):
        """Recover observed school rows from both sides of existing CFBD boxes."""
        from models.Player_Stats.Weighted_Historical_Performance.historical_data import cfbd_player_rows
        frames=[]
        for schedule in sorted((self.directory/'raw').glob(f'games_{year}_*.json')):
            boxes=schedule.with_name(schedule.name.replace('games_','players_',1))
            if not boxes.is_file():continue
            try:
                games=[game for game in json.loads(schedule.read_text(encoding='utf-8'))
                       if isinstance(game,dict) and game.get('completed') is True
                       and school in (game.get('homeTeam'),game.get('awayTeam'))]
                if not games:continue
                frame=cfbd_player_rows(games,json.loads(boxes.read_text(encoding='utf-8')),school)
                if not frame.empty:frames.append(frame)
            except (DataSourceError,OSError,TypeError,ValueError):continue
        if not frames:return pd.DataFrame()
        return pd.concat(frames,ignore_index=True).drop_duplicates(['game_id','entity_id'],keep='last')

    def prepare_player_inputs(self,teams,start,refresh=False):
        """Official team denominators for props; never infer targets or sacks.

        Separate CSVs upgrade existing game-model caches without redownloading
        advanced history. Each selected school's boxes contain both opponents.
        """
        with LOCK:
            for display in teams:
                school=self.resolve_school(display)
                for year in seasons_for_start(start):
                    path=self.player_team_path(year,school)
                    if source_fresh(path,'NCAAF',year) and not refresh:continue
                    params={'year':year,'team':school,'seasonType':'both'}
                    token=f'{year}_{school_token(school)}'
                    games=self._raw('games_'+token+'.json','/games',params,refresh)
                    self._prepare_player_year(school,year,games,params,token,refresh,team_totals=True)

    def _prepare_player_year(self,school,year,games,params,token,refresh,*,team_totals=False,prefer_saved=False):
        if team_totals:
            endpoint,source,path='/games/teams','boxes_',self.player_team_path(year,school)
            keys=['game_id','team']
        else:
            endpoint,source,path='/games/players','players_',self.player_path(year,school)
            keys=['game_id','entity_id']
        boxes=self._raw(source+token+'.json',endpoint,params,refresh,prefer_saved=prefer_saved)
        if team_totals:
            frame=college_player_team_rows(games,boxes)
        else:
            from models.Player_Stats.Weighted_Historical_Performance.historical_data import cfbd_player_rows,model_frame
            frame=cfbd_player_rows(games,boxes,school)
            if not frame.empty:frame=model_frame(frame.assign(season=year))
        expected={str(g['id']) for g in games if g.get('completed') is True}
        if year>=active_season('NCAAF') and not expected<=set(frame.get('game_id',pd.Series(dtype=str)).astype(str)):
            label='team opportunity' if team_totals else 'player'
            raise DataSourceError(f'{school}: {label} statistics for completed games are not yet published.')
        if not frame.empty:save_results(path,frame,keys)

    def player_team_frames(self,seasons=None):
        paths=[p for p in self.directory.glob('player_team_games_*.csv')
               if seasons is None or any(p.name.startswith(f'player_team_games_{year}_') for year in seasons)]
        if not paths:raise DataSourceError('No saved college player/team denominators. Prepare the selected schools first.')
        return paired_school_frames(paths).reset_index(drop=True)

    def prepare_team(self,display,start,refresh=False,players=True,*,prefer_saved=False):
        with LOCK:
            school=self.resolve_school(display)
            total=0;notices=[]
            for year in seasons_for_start(start):
                token=f'{year}_{school_token(school)}'
                destination=self.team_path(year,school)
                player_path=self.player_path(year,school)
                team_fresh=destination.is_file() if prefer_saved else source_fresh(destination,'NCAAF',year)
                player_fresh=player_path.is_file() if prefer_saved else source_fresh(player_path,'NCAAF',year)
                if team_fresh and (player_fresh or not players) and not refresh:
                    continue
                params={'year':year,'team':school,'seasonType':'both'}
                try:
                    raw_options={'prefer_saved':True} if prefer_saved else {}
                    games=self._raw('games_'+token+'.json','/games',params,refresh,**raw_options)
                    expected={str(g['id']) for g in games if g.get('completed') is True}
                    if not team_fresh or refresh:
                        advanced=[];boxes=[]
                        try:
                            advanced=self._raw('advanced_'+token+'.json','/stats/game/advanced',
                                               {**params,'excludeGarbageTime':'false'},refresh,**raw_options)
                        except DataSourceError as exc:
                            notices.append(f'{school} {year}: advanced/PPA unavailable. {exc}')
                        if not advanced:
                            boxes=self._raw('boxes_'+token+'.json','/games/teams',params,refresh,**raw_options)
                        frame=aggregate_games(games,advanced,boxes)
                        if year>=active_season('NCAAF') and not expected<=set(frame.get('game_id',pd.Series(dtype=str)).astype(str)):
                            raise DataSourceError(f'{school}: team statistics for completed games are not yet published; automatic updates will retry.')
                        if not frame.empty:
                            save_results(destination,frame,['game_id','team'])
                            total+=len(frame)
                            atomic_text(destination.with_suffix('.manifest.json'),json.dumps(dict(version=VERSION,school=school,
                                season=year,fetched_at=datetime.now(timezone.utc).isoformat(),
                                games=int(frame.game_id.nunique()),source='CollegeFootballData scoped games / advanced / boxes',
                                availability='Earliest observed retrieval or game start + 8 hours proxy'),indent=2))
                    if players and (not player_fresh or refresh):
                        self._prepare_player_year(school,year,games,params,token,refresh,**raw_options)
                except DataSourceError as exc:
                    if year>=active_season('NCAAF'):raise
                    notices.append(f'{school} {year}: {exc}')
            if refresh and any((self.directory/f'player_team_games_{year}_{school_token(school)}.csv').exists()
                               for year in seasons_for_start(start)):
                try:self.prepare_player_inputs([school],start,refresh=True)
                except DataSourceError as exc:notices.append(f'Player team totals refresh unavailable: {exc}')
            saved=self.team_frames(schools=[school])
            if saved.empty:raise DataSourceError('No college modeling history prepared. '+' '.join(notices))
            return f'{school}: saved scoped team/player CSV history under data/modeling/ncaaf. '+' '.join(notices)

    def team_frames(self,seasons=None,schools=None):
        paths=[]
        for path in self.directory.glob('team_games_*.csv'):
            if seasons is not None and not any(path.name.startswith(f'team_games_{year}_') for year in seasons):continue
            if schools and not any(path==self.team_path(int(path.name.split('_')[2]),s) for s in schools):continue
            paths.append(path)
        if not paths:return pd.DataFrame()
        # Mirrored observations can overlap when several schools have been selected.
        return paired_school_frames(paths).sort_values(['event_date','game_id','team']).reset_index(drop=True)

    def prepare(self,teams,start,refresh=False):
        notices=[]
        for team in teams:
            try:notices.append(self.prepare_team(team,start,refresh=refresh))
            except DataSourceError:raise
        frame=self.team_frames(self.saved_seasons('team_games',seasons_for_start(start)[-1]))
        if frame.empty:raise DataSourceError('Load a college school in Historical Data to prepare game/player histories. '+' '.join(notices))
        return frame,notices

    def forecast_teams(self,teams,start):
        """Keep cached paired observations usable when a school cannot be refreshed."""
        with LOCK:
            schools=[self.resolve_school(team) for team in teams]
            notices=[]
            for school in schools:
                try:
                    self.prepare_team(school,start,players=False,prefer_saved=True)
                except DataSourceError as exc:
                    notices.append(f'{school}: {exc}')
            frame=self.team_frames(self.saved_seasons('team_games',seasons_for_start(start)[-1]))
            if frame.empty:raise DataSourceError('No saved college team history is available. '+' '.join(notices))
            return schools,frame,notices

    def forecast_players(self,snapshot,rows,*,team_totals=False):
        """Prepare missing player inputs without depending on advanced team history."""
        start=snapshot['commence_time']
        notices=[]
        with LOCK:
            for display in (snapshot['home_team'],snapshot['away_team']):
                try:school=self.resolve_school(display)
                except DataSourceError as exc:
                    notices.append(f'{display}: {exc}')
                    continue
                for year in seasons_for_start(start):
                    missing_players=not self.player_path(year,school).is_file()
                    missing_totals=team_totals and not self.player_team_path(year,school).is_file()
                    if not (missing_players or missing_totals):continue
                    token=f'{year}_{school_token(school)}'
                    params={'year':year,'team':school,'seasonType':'both'}
                    try:
                        games=self._raw('games_'+token+'.json','/games',params,False,prefer_saved=True)
                    except DataSourceError as exc:
                        notices.append(f'{school}: {exc}')
                        continue
                    for totals,missing in ((False,missing_players),(True,missing_totals)):
                        if not missing:continue
                        try:self._prepare_player_year(school,year,games,params,token,False,team_totals=totals,prefer_saved=True)
                        except DataSourceError as exc:notices.append(f'{school}: {exc}')
            if not team_totals:
                try:self.prepare_players(snapshot,rows)
                except DataSourceError as exc:
                    if not notices:notices.append(str(exc))
        return list(dict.fromkeys(notices))

    def prepare_players(self,snapshot,rows):
        """Fetch prior-school boxes only for exact IDs quoted in the active tab."""
        from models.Player_Stats.Weighted_Historical_Performance.historical_data import (
            PlayerHistoryRepository,identity_name,cfbd_player_rows,model_frame)
        with LOCK:
            data=PlayerHistoryRepository(college_directory=self.directory).load('NCAAF',snapshot['commence_time'],
                                               [snapshot['home_team'],snapshot['away_team']])
            cutoff=min(pd.Timestamp(snapshot['pulled_at']),pd.Timestamp(snapshot['commence_time']))
            data=data[data.event_date.lt(cutoff)&data.available_at.lt(cutoff)]
            years=seasons_for_start(snapshot['commence_time'])
            for subject in sorted({r['subject'] for r in rows if r['market_key'].startswith('player_')}):
                found=data[data.entity_name.map(identity_name).eq(identity_name(subject))]
                if found.entity_id.nunique()!=1:continue
                latest=found.sort_values('event_date').iloc[-1]
                player_id=str(latest.entity_id)
                token=re.sub(r'[^0-9a-zA-Z_-]','',player_id)
                if not token:continue
                marker=self.directory/'transfers'/f'{token}_{years[-1]}.manifest.json'
                if marker.exists():continue
                try:
                    matches=self._raw(f'player_search_{token}.json','/player/search',{'searchTerm':str(latest.entity_name)},False)
                    match=next((m for m in matches if str(m.get('id'))==player_id),None)
                    parts=[]
                    for stint in (match or {}).get('teamStints',[]):
                        school=stint['team']
                        if identity(school)==identity(latest.team):continue
                        for year in years[:-1]:
                            if not int(stint.get('startYear') or year)<=year<=int(stint.get('endYear') or years[-1]):continue
                            params={'year':year,'team':school,'seasonType':'both'}
                            source=f'{year}_{school_token(school)}'
                            path=self.player_path(year,school)
                            if path.exists():frame=pd.read_csv(path,dtype={'game_id':str,'entity_id':str})
                            else:
                                games=self._raw('games_'+source+'.json','/games',params,False)
                                boxes=self._raw('players_'+source+'.json','/games/players',params,False)
                                frame=cfbd_player_rows(games,boxes,school)
                                if not frame.empty:
                                    frame['season']=year;frame=model_frame(frame)
                                    atomic_text(path,frame.to_csv(index=False))
                            if not frame.empty:
                                personal=frame[frame.entity_id.astype(str).eq(player_id)]
                                if not personal.empty:parts.append(personal)
                    if parts:
                        personal=pd.concat(parts,ignore_index=True).drop_duplicates(['game_id','entity_id'])
                        atomic_text(self.directory/'transfers'/f'{token}_{years[-1]}.csv',personal.to_csv(index=False))
                    atomic_text(marker,json.dumps(dict(player_id=player_id,lookup_season=years[-1],
                        rows=sum(len(p) for p in parts),source='Exact CFBD player ID / teamStints; scoped prior-school boxes')))
                except (DataSourceError,ValueError,KeyError):
                    # Keep current-school history and explicit sample-size errors.
                    continue


def main():
    import argparse
    from dotenv import load_dotenv
    load_dotenv(Path(__file__).resolve().parents[1]/'.env')
    parser=argparse.ArgumentParser(description='Prepare only selected CFBD schools and their three-season CSV history; no live odds.')
    parser.add_argument('--teams',nargs='+',required=True)
    parser.add_argument('--start',default=datetime.now(timezone.utc).isoformat(),help='Matchup date/time determining the lookup seasons')
    parser.add_argument('--refresh',action='store_true')
    args=parser.parse_args()
    try:
        frame,notices=NcaafModelData().prepare(args.teams,args.start,refresh=args.refresh)
        for notice in notices:print(notice)
        print(f'{frame.game_id.nunique()} unique games / {len(frame)} paired team rows available.')
    except (DataSourceError,ValueError,OSError) as exc:
        parser.exit(1,str(exc)+'\n')


if __name__=='__main__':main()

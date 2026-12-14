"""Automatic results ingestion, failure visibility and prediction invalidation."""
from concurrent.futures import ThreadPoolExecutor, TimeoutError
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import sys
import tempfile
from threading import Event
from time import monotonic, sleep
from types import SimpleNamespace
from unittest import TestCase, main
from unittest.mock import Mock, patch

import pandas as pd

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from sports_analytics.data import DataSourceError, DataSourceRateLimit, Query
from sports_analytics.history_freshness import active_season, current_analysis_snapshot, source_fresh, update_lease
from sports_analytics.history_updates import HistoryUpdater
from sports_analytics.service import DataService
from sports_analytics.ppp_service import PPPMarketService
from sports_analytics.ncaaf_model_data import NcaafModelData
from sports_analytics.page_cache import forecast_revision
from models.Game_Outcome.PPP.PPP import PPPModel, PPPForecast

NOW=datetime(2026,11,13,17,tzinfo=timezone.utc)


class AutomaticHistoryChecks(TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
        self.data=DataService(self.root/'results.sqlite3')

    def test_upcoming_quick_analysis_uses_available_results_after_the_quote(self):
        quote=(NOW-timedelta(days=2)).isoformat()
        snapshot=dict(pulled_at=quote,commence_time=(NOW+timedelta(hours=5)).isoformat())
        analysis=current_analysis_snapshot(snapshot,NOW)
        self.assertEqual(analysis['pulled_at'],NOW.isoformat())
        self.assertEqual(snapshot['pulled_at'],quote)
        self.assertIs(current_analysis_snapshot(snapshot,NOW+timedelta(hours=5)),snapshot)

    def test_player_and_team_forecast_sources_load_all_saved_league_seasons(self):
        from models.Player_Stats.Weighted_Historical_Performance.historical_data import PlayerHistoryRepository
        from models.Player_Stats.Usage_Opportunity.historical_data import UsageHistoryRepository

        def fetch(query):
            return pd.DataFrame([dict(entity_id='p1', entity_name='Player',team='BOS',
                game_id=f'{query.season}-game',season=query.season,event_date=f'{query.season}-11-01T00:00:00Z')])
        with patch('sports_analytics.service.fetch',side_effect=fetch):
            for year in (2020,2026):
                self.data.load(Query('NBA',year,'player'))
                self.data.load(Query('NBA',year,'team'))
        players=PlayerHistoryRepository(root=self.root,data=self.data)
        with patch('sports_analytics.service.fetch',side_effect=AssertionError('Forecast reads saved seasons')):
            records,clubs=UsageHistoryRepository(player_repository=players).load('NBA',NOW.isoformat(),())
        self.assertEqual(records.season.tolist(),[2020,2026])
        self.assertEqual(clubs.season.tolist(),[2020,2026])

    def test_nba_epa_uses_dated_matchup_to_map_espn_game_ids(self):
        from models.Game_Outcome.EPA.nba_epa_training import event_game_ids

        boxes=pd.DataFrame(dict(game_id=['espn:101','espn:102','espn:103'],
            event_date=['2026-12-01T03:00:00Z','2026-11-08T02:00:00Z','2026-11-01T02:00:00Z'],
            matchup=['NOP @ SAC']*3))
        schedule=pd.DataFrame(dict(game_id=['22600001','22600002','22600003'],
            game_date=['2026-11-30','2026-11-07','2026-11-07'],
            away_team_abbreviation=['NOP']*3,home_team_abbreviation=['SAC']*3))
        ids=event_game_ids(boxes,schedule)
        self.assertEqual(ids['espn:101'],'0022600001')
        self.assertTrue(ids.loc[['espn:102','espn:103']].isna().all())

    def test_shared_five_minute_policy_and_season_rollovers(self):
        for sport in ('NBA','NFL','NCAAF'):
            path=self.root/(sport+'.csv');path.write_text('results')
            self.assertTrue(source_fresh(path,sport,2026,fetched_at=NOW.isoformat(),now=NOW))
            old=(NOW-timedelta(minutes=6)).isoformat()
            self.assertFalse(source_fresh(path,sport,2026,fetched_at=old,now=NOW))
            self.assertTrue(source_fresh(path,sport,2025,fetched_at=old,now=NOW))
        self.assertEqual(active_season('NBA',datetime(2027,1,1)),2026)
        self.assertEqual(active_season('NFL',datetime(2027,2,1)),2026)
        self.assertEqual(active_season('NBA',datetime(2027,10,1)),2027)

    def test_plan_always_refreshes_both_team_and_player_histories(self):
        updater=HistoryUpdater(self.data,self.root,now=lambda:NOW)
        self.addCleanup(updater.stop)
        self.assertEqual(set(updater.plan()),{
            'NBA 2026 regular player','NBA 2026 regular team',
            'NFL 2026 regular player','NFL 2026 regular team'})

    def test_unattended_failures_preserve_success_metadata_and_retry(self):
        updater=HistoryUpdater(self.data,self.root,now=lambda:NOW)
        self.addCleanup(updater.stop)
        work=Mock(return_value={'rows':10})
        with patch.object(updater,'plan',return_value={'NBA results':work}):
            first=updater.tick()['sources']['NBA results']
            self.assertEqual(first['detail']['rows'],10)
            work.side_effect=DataSourceError('Provider unavailable')
            second=updater.tick()['sources']['NBA results']
            self.assertEqual(second['last_success'],first['last_success'])
            self.assertEqual(second['error'],'Provider unavailable')
            self.assertFalse(second['pending'])
            work.side_effect=None;work.return_value={'rows':12}
            updater.queue.retry_seconds=0
            # Explicit retry bypasses the failed queue task's backoff.
            updater.queue.jobs.clear()
            third=updater.tick()['sources']['NBA results']
            self.assertIsNone(third['error']);self.assertEqual(third['detail']['rows'],12)

    def test_cross_process_lease_prevents_duplicate_dashboard_and_scheduled_cycles(self):
        path=self.root/'cycle.lock'
        with update_lease(path) as first:
            self.assertTrue(first)
            with update_lease(path) as second:self.assertFalse(second)
        with update_lease(path) as third:self.assertTrue(third)

    def test_concurrent_analysis_waits_for_startup_and_reuses_the_published_history(self):
        startup=HistoryUpdater(self.data,self.root,now=lambda:NOW)
        another=HistoryUpdater(self.data,self.root,now=lambda:NOW)
        self.addCleanup(startup.stop);self.addCleanup(another.stop)
        entered,release=Event(),Event()
        def fetch_boxes():
            entered.set()
            if not release.wait(5):raise AssertionError('Refresh was not released')
            return {'rows':2,'latest_game':'newest published game'}
        fetch=Mock(side_effect=fetch_boxes)
        with patch.object(startup,'plan',return_value={'NBA results':fetch}) as plan, \
             patch.object(another,'plan',return_value={'NBA results':fetch}),ThreadPoolExecutor(max_workers=4) as pool:
            updating=pool.submit(startup.tick,startup=True)
            self.assertTrue(entered.wait(2))
            waiting=[pool.submit(another.refresh_for_analysis,'NBA') for _ in range(3)]
            try:
                with self.assertRaises(TimeoutError):waiting[0].result(timeout=.1)
            finally:release.set()
            updating.result(timeout=5)
            self.assertEqual([job.result(timeout=5) for job in waiting],[[],[],[]])
        plan.assert_called_once_with(refresh=True)
        fetch.assert_called_once()
        self.assertEqual(another.status()['sources']['NBA results']['detail']['rows'],2)

    def test_optional_history_source_failure_does_not_prevent_other_methods_from_running(self):
        from sports_analytics.backtesting_service import BacktestingService
        updater=HistoryUpdater(self.data,self.root,now=lambda:NOW)
        self.addCleanup(updater.stop)
        available=Event()
        def run(**_):
            self.assertIs(updater.status()['sources']['NBA team']['error'],None)
            available.set()
            return {'run_id':'fixture'}
        jobs={'NBA team':Mock(return_value={'rows':4}),
              'NBA EPA event inputs':Mock(side_effect=DataSourceError('Feed has not published'))}
        service=BacktestingService(self.root/'reports',self.data,history_updater=updater)
        with patch.object(updater,'plan',return_value=jobs),patch.object(service,'run',side_effect=run):
            job=service.start(sport='NBA',group='game-outcome',key='ppp')
            self.assertTrue(available.wait(5))
            thread_deadline=monotonic()+5
            while service.progress(job)['state']=='running' and monotonic()<thread_deadline:sleep(.01)
        result=service.progress(job)
        self.assertEqual(result['state'],'completed')
        self.assertIn('NBA EPA event inputs',result['message'])

    def test_current_college_result_feeds_expire_and_archive_stays_offline(self):
        college=NcaafModelData(self.root/'college',client=Mock())
        path=college.directory/'raw/games.json';path.parent.mkdir(parents=True)
        path.write_text('[{"id":1}]')
        old=NOW.timestamp()-600;os.utime(path,(old,old))
        with patch('sports_analytics.history_freshness.datetime') as clock, patch.object(college,'_request',return_value=[{'id':1},{'id':2}]) as request:
            clock.now.return_value=NOW
            self.assertEqual(len(college._raw('games.json','/games',{'year':2026},False)),2)
            request.assert_called_once()
            request.reset_mock()
            college._raw('games.json','/games',{'year':2025},False)
            request.assert_not_called()

    def test_college_market_inputs_survive_quota_and_reuse_expired_csvs(self):
        client=Mock()
        client.json.side_effect=DataSourceRateLimit('Quota',retry_after=900)
        college=NcaafModelData(self.root/'college',client=client)
        college.directory.mkdir()
        (college.directory/'schools.json').write_text(json.dumps([{'school':school} for school in ('Home','Away')]))
        start='2026-11-15T17:00:00Z'
        for year in (2024,2025,2026):
            path=college.team_path(year,'Home')
            path.write_text(f'game_id,team,event_date\n{year},Home,{year}-10-01\n{year},Away,{year}-10-01\n')
            os.utime(path,(100,100))
            for school in ('Home','Away'):
                college.player_path(year,school).touch()
                college.player_team_path(year,school).touch()
        snapshot=dict(commence_time=start,home_team='Home',away_team='Away')
        with patch.dict(os.environ,{'CFBD_API_KEY':'fixture'}), \
                patch('sports_analytics.ncaaf_model_data.monotonic',return_value=100):
            schools,frame,notices=college.forecast_teams(('Home','Away'),start)
            self.assertEqual(schools,['Home','Away'])
            self.assertEqual(frame.groupby('team').game_id.nunique().to_dict(),{'Away':3,'Home':3})
            self.assertTrue(any('HTTP 429' in notice for notice in notices))
            self.assertEqual(college.forecast_players(snapshot,[],team_totals=True),[])
            college.forecast_teams(('Home','Away'),start)
            client.json.assert_called_once()
        with patch.dict(os.environ,{'CFBD_API_KEY':'fixture'}), \
                patch('sports_analytics.ncaaf_model_data.monotonic',return_value=1001):
            college.forecast_teams(('Home','Away'),start)
        self.assertEqual(client.json.call_count,2)

    def test_college_market_player_history_reads_exact_observations_from_saved_opponent_boxes(self):
        from models.Player_Stats.Weighted_Historical_Performance.historical_data import PlayerHistoryRepository
        college=NcaafModelData(self.root/'college')
        raw=college.directory/'raw';raw.mkdir(parents=True)
        (college.directory/'schools.json').write_text(json.dumps([{'school':'Home','mascot':'Tigers'}]))
        played=dict(id=11,season=2026,homeTeam='Home',awayTeam='Another',startDate='2026-11-14T18:00:00Z',completed=True)
        scheduled=dict(played,id=12,completed=False)
        (raw/'games_2026_another.json').write_text(json.dumps([played,scheduled]))
        types=[dict(name='YDS',athletes=[dict(id='42',name='Test Player',stat='111')])]
        sides=[dict(team='Home',categories=[dict(name='passing',types=types)])]
        (raw/'players_2026_another.json').write_text(json.dumps([dict(id=11,teams=sides),dict(id=12,teams=sides)]))
        repo=PlayerHistoryRepository(root=self.root/'players',college_directory=college.directory)
        with patch('requests.sessions.Session.request',side_effect=AssertionError('Cache must be offline')):
            with self.assertRaisesRegex(DataSourceError,'No saved player history'):
                repo.load('NCAAF','2026-11-21T18:00:00Z',['Home Tigers'])
            actual=repo.load('NCAAF','2026-11-21T18:00:00Z',['Home Tigers'],include_opponent_cache=True)
        self.assertEqual(actual.game_id.tolist(),['11'])
        self.assertEqual(actual.entity_id.tolist(),['42'])
        self.assertEqual(actual.passing_yards.tolist(),[111.0])
        self.assertEqual(actual.available_at.tolist(),[pd.Timestamp('2026-11-15T02:00:00Z')])
        self.assertFalse(college.player_path(2026,'Home').exists())

    def test_espn_college_backfill_preserves_paired_boxes_and_leaves_ppa_missing(self):
        from sports_analytics.ncaaf_espn_history import attach_archived_ppa, prepare_espn
        college=NcaafModelData(self.root/'college')
        raw=college.directory/'raw';raw.mkdir(parents=True)
        (college.directory/'schools.json').write_text(json.dumps([{'school':'Home','id':1},{'school':'Away','id':2}]))
        competition=dict(id='11',date='2026-11-14T18:00:00Z',status={'type':{'completed':True}},
                         competitors=[dict(id='1',homeAway='home',score='28',team={'location':'Home'}),
                                      dict(id='2',homeAway='away',score='17',team={'location':'Away'})])
        header=dict(id='11',season={'year':2026,'type':2},week=12,competitions=[competition])
        statistics=[dict(name='completionAttempts',displayValue='19/30'),dict(name='rushingAttempts',displayValue='25')]
        players=[dict(team={'id':'1'},statistics=[dict(name='passing',keys=['completions/passingAttempts','passingYards'],
                    athletes=[dict(athlete={'id':'42','displayName':'Test Player'},stats=['19/30','205'])])])]
        boxes=dict(teams=[dict(team={'id':str(team)},statistics=statistics) for team in (1,2)],players=players)
        (raw/'espn_box_11.json').write_text(json.dumps(dict(header=header,boxscore=boxes)))
        for year in (2024,2025,2026):
            events=[dict(id='11',competitions=[competition])] if year==2026 else []
            (raw/f'espn_schedule_{year}_1_2.json').write_text(json.dumps(events))
            (raw/f'espn_schedule_{year}_1_3.json').write_text('[]')
        with patch('requests.sessions.Session.request',side_effect=AssertionError('Cached backfill must stay offline')):
            messages=prepare_espn(college,['Home'],'2026-11-21T18:00:00Z',cached_only=True)
        self.assertIn('1 paired games, 1 player rows',messages[-1])
        team_games=college.team_frames()
        self.assertEqual(team_games.offensive_plays.tolist(),[55,55])
        self.assertEqual(team_games.defensive_plays.tolist(),[55,55])
        self.assertTrue(team_games.off_ppa.isna().all())
        self.assertTrue(team_games.def_ppa.isna().all())
        player=pd.read_csv(college.player_path(2026,'Home')).iloc[0]
        self.assertEqual((player.attempts,player.completions,player.passing_yards),(30,19,205))
        denominators=college.player_team_frames()
        self.assertEqual(denominators.attempts.tolist(),[30,30])
        official=team_games.drop(columns=['history_source']).assign(off_ppa=.2,def_ppa=.2)
        official.to_csv(college.team_path(2026,'Away'),index=False)
        self.assertEqual(college.team_frames().off_ppa.tolist(),[.2,.2])
        advanced=dict(gameId=11,team='Home',opponent='Away',offense=dict(plays=54,ppa=.2,totalPPA=10.8),
                      defense=dict(plays=52,ppa=-.1,totalPPA=-5.2))
        (raw/'advanced_2026_fixture.json').write_text(json.dumps([advanced]))
        archive=self.root/'ppa.csv'
        archive.write_text('game_id,pos_team,size,mean,sum\n11,Home,54,0.2,10.8\n11,Away,52,-0.1,-5.2\n')
        attach_archived_ppa(college,['Home'],2026,archive)
        restored=pd.read_csv(college.team_path(2026,'Home')).set_index('team')
        self.assertEqual((restored.loc['Home','offensive_plays'],restored.loc['Home','defensive_plays']),(54,52))
        self.assertEqual((restored.loc['Home','off_ppa'],restored.loc['Home','def_ppa']),(.2,-.1))
        self.assertEqual(college.team_frames().off_ppa.tolist(),[.2,.2])
        archive.write_text('game_id,pos_team,size,mean,sum\n11,Home,54,0.3,16.2\n11,Away,52,-0.1,-5.2\n')
        with self.assertRaisesRegex(DataSourceError,'Archived PPA differs'):
            attach_archived_ppa(college,['Home'],2026,archive)
        new = dict(competition, id='12', date='2026-11-21T18:00:00Z')
        new_header = dict(header, id='12', competitions=[new])
        (raw/'espn_box_12.json').write_text(json.dumps(dict(header=new_header,boxscore=boxes)))
        (raw/'espn_schedule_2026_1_2.json').write_text(json.dumps(
            [dict(id='11',competitions=[competition]),dict(id='12',competitions=[new])]))
        with patch('requests.sessions.Session.request',side_effect=AssertionError('Cached backfill must stay offline')):
            prepare_espn(college,['Home'],'2026-11-22T18:00:00Z',cached_only=True,append_finals=True)
            prepare_espn(college,['Home'],'2026-11-22T18:00:00Z',cached_only=True,append_finals=True)
        team = pd.read_csv(college.team_path(2026,'Home'))
        self.assertEqual(team.game_id.tolist(),[11,11,12,12])
        self.assertEqual(team.loc[team.game_id.eq(11),'off_ppa'].round(1).tolist(),[.2,-.1])
        self.assertTrue(team.loc[team.game_id.eq(12),'off_ppa'].isna().all())
        self.assertEqual(pd.read_csv(college.player_path(2026,'Home')).game_id.tolist(),[11,12])

    def test_college_refresh_waits_for_games_and_retries_missing_final_statistics(self):
        from sports_analytics.ncaaf_model_data import school_token
        college=NcaafModelData(self.root/'college')
        school='Test School';token=school_token(school)
        paths=[college.team_path(2026,school),college.player_path(2026,school),
               college.directory/f'player_team_games_2026_{token}.csv']
        for path in paths:
            path.parent.mkdir(parents=True,exist_ok=True);path.write_text('game_id\n1\n')
        schedule=college.directory/'raw'/f'games_2026_{token}.json'
        schedule.parent.mkdir(parents=True)
        schedule.write_text(json.dumps([dict(id=1,completed=True,startDate='2026-11-07T18:00Z'),
                                       dict(id=2,completed=False,startDate='2026-11-14T18:00Z')]))
        os.utime(schedule,(NOW.timestamp(),NOW.timestamp()))
        self.assertFalse(HistoryUpdater.college_due(college,school,2026,NOW))
        self.assertTrue(HistoryUpdater.college_due(college,school,2026,NOW+timedelta(days=1,hours=5)))

    def test_new_final_flows_through_background_cycle_into_shared_history(self):
        updater=HistoryUpdater(self.data,self.root,now=lambda:NOW);self.addCleanup(updater.stop)
        query=Query('NBA',2026,'player')
        frame=pd.DataFrame(dict(game_id=['one'],entity_id=['p'],event_date=pd.to_datetime(['2026-11-12T01:00Z'],utc=True),
            position=['G'],matchup=['A @ B'],value=[10]))
        def update():
            result=self.data.load(query,refresh=True)
            return {'rows':len(result.frame)}
        with patch.object(updater,'plan',return_value={'NBA results':update}),patch('sports_analytics.service.fetch',return_value=frame):
            updater.tick()
        new=pd.concat([frame,frame.assign(game_id='two',value=1)],ignore_index=True)
        with patch.object(updater,'plan',return_value={'NBA results':update}),patch('sports_analytics.service.fetch',return_value=new):
            updater.tick()
        self.assertEqual(self.data.cached(self.data.key(query)).frame.game_id.tolist(),['one','two'])
        self.assertEqual(updater.status()['sources']['NBA results']['detail']['rows'],2)

    def test_fixed_quote_cutoff_uses_revised_inputs_in_both_memory_and_disk_cache(self):
        frame=pd.DataFrame({'game_id':['one'],'value':[10.]})
        source=SimpleNamespace(directory=self.root,prepare=Mock(return_value=(frame,[])))
        model=PPPModel();model.predict=Mock(side_effect=[
            PPPForecast('BAL','CLE',25,21,10,14,{}),PPPForecast('BAL','CLE',18,24,10,14,{})])
        service=PPPMarketService(source,model)
        snapshot=dict(home_team='Baltimore Ravens',away_team='Cleveland Browns',
            pulled_at='2026-11-13T17:00:00Z',commence_time='2026-11-14T00:00:00Z')
        first=service.forecast(snapshot)
        self.assertIs(service.forecast(snapshot),first)
        source.prepare.return_value=(frame.assign(value=2.),[])
        second=service.forecast(snapshot)
        self.assertNotEqual(first.home_mean,second.home_mean)
        self.assertEqual(model.predict.call_count,2)
        restored=PPPMarketService(source,model).forecast(snapshot)
        self.assertEqual(restored.home_mean,second.home_mean)
        self.assertEqual(model.predict.call_count,2)

    def test_database_revision_is_seen_through_nba_service_attribute(self):
        path=self.root/'history.sqlite3';path.write_text('one')
        source=SimpleNamespace(data=SimpleNamespace(service=SimpleNamespace(path=path)))
        before=forecast_revision(source,'NBA');path.write_text('updated history')
        self.assertNotEqual(before,forecast_revision(source,'NBA'))

    def test_revisions_include_pace_play_by_play_and_nba_epa_state_statistics(self):
        pbp=self.root/'raw';pbp.mkdir()
        source=SimpleNamespace(data=SimpleNamespace(directory=self.root),repository=SimpleNamespace(pbp_root=pbp))
        before=forecast_revision(source,'NFL')
        (pbp/'play_by_play_2026.csv').write_text('new data')
        self.assertNotEqual(before,forecast_revision(source,'NFL'))
        before=forecast_revision(source,'NBA')
        (self.root/'state_statistics_2026.npz').write_bytes(b'new version')
        self.assertNotEqual(before,forecast_revision(source,'NBA'))

    def test_public_result_cache_updates_final_availability_and_rejects_truncation(self):
        query=Query('NBA',2026,'player')
        frame=pd.DataFrame(dict(game_id=['one','two'],entity_id=['p','p'],
            event_date=pd.to_datetime(['2026-11-12T01:00Z','2026-11-13T16:00Z'],utc=True),
            position=['G','G'],matchup=['A @ B']*2,value=[10,20]))
        with patch('sports_analytics.service.fetch',return_value=frame):
            initial=self.data.load(query,refresh=True)
        self.assertTrue((initial.frame.available_at<=pd.Timestamp(initial.fetched_at)).all())
        with patch('sports_analytics.service.fetch',return_value=frame.iloc[:1].copy()):
            failed=self.data.load(query,refresh=True)
        self.assertEqual(failed.status,'stale cache')
        self.assertEqual(len(self.data.cached(self.data.key(query)).frame),2)

        fallback=frame.iloc[:1].assign(game_id=['alternate-id'])
        fallback.attrs['source']='Fallback source'
        with patch('sports_analytics.service.active_season',return_value=2026), \
             patch('sports_analytics.service.fetch',return_value=fallback):
            failed=self.data.load(query,refresh=True)
        self.assertEqual(failed.status,'stale cache')
        self.assertEqual(failed.frame.game_id.tolist(),['one','two'])

    def test_nfl_schedule_outage_cannot_publish_undated_box_scores(self):
        from sports_analytics.data import NFL_SCHEDULE, NFL_SCHEDULE_MIRROR, load_nfl
        boxes = SimpleNamespace(text='season_type,week,game_id,team,opponent_team\nREG,1,2026_01_BAL_CLE,BAL,CLE\n')
        schedule = SimpleNamespace(text='game_id,gameday,away_team,home_team,away_score,home_score\n'
                                       '2026_01_BAL_CLE,2026-09-12,BAL,CLE,27,20\n')
        client = Mock()
        def get(url):
            if url == NFL_SCHEDULE:
                raise DataSourceError('Schedule release unavailable')
            return schedule if url == NFL_SCHEDULE_MIRROR else boxes
        client.get.side_effect = get
        query = Query('NFL', 2026, 'team')
        frame = load_nfl(query, client)
        self.assertEqual(frame.event_date.iloc[0], pd.Timestamp('2026-09-12', tz='UTC'))
        self.assertEqual((frame.pf.iloc[0], frame.pa.iloc[0]), (27, 20))
        with patch('sports_analytics.service.fetch',return_value=frame):
            self.data.load(query, refresh=True)
        schedule.text = schedule.text.replace('2026-09-12', '')
        with patch('sports_analytics.service.fetch',side_effect=lambda q:load_nfl(q,client)):
            retained = self.data.load(query, refresh=True)
        self.assertEqual(retained.status, 'stale cache')
        self.assertEqual(retained.frame.event_date.iloc[0], pd.Timestamp('2026-09-12', tz='UTC'))

    def test_nfl_prepared_cache_checks_for_new_finals_even_within_the_ttl(self):
        from sports_analytics.nfl_model_data import NflModelData, VERSION
        year=active_season('NFL')
        prepared=self.root/f'team_games_{year}.csv'
        prepared.write_text('game_id\nold\n')
        prepared.with_suffix('.manifest.json').write_text(json.dumps(dict(version=VERSION,
            prepared_at=datetime.now(timezone.utc).isoformat())))
        schedule=self.root/'games.csv'
        pd.DataFrame(dict(game_id=['old','new','preseason'],season=[year]*3,result=[1,-2,3],
                          game_type=['REG','REG','PRE'])).to_csv(schedule,index=False)
        data=NflModelData(self.root)
        with patch.object(data,'_source',side_effect=lambda name,*_:schedule if name=='games.csv' else prepared), \
             patch('sports_analytics.nfl_model_data.aggregate_team_games',return_value=pd.DataFrame(dict(game_id=['old']))) as aggregate:
            with self.assertRaisesRegex(DataSourceError,'missing completed games'):
                data.prepare([year])
        aggregate.assert_called_once()
        self.assertEqual(prepared.read_text(),'game_id\nold\n')

    def test_repeated_checks_retain_the_first_time_a_result_was_observed(self):
        from sports_analytics.history_freshness import retain_first_availability
        first=pd.DataFrame(dict(game_id=['g'],entity_id=['p'],available_at=pd.to_datetime(['2026-11-13T17:00Z'],utc=True)))
        newer=first.assign(available_at=pd.Timestamp('2026-11-13T17:05Z'))
        actual=retain_first_availability(newer,first,['game_id','entity_id'])
        self.assertEqual(actual.available_at.iloc[0],first.available_at.iloc[0])

    def test_current_nba_epa_cannot_silently_fall_back_to_only_old_archives(self):
        from models.Game_Outcome.EPA.nba_epa_training import NBAEPAData
        from models.Game_Outcome.EPA.nba_epa_data import archive_source
        from sports_analytics.history_freshness import active_season
        year=active_season('NBA')
        data=NBAEPAData(self.root/'epa',self.data)
        for kind in ('possessions','play_by_play'):
            path=data.directory/'raw'/archive_source(kind,year-1)[0]
            path.parent.mkdir(parents=True,exist_ok=True);path.touch()
        with patch.object(data,'_season',return_value=SimpleNamespace(quality={'reconciled_games':10,'quarantined_games':0})):
            with self.assertRaisesRegex(DataSourceError,'current estimates require current-season'):
                data.prepare([year-1,year])

    def test_missing_published_college_final_does_not_replace_valid_history(self):
        from sports_analytics.history_freshness import active_season
        year=active_season('NCAAF')
        college=NcaafModelData(self.root/'college',client=Mock())
        destination=college.team_path(year,'Test School')
        destination.parent.mkdir(parents=True);destination.write_text('game_id\nold\n')
        old=datetime.now(timezone.utc).timestamp()-600;os.utime(destination,(old,old))
        def raw(name,endpoint,params,refresh):
            return [dict(id='new',completed=True)] if endpoint=='/games' else [dict(id='old')]
        with patch.object(college,'resolve_school',return_value='Test School'),patch.object(college,'_raw',side_effect=raw),\
             patch('sports_analytics.ncaaf_model_data.seasons_for_start',return_value=[year]),\
             patch('sports_analytics.ncaaf_model_data.aggregate_games',return_value=pd.DataFrame({'game_id':['old']})):
            with self.assertRaisesRegex(DataSourceError,'team statistics for completed games'):
                college.prepare_team('Test School',datetime.now(timezone.utc).isoformat())
        self.assertEqual(destination.read_text(),'game_id\nold\n')


if __name__=='__main__':main()

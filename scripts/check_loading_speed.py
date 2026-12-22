"""Slow-source regressions: local navigation, refresh accuracy and independent reads."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime,timedelta,timezone
from pathlib import Path
import sys
import tempfile
from threading import Event
from time import perf_counter, sleep
from types import SimpleNamespace
from unittest import TestCase,main
from unittest.mock import Mock,patch

import pandas as pd

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from sports_analytics.data import DataSourceError,Query
from sports_analytics.service import DataService
from sports_analytics.schedule import ScheduleService
from app.dashboard import create_app
from sports_analytics.polymarket import GAMMA,PolymarketService
from app.sections.exchanges.kalshi_view import team_aliases,team_identity
from app.sections.markets.market_view import NBA_LOGO_FILES,NFL_LOGO_FILES,NCAAF_LOGO_FILES
import check_kalshi as kalshi_fixtures
import check_polymarket as polymarket_fixtures
from check_dashboard_efficiency import post


class LoadingSpeedChecks(TestCase):
    def setUp(self):
        temporary=tempfile.TemporaryDirectory();self.addCleanup(temporary.cleanup)
        self.root=Path(temporary.name)

    def queue(self,service):
        self.addCleanup(service._refresh.shutdown,wait=True)

    def history(self):
        service=DataService(self.root/'sports.sqlite3');self.queue(service)
        query=Query('NBA',2025,'player')
        frame=pd.DataFrame(dict(entity_id=['1'],entity_name=['Player One'],position=['G'],matchup=['A @ B'],
            team=['A'],opponent=['B'],game_id=['001'],pts=[25.],event_date=pd.to_datetime(['2025-10-20'],utc=True)))
        with patch('sports_analytics.service.fetch',return_value=frame):service.load(query,refresh=True)
        with service.connect() as db:db.execute('UPDATE datasets SET fetched_at=?',('2020-01-01T00:00:00+00:00',))
        return service,query,frame

    def test_history_renders_old_local_data_then_updates_without_waiting_or_repeated_downloads(self):
        service,query,frame=self.history();entered,release=Event(),Event()
        def slow(*args):
            entered.set()
            if not release.wait(5):raise AssertionError('Source was not released')
            return frame.assign(pts=40.)
        app=create_app(service=service)
        cb=next(m['callback'].__wrapped__ for m in app.callback_map.values() if m.get('callback') and m['callback'].__wrapped__.__name__=='load_data')
        with patch('sports_analytics.service.fetch',side_effect=slow) as source:
            try:
                start=perf_counter()
                with patch('app.sections.historical.callbacks.ctx',SimpleNamespace(triggered_id='workspace-page')):
                    first=cb(0,0,'NBA',2025,'player','regular',None,None,'historical',None,'#historical-player')
                elapsed=perf_counter()-start
                self.assertLess(elapsed,1);self.assertTrue(entered.wait(2));self.assertTrue(first[4])
                for _ in range(5):
                    cached=service.load(query,local_first=True)
                    self.assertEqual(cached.frame.pts.iloc[0],25.);self.assertIn('background',cached.notice)
                source.assert_called_once_with(query)
            finally:release.set()
            service._refresh.shutdown(wait=True)
            with patch('app.sections.historical.callbacks.ctx',SimpleNamespace(triggered_id='historical-cache-poll')):
                second=cb(0,0,'NBA',2025,'player','regular',None,None,'historical',first[0],'#historical-player',1)
        self.assertFalse(second[4]);self.assertNotEqual(first[0]['revision'],second[0]['revision'])
        self.assertEqual(service.read(second[0]['key']).frame.pts.iloc[0],40.)
        print(f'Historical cached page: {1000*elapsed:.1f} ms while source was blocked.')

    def test_first_history_visit_returns_while_download_is_blocked_and_polls_once(self):
        service,query,frame=self.history()
        with service.connect() as db:db.execute('DELETE FROM datasets')
        entered,release=Event(),Event()
        def slow(*args):
            entered.set()
            if not release.wait(5):raise AssertionError('Source was not released')
            return frame
        app=create_app(service=service)
        cb=next(m['callback'].__wrapped__ for m in app.callback_map.values() if m.get('callback') and m['callback'].__wrapped__.__name__=='load_data')
        def load(previous=None):
            with patch('app.sections.historical.callbacks.ctx',SimpleNamespace(triggered_id='historical-cache-poll')):
                return cb(0,0,'NBA',2025,'player','regular',None,None,'historical',previous,'#historical-player',1)
        with patch('sports_analytics.service.fetch',side_effect=slow) as source:
            try:
                started=perf_counter();first=load();elapsed=perf_counter()-started
                self.assertLess(elapsed,1)
                self.assertIsNone(first[0]);self.assertTrue(first[4]);self.assertTrue(entered.wait(2))
                for _ in range(3):self.assertTrue(load()[4])
                source.assert_called_once_with(query)
            finally:release.set()
            service._refresh.tasks.join()
            ready=load()
        self.assertFalse(ready[4]);self.assertIsNotNone(ready[0])
        self.assertEqual(service.read(ready[0]['key']).frame.pts.iloc[0],25.)
        print(f'First historical visit: {1000*elapsed:.1f} ms while initial download was blocked.')

    def test_cold_history_source_failure_stops_pending_and_refresh_can_retry(self):
        service=DataService(self.root/'cold.sqlite3');self.queue(service)
        query=Query('NBA',2025,'player')
        release=Event()

        def unavailable(_):
            if not release.wait(5):
                raise AssertionError('Source was not released')
            raise DataSourceError('Source offline')

        with patch('sports_analytics.service.fetch',side_effect=unavailable) as source:
            try:
                self.assertEqual(service.load(query,local_first=True).status,'loading cache')
            finally:
                release.set()
            service._refresh.tasks.join()
            with self.assertRaisesRegex(DataSourceError,'Source offline'):service.load(query,local_first=True)
            source.assert_called_once_with(query)
        frame=pd.DataFrame(dict(entity_id=['1'],position=['G'],matchup=['A @ B'],game_id=['001'],pts=[20],
                                event_date=pd.to_datetime(['2025-10-20'],utc=True)))
        with patch('sports_analytics.service.fetch',return_value=frame) as source:
            refreshed=service.load(query,refresh=True,local_first=True)
            self.assertEqual(refreshed.status,'downloaded')
            cached=service.load(query,local_first=True)
            self.assertEqual(cached.status,'cached')
            self.assertEqual(cached.frame.pts.tolist(),[20])
            self.assertEqual(cached.revision,refreshed.revision)
            source.assert_called_once_with(query)

    def test_nba_shows_selected_season_while_older_saved_games_load(self):
        service, query, frame = self.history()
        frame = frame.assign(sport='NBA', season=2025, week=None)
        older = Query('NBA', 2024, 'player')
        old_frame = frame.assign(pts=10., season=2024, game_id='older', event_date=pd.to_datetime(['2024-10-20'],utc=True))
        with patch('sports_analytics.service.fetch',side_effect=[frame, old_frame]):
            selected = service.load(query,refresh=True)
            archive = service.load(older,refresh=True)
        entered, release = Event(), Event()
        cached = service.cached
        def held_archive(key):
            if key == archive.key:
                entered.set()
                if not release.wait(5):
                    raise AssertionError('Archive was not released')
            return cached(key)

        app = create_app(service=service)
        values = {'workspace-page':'historical', 'sport':'NBA', 'market-url':'#historical-player',
                  'dataset':dict(key=selected.key, revision=selected.revision, sport='NBA', kind='player',
                                 season=2025, phase='regular'), 'entity':'1', 'metric':'pts',
                  'window':5, 'historical-range':'all', 'historical-all-poll':0}
        with patch.object(service,'cached',side_effect=held_archive):
            try:
                partial = post(app,'analyze',values,'nav-historical.data')
                self.assertTrue(partial['sideUpdate']['historical-all-job']['data']['pending'])
                self.assertEqual([r['pts'] for r in partial['response']['game-log']['data']], [25.])
                self.assertIn('Showing the selected season',partial['response']['trend']['figure']['layout']['meta']['range_status'])
                values['historical-all-job'] = partial['sideUpdate']['historical-all-job']['data']
                self.assertTrue(entered.wait(2))
                self.assertEqual(post(app,'analyze',values,'historical-all-poll.n_intervals'), {})
                self.assertEqual(sum(c.args == (archive.key,) for c in service.cached.call_args_list), 1)
            finally:
                release.set()
            deadline = perf_counter() + 5
            while perf_counter() < deadline:
                full = post(app,'analyze',values,'historical-all-poll.n_intervals')
                if full.get('response'):
                    break
                sleep(.01)
            self.assertFalse(full['sideUpdate']['historical-all-job']['data']['pending'])
            self.assertEqual([r['pts'] for r in full['response']['game-log']['data']], [25., 10.])
            self.assertEqual(full['response']['trend']['figure']['layout']['meta']['range_status'], '')

    def test_refresh_failure_preserves_original_timestamp_backs_off_and_manual_refresh_bypasses_it(self):
        service,query,frame=self.history()
        with patch('sports_analytics.service.fetch',side_effect=DataSourceError('Offline')) as source:
            service.load(query,local_first=True)
            service._refresh.shutdown(wait=True)
            for _ in range(4):
                result=service.load(query,local_first=True)
                self.assertEqual(result.status,'stale cache');self.assertIn('Offline',result.notice)
                self.assertEqual(result.fetched_at,'2020-01-01T00:00:00+00:00')
            self.assertEqual(source.call_count,1)
        with patch('sports_analytics.service.fetch',return_value=frame.assign(pts=33.)) as source:
            refreshed=service.load(query,refresh=True,local_first=True)
        source.assert_called_once_with(query);self.assertEqual(refreshed.frame.pts.iloc[0],33.)

    def test_kalshi_cached_quotes_return_immediately_and_refresh_once_without_changing_timestamps(self):
        fixture=kalshi_fixtures.KalshiChecks();fixture.setUp();self.addCleanup(fixture.doCleanups)
        service=fixture.service;self.queue(service)
        first=service.quotes(fixture.game);fixture.clock+=timedelta(seconds=3);service.background=True
        entered,release=Event(),Event();original=fixture.client.json.side_effect
        def slow(*args,**kwargs):
            entered.set()
            if not release.wait(5):raise AssertionError('Kalshi source was not released')
            result=original(*args,**kwargs)
            for event in result.get('events',[]):
                for row in event.get('markets',[]):row['yes_ask_dollars']='0.65'
            return result
        fixture.client.reset_mock();fixture.client.json.side_effect=slow
        try:
            start=perf_counter();cached=service.quotes(fixture.game);elapsed=perf_counter()-start
            self.assertLess(elapsed,1);self.assertTrue(entered.wait(2))
            self.assertEqual(cached['rows'],[dict(row,quote_stale=True,quote_fetched_at=first['fetched_at'])
                                             for row in first['rows']])
            self.assertEqual(cached['fetched_at'],first['fetched_at'])
            self.assertTrue(cached['updating'])
            self.assertIn('background',' '.join(cached['notices']))
            for _ in range(4):service.quotes(fixture.game)
            self.assertEqual(fixture.client.json.call_count,1)
        finally:release.set()
        service._refresh.shutdown(wait=True)
        updated=service.quotes(fixture.game)
        self.assertEqual(updated['rows'][0]['yes_ask'],.65);self.assertFalse(updated['updating'])
        self.assertFalse(any(row.get('quote_stale') for row in updated['rows']))
        print(f'Kalshi cached quotes: {1000*elapsed:.1f} ms while source was blocked.')

    def test_polymarket_reuses_discovery_after_clock_changes_and_process_restart(self):
        fixture=polymarket_fixtures.PolymarketChecks();fixture.setUp();self.addCleanup(fixture.doCleanups)
        service=fixture.service;self.queue(service)
        first=service.games('NBA');gets=fixture.client.json.call_count
        fixture.clock+=timedelta(seconds=30)
        self.assertEqual(service.games('NBA')['games'],first['games'])
        self.assertEqual(fixture.client.json.call_count,gets)
        restarted=PolymarketService(service.directory,service.archive,fixture.client,now=lambda:fixture.clock)
        self.queue(restarted);fixture.client.reset_mock()
        self.assertEqual(restarted.games('NBA')['games'],first['games']);fixture.client.json.assert_not_called()
        # Broad cached request bounds never include games outside the exact window.
        service.games('NBA',refresh=True);self.assertTrue(fixture.client.json.called)

    def test_polymarket_quotes_are_local_first_and_unrelated_requests_do_not_share_http_lock(self):
        fixture=polymarket_fixtures.PolymarketChecks();fixture.setUp();self.addCleanup(fixture.doCleanups)
        service=fixture.service;self.queue(service);game=fixture.game()
        first=service.quotes(game);fixture.clock+=timedelta(seconds=3);service.background=True
        entered,release=Event(),Event();original=fixture.client.session.post.side_effect
        def slow(*args,**kwargs):
            entered.set()
            if not release.wait(5):raise AssertionError('Polymarket books were not released')
            return original(*args,**kwargs)
        fixture.client.session.post.reset_mock();fixture.client.session.post.side_effect=slow
        try:
            start=perf_counter();cached=service.quotes(game);elapsed=perf_counter()-start
            self.assertLess(elapsed,1);self.assertTrue(entered.wait(2));self.assertEqual(cached['fetched_at'],first['fetched_at'])
            self.assertTrue(cached['updating'])
            self.assertIn('background',' '.join(cached['notices']))
            with ThreadPoolExecutor(max_workers=1) as pool:
                other=pool.submit(service._request,GAMMA+'/sports',{'independent':True})
                self.assertIsInstance(other.result(timeout=1)['data'],list)
            for _ in range(3):service.quotes(game)
            self.assertEqual(fixture.client.session.post.call_count,1)
        finally:release.set()
        service._refresh.shutdown(wait=True)
        updated=service.quotes(game)
        self.assertGreater(updated['fetched_at'],first['fetched_at']);self.assertFalse(updated['updating'])
        print(f'Polymarket cached quotes: {1000*elapsed:.1f} ms while source was blocked.')

    def test_saved_schedule_appears_before_background_daily_updates_finish(self):
        service=ScheduleService(self.root/'schedule.sqlite3');self.queue(service)
        now=datetime(2026,10,24,20,tzinfo=timezone.utc)
        with patch('sports_analytics.schedule.HttpClient.json',return_value={'events':[]}):service.load('NFL',7,now=now)
        service.background=True;now+=timedelta(minutes=6);entered,release=Event(),Event()
        def slow(*args,**kwargs):
            entered.set()
            if not release.wait(5):raise AssertionError('Schedule source was not released')
            return {'events':[]}
        with patch('sports_analytics.schedule.HttpClient.json',side_effect=slow):
            try:
                start=perf_counter();result=service.load('NFL',7,now=now);elapsed=perf_counter()-start
                self.assertLess(elapsed,1);self.assertTrue(entered.wait(2));self.assertTrue(result.updating)
            finally:release.set()
            service._refresh.shutdown(wait=True)
        with patch('sports_analytics.schedule.HttpClient.json',side_effect=AssertionError('Use updated local dates')):
            self.assertFalse(service.load('NFL',7,now=now).updating)
        print(f'Cached weekly schedule: {1000*elapsed:.1f} ms while source was blocked.')

    def test_fanduel_opens_saved_game_while_first_schedule_download_is_pending(self):
        schedule = ScheduleService(self.root/'schedule.sqlite3')
        self.queue(schedule)
        markets = Mock()
        stamp = '2026-11-23T00:00:00Z'
        markets.history.return_value = [dict(game_id='123', pulled_at=stamp, commence_time=stamp,
                                             home_team='Boston Celtics', away_team='Sacramento Kings')]
        app = create_app(service=Mock(path=self.root/'cache.sqlite3'),
                         schedule_service=schedule, nba_market_service=markets)
        route = '#nba-game-123'
        values = {'workspace-page':'market', 'sport':'NBA', 'market-url':route, 'market-days':7,
                  'market-schedule':[], 'market-timer':0,
                  'nav-market-active':dict(v=1, page='market', sport='NBA'),
                  'nav-market':dict(v=1, page='market', sport='NBA', hash=route)}
        entered, release = Event(), Event()

        def held_feed(*args, **kwargs):
            entered.set()
            if not release.wait(5):
                raise AssertionError('Schedule source was not released')
            return {'events': []}

        with patch('sports_analytics.schedule.HttpClient.json', side_effect=held_feed) as feed:
            try:
                first = post(app, 'upcoming_games', values, 'nav-market-active.data')['response']
                scope = first['market-schedule-scope']['data']
                self.assertTrue(scope['pending'])
                self.assertTrue(entered.wait(2))
                markets.latest.assert_not_called()
                values['market-schedule'] = first['market-schedule']['data']
                values['market-schedule-scope'] = scope
                detail = post(app, 'open_game', values, 'market-schedule.data')['response']
                self.assertEqual(detail['market-snapshot']['value'], stamp)
                self.assertEqual(detail['market-detail-context']['data']['id'], '123')
                pending = post(app, 'upcoming_games', values, 'market-timer.n_intervals')['response']
                self.assertNotIn('market-schedule', pending)
            finally:
                release.set()
                schedule._refresh.tasks.join()
            completed = post(app, 'upcoming_games', values, 'market-timer.n_intervals')['response']
            self.assertFalse(completed['market-schedule-scope']['data']['updating'])
            self.assertIn('No upcoming games found', str(completed['market-games']['children']))
            self.assertEqual(feed.call_count, 8)

    def test_uncached_schedule_failure_ends_loading_without_repeating_requests(self):
        schedule = ScheduleService(self.root/'schedule.sqlite3')
        self.queue(schedule)
        now = datetime(2026, 11, 22, 18, tzinfo=timezone.utc)
        with patch('sports_analytics.schedule.HttpClient.json', side_effect=DataSourceError('Offline')) as feed:
            schedule.load('NBA', 7, now=now, local_first=True)
            schedule._refresh.tasks.join()
            with self.assertRaisesRegex(DataSourceError, 'Upcoming games could not be loaded'):
                schedule.load('NBA', 7, now=now, local_first=True)
            self.assertEqual(feed.call_count, 8)

    def test_manual_schedule_refresh_returns_saved_data_while_the_feed_is_blocked(self):
        service = ScheduleService(self.root / 'schedule.sqlite3')
        self.queue(service)
        now = datetime(2026, 11, 22, 18, tzinfo=timezone.utc)
        with patch('sports_analytics.schedule.HttpClient.json', return_value={'events': []}):
            saved = service.load('NBA', 7, now=now)
        entered, release = Event(), Event()

        def held_feed(*args, **kwargs):
            entered.set()
            if not release.wait(5):
                raise AssertionError('Schedule source was not released')
            return {'events': []}

        with patch('sports_analytics.schedule.HttpClient.json', side_effect=held_feed) as feed:
            try:
                refresh = service.load('NBA', 7, refresh=True, now=now + timedelta(seconds=1), local_first=True)
                self.assertEqual(refresh.fetched_at, saved.fetched_at)
                self.assertTrue(refresh.updating)
                self.assertTrue(entered.wait(2))
            finally:
                release.set()
            service._refresh.tasks.join()
            updated = service.load('NBA', 7, now=now + timedelta(seconds=2), local_first=True)
            self.assertFalse(updated.updating)
            self.assertGreater(updated.fetched_at, saved.fetched_at)
            self.assertEqual(feed.call_count, 8)

    def test_indexed_team_aliases_preserve_canonical_names_and_ambiguous_or_unknown_teams(self):
        for sport,files in [('NBA',NBA_LOGO_FILES),('NFL',NFL_LOGO_FILES),('NCAAF',NCAAF_LOGO_FILES)]:
            index=team_aliases(sport)
            for filename in set(files.values()):
                name=Path(filename).stem
                self.assertEqual(team_identity(name,sport)['name'],name)
            team_identity.cache_clear()
            self.assertIs(team_aliases(sport),index)
        for name,sport in [('Los Angeles','NBA'),('Tigers','NCAAF'),('Unknown Club','NFL')]:
            self.assertEqual(team_identity(name,sport)['name'],name)


if __name__=='__main__':main()

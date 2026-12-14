"""Offline cache, lazy-row, forecast identity and asynchronous scan contracts."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sys
from threading import Event,Lock
from time import perf_counter
from unittest import TestCase,main
from unittest.mock import Mock, patch

import pandas as pd

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from dash import Dash, dcc, html, no_update
from dash._utils import to_json
from app.sections.historical import game_data_monitor
from models.replay import input_digest
from scripts.callback_fixtures import wire_value
from sports_analytics.frame_cache import FrameCache
from sports_analytics.data import DataSourceError, Query
from sports_analytics.service import DataService, Dataset
from sports_analytics.game_data_status import SavedGame
from sports_analytics.history_freshness import current_analysis_snapshot
from app.sections.markets.lazy_markets import LazyMarkets,markets
from app.sections.markets.market_view import market_sections
from sports_analytics.filter_jobs import FilterJobs
from app.sections.markets.mispricing import filter_context,criteria_values,FILTER_CATEGORY,run_forecasts
from check_mispricing import components,finish_filter
import check_mispricing as fanduel_fixtures
import check_kalshi_analysis as kalshi_fixtures
from check_kalshi_analysis import FILTER,view


def post(app,name,values,trigger,*,client=None):
    key,meta=next((key,meta) for key,meta in app.callback_map.items()
                 if meta.get('callback') and meta['callback'].__wrapped__.__name__==name)
    outputs=meta['output']
    wire=([dict(id=o.component_id,property=o.component_property) for o in outputs] if isinstance(outputs,list)
          else dict(id=outputs.component_id,property=outputs.component_property))
    def value(item):return [] if item['id'].startswith('{') else wire_value(item,values)
    response=(client or app.server.test_client()).post('/_dash-update-component',json=dict(output=key,outputs=wire,
        inputs=[dict(**item,value=value(item)) for item in meta['inputs']],
        state=[dict(**item,value=value(item)) for item in meta['state']],changedPropIds=[trigger]))
    if response.status_code not in {200,204}:raise AssertionError(response.get_data(as_text=True))
    return response.get_json() if response.status_code==200 else {}


class GameDataMonitorChecks(TestCase):
    def test_nba_quick_scan_reads_validated_history_without_waiting_for_refresh(self):
        data = DataService()
        query = Query('NBA', 2026, 'team', 'regular')
        frame = pd.DataFrame({'matchup': ['CHI @ IND'], 'event_date': [pd.Timestamp('2026-11-25T00:00:00Z')]})
        dataset = Dataset(data.key(query), frame, 'Saved box scores', '2026-11-27T00:00:00+00:00', 'cached')
        with patch.object(data,'read',return_value=dataset) as read, patch.object(data,'fresh',return_value=False), \
             patch.object(data,'_load',side_effect=DataSourceError('The public source is unavailable.')) as fetch:
            result = run_forecasts({'team':lambda:data.load(query)}, 'NBA', use_saved_history=True)['team']
            read.assert_called_once_with(dataset.key)
            fetch.assert_not_called()
            self.assertEqual(result.status,'saved for forecasting')
            self.assertIn(dataset.fetched_at,result.notice)
            pd.testing.assert_frame_equal(result.frame,dataset.frame)
            with self.assertRaisesRegex(DataSourceError,'public source'):
                data.load(query)

    def test_sidebar_reads_once_off_request_path_and_delivers_to_both_tabs(self):
        app = Dash(__name__)
        app.layout = html.Div([dcc.Interval(id='history-update-poll'), game_data_monitor.layout(app.get_asset_url)])
        entered, release = Event(), Event()
        game = SavedGame('123', pd.Timestamp('2026-11-22', tz='UTC'), 'Away @ Home',
                         pd.Timestamp('2026-11-23', tz='UTC'))

        def latest_games():
            entered.set()
            if not release.wait(5):
                raise AssertionError('The game lookup was not released')
            return {'NBA': game}

        history = Mock()
        history.latest.side_effect = latest_games
        tasks = game_data_monitor.PageTasks(capacity=1, workers=1)
        self.addCleanup(tasks.queue.shutdown)
        self.addCleanup(release.set)
        with patch.object(game_data_monitor, 'PageTasks', return_value=tasks):
            game_data_monitor.register(app, history)

        first, second = (app.server.test_client() for _ in range(2))
        values = {'history-update-poll': 0, 'game-data-poll': 0}
        for client in (first, second):
            response = post(app, 'update_game_data', values, 'history-update-poll.n_intervals', client=client)
            self.assertEqual(response['response'], {'game-data-poll': {'disabled': False}})
        self.assertTrue(entered.wait(1))
        history.latest.assert_called_once()
        release.set()
        tasks.queue.tasks.join()

        values['game-data-poll'] = 1
        for client in (first, second):
            response = post(app, 'update_game_data', values, 'game-data-poll.n_intervals', client=client)['response']
            self.assertTrue(response['game-data-poll']['disabled'])
            self.assertIn('Away @ Home', str(response['game-data-rows']['children']))


class CacheChecks(TestCase):
    def test_read_returns_copies_without_invalidating_derived_cache(self):
        import check_performance as fixtures
        fixture=fixtures.PerformanceChecks();fixture.setUp();self.addCleanup(fixture.doCleanups)
        first=fixture.service.read(fixture.key);first.frame.loc[0,'pts']=-100
        self.assertEqual(fixture.service.read(fixture.key).frame.loc[0,'pts'],20.)

    def test_byte_and_count_bounds_oversized_bypass_and_clear(self):
        decode=lambda payload:pd.DataFrame({'value':[payload.decode()]*10})
        cache=FrameCache(decode,maxsize=2,maxbytes=2000)
        for payload in [b'a',b'b',b'c']:cache(payload)
        self.assertLessEqual(cache.cache_info().currsize,2)
        self.assertLessEqual(cache.cache_info().bytes,2000)
        self.assertEqual(cache(b'x'*1000).iloc[0,0],'x'*1000)
        self.assertNotIn(b'x'*1000,cache.values)
        cache.cache_clear();self.assertEqual(cache.cache_info().bytes,0)
        self.assertEqual(cache.cache_info().currsize,0)

    def test_same_payload_singleflight_and_unrelated_payloads_overlap(self):
        entered=Event();other=Event();release=Event();calls=[];guard=Lock()
        def decode(payload):
            with guard:calls.append(payload)
            (entered if payload==b'a' else other).set()
            if not release.wait(3):raise AssertionError('Decode was not released')
            return pd.DataFrame({'value':[payload]})
        cache=FrameCache(decode)
        with ThreadPoolExecutor(max_workers=3) as pool:
            try:
                first=pool.submit(cache,b'a');self.assertTrue(entered.wait(1))
                duplicate=pool.submit(cache,b'a');different=pool.submit(cache,b'b')
                self.assertTrue(other.wait(1))
            finally:release.set()
            self.assertIs(first.result(),duplicate.result());different.result()
        self.assertEqual(calls.count(b'a'),1);self.assertEqual(calls.count(b'b'),1)

    def test_decode_failure_is_retryable_and_clear_blocks_old_publication(self):
        entered=Event();release=Event()
        def decode(payload):
            entered.set();release.wait(2)
            return pd.DataFrame({'a':[1]})
        cache=FrameCache(decode)
        with ThreadPoolExecutor(max_workers=1) as pool:
            future=pool.submit(cache,b'a');self.assertTrue(entered.wait(1))
            cache.cache_clear();release.set();future.result()
        self.assertEqual(cache.cache_info().currsize,0)
        bad=FrameCache(lambda payload:json.loads(payload))
        for _ in range(2):
            with self.assertRaises(ValueError):bad(b'invalid')
        self.assertEqual(bad.cache_info().misses,2)

    def test_digest_tracks_schema_index_order_nanos_and_supports_objects(self):
        frame=pd.DataFrame(dict(a=[1.,2.],date=pd.to_datetime(['2026-01-01','2026-01-02'],utc=True)))
        key=input_digest(frame)
        self.assertEqual(len(key),64)
        self.assertEqual(key,input_digest(frame.copy()))
        for changed in [frame.iloc[::-1],frame[['date','a']],frame.set_axis([5,6]),frame.astype({'a':'float32'}),
                        frame.assign(a=[1.,3.]),frame.assign(date=frame.date+pd.Timedelta(nanoseconds=1))]:
            self.assertNotEqual(key,input_digest(changed))
        with patch.object(pd.DataFrame,'to_json',side_effect=AssertionError('No full-table JSON on the normal path')):
            self.assertEqual(key,input_digest(frame))
        objects=pd.DataFrame({'a':[{'nested':[1,2]}]})
        self.assertEqual(input_digest(objects),input_digest(objects.copy()))
        self.assertNotEqual(input_digest(objects),input_digest(pd.DataFrame({'a':[{'nested':[1,3]}]})))


class LazyRowChecks(TestCase):
    def snapshot(self):
        return dict(sport='NBA',game_id='123',home_team='Boston Celtics',away_team='Detroit Pistons',
            commence_time='2026-11-01T12:00:00Z',pulled_at='2026-10-30T12:00:00Z',
            rows=[dict(subject=f'Player {player}',group='Points',market='Points',market_key='player_points_alternate',
                       selection='Over',line=float(line),odds=100) for player in range(8) for line in range(140)])

    def test_initial_payload_reduction_headers_and_all_rows_reachable(self):
        snapshot=self.snapshot()
        eager=market_sections(snapshot,'Points',method='WHP',loading=True,lazy=False)
        lazy=market_sections(snapshot,'Points',method='WHP',loading=True)
        self.assertLess(len(to_json(lazy)),len(to_json(eager))*.25)
        headers=[c for c in components(lazy) if c.__class__.__name__=='Details']
        self.assertEqual(len(headers),8)
        rendered=[c for c in components(lazy) if getattr(c,'className','').startswith('market-outcome ')]
        self.assertEqual(len(rendered),12)
        bodies=[c for c in components(lazy) if isinstance(getattr(c,'id',None),dict) and c.id['type']=='lazy-market-body']
        self.assertEqual(getattr(bodies[2],'data-ready'),'false')
        for pages,count in [(0,6),(1,56),(2,106),(3,140)]:
            body,_,style,_=markets.read(bodies[2].id,pages)
            rows=[c for c in components(body) if getattr(c,'className','').startswith('market-outcome ')]
            self.assertEqual(len(rows),count)
            self.assertIn('Player 2',to_json(body));self.assertNotIn('Player 7',to_json(body))
            self.assertEqual(style,{'display':'none'} if count==140 else {})

    def test_expired_scope_does_not_load_another_games_rows(self):
        cache=LazyMarkets(capacity=1);old=cache.view()
        cache.panel(old,0,lambda count:'Old game',10,initial=False)
        new=cache.view();cache.panel(new,0,lambda count:'New game',10)
        expired=cache.read(dict(view=old,section=0),0)
        self.assertIn('expired',str(expired));self.assertNotIn('New game',str(expired))

    def test_live_source_replacement_wins_and_late_clicks_cannot_shrink_rows(self):
        cache=LazyMarkets();key=cache.view();entered=Event();release=Event()
        def old(count):
            entered.set();release.wait(2)
            return 'Old price'
        cache.panel(key,0,old,140,initial=False)
        with ThreadPoolExecutor(max_workers=1) as pool:
            future=pool.submit(cache.read,dict(view=key,section=0),2)
            self.assertTrue(entered.wait(1))
            cache.update(key,0,lambda count:f'Current price / {count} rows')
            release.set();value=future.result()
        self.assertEqual(value[0],'Current price / 106 rows')
        self.assertEqual(cache.read(dict(view=key,section=0),0)[0],'Current price / 106 rows')

    def test_snapshot_and_method_changes_create_a_new_exchange_scope(self):
        from check_kalshi_analysis import snapshot,game
        from app.sections.exchanges.exchange_render import render
        original={**snapshot(),'game':game(),'view_scope':['live','PPP','WHP']}
        first=render(original)
        for scope in [['archive.json','PPP','WHP'],['live','EPA','WHP']]:
            changed=render({**original,'view_scope':scope},first[-1])
            self.assertNotEqual(changed[-1]['lazy_view'],first[-1]['lazy_view'])
            self.assertIsNot(changed[3],no_update)


class AsyncScanChecks(TestCase):
    def test_nba_market_and_quick_scan_survive_incomplete_refresh(self):
        from models.Game_Outcome.PPP.NBA_PPP import NBAPPPConfig, NBAPPPModel
        from sports_analytics.nba_model_data import NbaModelData
        from sports_analytics.nba_ppp_service import NBAPPPMarketService

        f=self.fixture()
        self.addCleanup(f.app._page_tasks.queue.shutdown)
        cutoff=pd.Timestamp('2026-11-20T12:00:00Z')
        f.saved.update(sport='NBA',home_team='Boston Celtics',away_team='New York Knicks',
                       pulled_at=cutoff.isoformat(),commence_time='2026-11-21T00:00:00Z')
        f.saved['rows'][-2].update(subject='Boston Celtics',selection='Boston Celtics')
        data=DataService(Path(f.directory.name)/'nba-history.sqlite3')
        query=Query('NBA',2026,'team')
        rows=[]
        for game in range(12):
            played=cutoff.normalize()-pd.Timedelta(days=14-game)
            for team,opponent,points in [('BOS','NYK',100+game%7),('NYK','BOS',90+game%4)]:
                rows.append(dict(game_id=str(game),team=team,opponent=opponent,matchup='NYK @ BOS',event_date=played,
                                 available_at=played+pd.Timedelta(hours=5),pts=points,fga=90,fta=20,oreb=10,tov=12))
        complete=pd.DataFrame(rows)
        with patch('sports_analytics.service.fetch',return_value=complete):
            saved=data.load(query)
        with patch('sports_analytics.service.fetch',return_value=complete.iloc[:-2]):
            rejected=data.load(query,refresh=True)
        self.assertIn('incomplete game history',rejected.notice)
        self.assertEqual(rejected.revision,saved.revision)
        self.assertEqual(data.cached(saved.key).frame.game_id.nunique(),12)

        config=NBAPPPConfig(minimum_training_games=2,minimum_team_games=1,
                            minimum_calibration_games=2,maximum_calibration_games=4)
        service=NBAPPPMarketService(NbaModelData(Path(f.directory.name)/'nba-model',data),NBAPPPModel(config))
        predict=self.enterContext(patch.object(service.model,'predict',wraps=service.model.predict))
        engine=f.game_services['PPP']
        engine.data=service.data
        engine.forecast.side_effect=service.forecast
        values={'workspace-page':'market','sport':'NBA','market-url':'#nba-game-123',
                'market-category':'Game','market-snapshot':f.saved['pulled_at'],
                'market-forecast-method':'PPP','player-forecast-method':'WHP'}
        browser=f.app.server.test_client()

        def market(trigger):
            response=post(f.app,'show_saved_markets',values,trigger,client=browser)['response']
            values['market-forecast-history']=response['market-forecast-history']['data']
            return response

        with patch.object(data,'fresh',return_value=False), \
                patch('sports_analytics.service.fetch',side_effect=AssertionError('NBA market forecasts must use saved data')) as fetch, \
                patch('app.sections.markets.callbacks.current_analysis_snapshot',return_value=f.saved):
            market('market-snapshot.value')
            f.app._page_tasks.queue.tasks.join()
            rendered=market('market-model-poll.n_intervals')['saved-market-sections']
            self.assertIn('PPP probability',str(rendered))
            self.assertIn('Using validated NBA history',str(rendered))
            self.assertNotIn('Calculated probability unavailable',str(rendered))

            quick={**values,'market-category':FILTER_CATEGORY,'market-quick-filter':1,
                   'market-quick-game-methods':['PPP'],'market-quick-player-methods':['WHP'],
                   'market-quick-probability':70,'market-quick-edge':1}
            request=post(f.app,'request_quick_filter',quick,'market-quick-filter.n_clicks',client=browser)
            record=request['response']['mispricing-request']['data']
            result=finish_filter(f.app,record)
            self.assertIn('9 quotes evaluated; 0 unavailable',str(result[0]))
            self.assertEqual(result[1]['game']['PPP']['latest_date'],'2026-11-17')
            predict.assert_called_once()
            fetch.assert_not_called()

        newer=complete.tail(2).assign(game_id='new',event_date='2026-11-19T00:00:00Z',available_at='2026-11-19T05:00:00Z')
        with patch('sports_analytics.service.fetch',return_value=pd.concat([complete,newer],ignore_index=True)):
            self.assertEqual(data.load(query,refresh=True).status,'downloaded')
        market('history-update-poll.n_intervals')
        f.app._page_tasks.queue.tasks.join()
        market('market-model-poll.n_intervals')
        self.assertEqual(values['market-forecast-history']['game']['PPP']['latest_date'],'2026-11-19')
        self.assertEqual(predict.call_count,2)

    def test_fanduel_game_renders_quotes_before_comparison_figures(self):
        fixture = self.fixture()
        entered, release = Event(), Event()
        self.addCleanup(fixture.app._page_tasks.queue.shutdown)
        self.addCleanup(release.set)

        def forecast(_snapshot):
            entered.set()
            if not release.wait(10):
                raise AssertionError('Forecast was not released')
            return None

        fixture.game_services['PPP'].forecast.side_effect = forecast
        values = {'workspace-page':'market', 'sport':'NFL', 'market-url':'#nfl-game-123',
                  'market-category':'Game', 'market-snapshot':fixture.saved['pulled_at'],
                  'market-forecast-method':'PPP', 'player-forecast-method':'WHP'}
        reply = post(fixture.app, 'show_saved_markets', values, 'market-snapshot.value')['response']
        values['market-forecast-history'] = reply['market-forecast-history']['data']
        self.assertTrue(values['market-forecast-history']['pending'])
        self.assertTrue(entered.wait(3))
        self.assertIn('market-price-button', str(reply['saved-market-sections']))
        self.assertNotIn('Game outcome distributions', str(reply['saved-market-sections']))

        release.set()
        fixture.app._page_tasks.queue.tasks.join()
        reply = post(fixture.app, 'show_saved_markets', values, 'history-update-poll.n_intervals')['response']
        self.assertFalse(reply['market-forecast-history']['data']['pending'])
        self.assertIn('Game outcome distributions', str(reply['saved-market-sections']))
        fixture.game_services['PPP'].forecast.assert_called_once()

    def test_fanduel_idle_refresh_keeps_rendered_market_until_inputs_change(self):
        f = self.fixture()
        self.addCleanup(f.app._page_tasks.queue.shutdown)
        f.player_services['WHP'].forecast.return_value = None
        revisions = ['original']
        values = {'workspace-page':'market', 'market-category':'Passing', 'market-url':'#nfl-game-123',
                  'market-snapshot':f.saved['pulled_at'], 'market-forecast-method':'PPP', 'player-forecast-method':'WHP'}

        def market(trigger):
            response = post(f.app, 'show_saved_markets', values, trigger).get('response', {})
            if response:
                values['market-forecast-history'] = response['market-forecast-history']['data']
            return response

        with patch('app.sections.markets.callbacks.forecast_revision', side_effect=lambda *_: list(revisions)):
            market('market-category.value')
            f.app._page_tasks.queue.tasks.join()
            self.assertIn('saved-market-sections', market('market-model-poll.n_intervals'))
            original = values['market-forecast-history']['job']
            self.assertFalse(market('history-update-poll.n_intervals'))
            f.player_services['WHP'].forecast.assert_called_once()

            revisions[0] = 'updated'
            market('history-update-poll.n_intervals')
            f.app._page_tasks.queue.tasks.join()
            self.assertIn('saved-market-sections', market('market-model-poll.n_intervals'))
            self.assertNotEqual(values['market-forecast-history']['job'], original)
            self.assertEqual(f.player_services['WHP'].forecast.call_count, 2)

    def test_fanduel_sidebar_completion_delivers_zero_match_result_without_another_page_poll(self):
        f = self.fixture()
        after_kickoff=datetime(2026,10,26,tzinfo=timezone.utc)
        self.enterContext(patch('app.sections.markets.callbacks.time',return_value=after_kickoff.timestamp()))
        self.enterContext(patch('app.sections.markets.callbacks.current_analysis_snapshot',
                                side_effect=lambda snapshot:current_analysis_snapshot(snapshot,after_kickoff)))
        entered, release = Event(), Event()
        self.addCleanup(release.set)

        def hold_forecast(_snapshot):
            entered.set()
            if not release.wait(8):
                raise AssertionError('Forecast was not released')
            return fanduel_fixtures.GameForecast()

        f.game_services['PPP'].forecast.side_effect = hold_forecast
        client = f.app.server.test_client()
        self.assertEqual(client.get('/_dash-layout').status_code, 200)
        route, selection = '#nfl-game-123', f.saved['pulled_at']
        values = {'workspace-page':'market', 'market-category':FILTER_CATEGORY, 'market-url':route,
                  'market-snapshot':selection, 'market-quick-filter':1, 'market-quick-game-methods':['PPP'],
                  'market-quick-player-methods':['WHP'], 'market-quick-probability':100, 'market-quick-edge':3}
        submitted = post(f.app, 'request_quick_filter', values, 'market-quick-filter.n_clicks', client=client)
        request = submitted['response']['mispricing-request']['data']
        values['mispricing-request'] = request
        self.assertTrue(entered.wait(4))
        pending = post(f.app, 'quick_filter_markets', values, 'mispricing-request.data', client=client)['response']
        values['mispricing-forecast-history'] = pending['mispricing-forecast-history']['data']
        self.assertTrue(values['mispricing-forecast-history']['pending'])
        running = post(f.app, 'poll_quick_monitor', {'mispricing-request':request}, 'mispricing-request.data',
                       client=client)['response']
        self.assertEqual(running['quick-monitor-timer']['interval'],500)
        inline = pending['mispricing-results']['children']['props']
        card = running['quick-monitor-body']['children']['props']['children'][0]['props']
        self.assertEqual(inline['data-quick-job'],card['data-quick-job'])
        release.set()
        f.app._filter_jobs.tasks.queue.tasks.join()

        monitor = post(f.app, 'poll_quick_monitor', {'quick-monitor-timer':1}, 'quick-monitor-timer.n_intervals',
                       client=client)['response']
        completion = monitor['quick-monitor-completions']['data']
        self.assertIn([request['job'], 'complete', request['run']], completion)
        self.assertEqual(monitor['quick-monitor-timer']['interval'],5000)
        values['quick-monitor-completions'] = [['another-job', 'complete']]
        trigger = 'quick-monitor-completions.data'
        self.assertFalse(post(f.app, 'quick_filter_markets', values, trigger, client=client).get('response'))
        values['quick-monitor-completions'] = completion
        values['market-url'] = '#nfl-game-456'
        self.assertFalse(post(f.app, 'quick_filter_markets', values, trigger, client=client).get('response'))
        values['market-url'] = route
        final = post(f.app, 'quick_filter_markets', values, trigger, client=client)['response']
        result = final['mispricing-results']['children']['props']
        self.assertIn('0 qualifying selections', str(result))
        self.assertNotIn('Loading filtered results', str(result))
        self.assertEqual(json.loads(result['data-quick-scope']), [route, selection])
        self.assertFalse(final['mispricing-forecast-history']['data'].get('pending', False))
        values['mispricing-forecast-history'] = final['mispricing-forecast-history']['data']
        self.assertFalse(post(f.app, 'quick_filter_markets', values, trigger, client=client).get('response'))

        values['market-quick-filter'] = 2
        retry = post(f.app, 'request_quick_filter', values, 'market-quick-filter.n_clicks', client=client)
        retry = retry['response']['mispricing-request']['data']
        self.assertEqual((retry['job'],retry['run']), (request['job'],request['run']+1))
        values['mispricing-request'] = retry
        self.assertFalse(post(f.app, 'quick_filter_markets', values, trigger, client=client).get('response'))
        f.app._filter_jobs.tasks.queue.tasks.join()
        updated = post(f.app, 'poll_quick_monitor', {'quick-monitor-state':monitor['quick-monitor-state']['data']},
                       'quick-monitor-timer.n_intervals', client=client)['response']
        values['quick-monitor-completions'] = updated['quick-monitor-completions']['data']
        self.assertIn([retry['job'],'complete',retry['run']],values['quick-monitor-completions'])
        resolved = post(f.app, 'quick_filter_markets', values, trigger, client=client)['response']
        self.assertEqual(resolved['mispricing-forecast-history']['data']['filter_key'],retry)
        f.game_services['PPP'].forecast.assert_called_once()

        values.update({'market-quick-filter':3,'market-quick-probability':75})
        with patch('app.sections.markets.callbacks.time',return_value=10**12):
            response=post(f.app,'request_quick_filter',values,'market-quick-filter.n_clicks',client=client)['response']
            rerank=response['mispricing-request']['data']
            f.app._filter_jobs.tasks.queue.tasks.join()
        self.assertNotEqual(rerank['job'],retry['job'])
        self.assertEqual(rerank['criteria']['probability'],.75)
        self.assertIsNotNone(f.app._filter_jobs.tasks.peek(rerank['job']))
        f.game_services['PPP'].forecast.assert_called_once()
        f.player_services['WHP'].forecast.assert_called_once()

        values.update({'market-quick-filter':4,'market-quick-probability':70})
        with patch('app.sections.markets.callbacks.forecast_revision',return_value=['new saved history']):
            post(f.app,'request_quick_filter',values,'market-quick-filter.n_clicks',client=client)
            f.app._filter_jobs.tasks.queue.tasks.join()
        self.assertEqual(f.game_services['PPP'].forecast.call_count,2)
        self.assertEqual(f.player_services['WHP'].forecast.call_count,2)

    def test_fanduel_recalculates_upcoming_forecast_when_the_cutoff_window_advances(self):
        f=self.fixture()
        client=f.app.server.test_client()
        self.assertEqual(client.get('/_dash-layout').status_code,200)
        values={'workspace-page':'market','market-category':FILTER_CATEGORY,'market-url':'#nfl-game-123',
                'market-snapshot':f.saved['pulled_at'],'market-quick-game-methods':['PPP'],
                'market-quick-player-methods':['WHP'],'market-quick-edge':3}
        first=datetime(2026,10,24,12,tzinfo=timezone.utc)
        for number,(now,threshold) in enumerate(((first,100),(first+timedelta(minutes=5),75)),1):
            values.update({'market-quick-filter':number,'market-quick-probability':threshold})
            with patch('app.sections.markets.callbacks.time',return_value=now.timestamp()), \
                 patch('app.sections.markets.callbacks.current_analysis_snapshot',
                       side_effect=lambda snapshot:current_analysis_snapshot(snapshot,now)):
                submitted=post(f.app,'request_quick_filter',values,'market-quick-filter.n_clicks',client=client)
                request=submitted['response']['mispricing-request']['data']
                f.app._filter_jobs.tasks.queue.tasks.join()
                self.assertIsNotNone(f.app._filter_jobs.tasks.peek(request['job']))
            forecast=f.game_services['PPP'].forecast
            self.assertEqual(forecast.call_count,number)
            self.assertEqual(forecast.call_args.args[0]['pulled_at'],now.isoformat())

    def test_two_game_submissions_publish_sidebar_progress_without_open_results(self):
        f=self.fixture(fanduel_fixtures.MispricingChecks)
        games={'123':dict(f.saved,rows=[row for row in f.saved['rows'] if row['group']=='Game'])}
        games['456']=dict(games['123'],game_id='456',away_team='Cincinnati Bengals')
        f.markets.history.side_effect=lambda game:[games[str(game)]]
        entered={game:Event() for game in games}
        release=Event()
        self.addCleanup(release.set)
        def slow(snapshot):
            entered[str(snapshot['game_id'])].set()
            if not release.wait(12):
                raise AssertionError('Forecast fixture was not released')
            return fanduel_fixtures.GameForecast()
        f.game_services['PPP'].forecast.side_effect=slow
        client=f.app.server.test_client()
        self.assertEqual(client.get('/_dash-layout').status_code,200)
        calls={'market-category':FILTER_CATEGORY,'market-quick-filter':1,'market-snapshot':f.saved['pulled_at'],
            'market-quick-game-methods':['PPP'],'market-quick-player-methods':['WHP'],
            'market-quick-probability':75,'market-quick-edge':5,'workspace-page':'market'}
        submissions={}
        for clicks,game in enumerate(games,1):
            calls.update({'market-url':f'#nfl-game-{game}','market-quick-filter':clicks,
                          'market-quick-probability':70+clicks*5})
            response=post(f.app,'request_quick_filter',calls,'market-quick-filter.n_clicks',client=client)['response']
            submissions[game]=response['mispricing-request']['data']
            self.assertTrue(entered[game].wait(4))
        self.assertNotEqual(submissions['123']['job'],submissions['456']['job'])
        def monitor(tick,previous=None, browser=client):
            return post(f.app,'poll_quick_monitor',{'quick-monitor-timer':tick,'quick-monitor-state':previous},
                        'quick-monitor-timer.n_intervals',client=browser)['response']
        try:
            running=monitor(1)
            self.assertEqual(running['quick-monitor-count']['children'],'2')
            state=running['quick-monitor-state']['data']
            self.assertEqual([card['criteria']['probability'] for card in state['jobs']],[.8,.75])
            self.assertTrue(all(0<card['percent']<100 for card in state['jobs']))
            self.assertEqual(monitor(1,browser=f.app.server.test_client())['quick-monitor-count']['children'],'0')
        finally:
            release.set()
        f.app._filter_jobs.tasks.queue.tasks.join()
        done=monitor(2,state)
        self.assertEqual(done['quick-monitor-count']['children'],'0')
        self.assertTrue(all(card['percent']==100 for card in done['quick-monitor-state']['data']['jobs']))
        calls.update({'market-url':'#nfl-game-123','mispricing-request':submissions['456']})
        restored=post(f.app,'quick_filter_markets',calls,'nav-market.data',client=client)['response']
        self.assertIn('Top 3 by edge',str(restored))
        self.assertEqual(restored['mispricing-forecast-history']['data']['filter_key'],submissions['123'])
        self.assertEqual(f.game_services['PPP'].forecast.call_count,2)

    def fixture(self,kind=fanduel_fixtures.MispricingChecks):
        fixture=kind();fixture.setUp();self.addCleanup(fixture.doCleanups);return fixture

    def test_fanduel_http_submit_is_nonblocking_and_results_remain_scoped(self):
        f=self.fixture();entered=Event();release=Event();self.addCleanup(release.set)
        original=f.game_services['PPP'].forecast.return_value
        def slow(snapshot):
            entered.set()
            if not release.wait(4):raise AssertionError('Fit was not released')
            return original
        f.game_services['PPP'].forecast.side_effect=slow
        location='#nfl-game-123';selection=f.saved['pulled_at']
        request=filter_context(location,selection,['PPP'],['WHP'],criteria_values(75,5))
        values={'mispricing-request':request,'market-category':FILTER_CATEGORY,'market-url':location,
            'market-snapshot':selection,'market-quick-game-methods':['PPP'],'market-quick-player-methods':['WHP'],
            'market-quick-probability':75,'market-quick-edge':5,'workspace-page':'market'}
        start=perf_counter();reply=post(f.app,'quick_filter_markets',values,'mispricing-request.data')
        self.assertLess(perf_counter()-start,1);self.assertTrue(entered.wait(1))
        history=reply['response']['mispricing-forecast-history']['data']
        self.assertTrue(history['pending']);self.assertLess(len(json.dumps(history)),3000)
        progress=reply['response']['mispricing-results']['children']
        self.assertEqual(progress['props']['children'][1]['type'],'Progress')
        self.assertEqual(json.loads(progress['props']['data-quick-scope']),[location,selection])
        self.assertNotIn('snapshot',history);values['mispricing-forecast-history']=history
        values['mispricing-request']={**request,'sequence':2}
        duplicate=post(f.app,'quick_filter_markets',values,'mispricing-request.data')
        self.assertEqual(duplicate['response']['mispricing-forecast-history']['data']['job'],history['job'])
        values['mispricing-forecast-history']=duplicate['response']['mispricing-forecast-history']['data']
        f.game_services['PPP'].forecast.assert_called_once()
        values['market-quick-probability']=80
        changed=post(f.app,'quick_filter_markets',values,'market-quick-probability.value')
        self.assertFalse(changed['response']['mispricing-forecast-history']['data']['pending'])
        self.assertIn('Click Quick Filtering',str(changed))
        values['market-quick-probability']=75
        values['market-url']='#nfl-game-456'
        stale=post(f.app,'quick_filter_markets',values,'market-url.hash')
        self.assertIn('Click Quick Filtering',str(stale));self.assertNotIn('Top 3 by edge',str(stale))
        release.set();f.app._filter_jobs.tasks.queue.tasks.join()
        values['market-url']=location
        finished=post(f.app,'quick_filter_markets',values,'market-quick-poll.n_intervals')
        self.assertIn('Top 3 by edge',str(finished))
        self.assertIn('Filtering complete',str(finished))
        result=finished['response']['mispricing-results']['children']['props']
        self.assertEqual(json.loads(result['data-quick-scope']),[location,selection])
        self.assertFalse(finished['response']['mispricing-forecast-history']['data'].get('pending',False))
        self.assertEqual(finished['response']['mispricing-forecast-history']['data']['filter_key']['sequence'],2)
        values['mispricing-request']=filter_context(location,selection,['PPP'],['WHP'],criteria_values(80,5))
        values['market-quick-probability']=80
        post(f.app,'quick_filter_markets',values,'mispricing-request.data')
        f.app._filter_jobs.tasks.queue.tasks.join()
        f.game_services['PPP'].forecast.assert_called_once()
        f.player_services['WHP'].forecast.assert_called_once()
        f.player_services['WHP'].config={'lookback':99}
        post(f.app,'quick_filter_markets',values,'mispricing-request.data')
        f.app._filter_jobs.tasks.queue.tasks.join()
        self.assertEqual(f.player_services['WHP'].forecast.call_count,2)

    def test_kalshi_quote_fetch_is_background_and_scan_store_contains_no_quotes(self):
        f=self.fixture(kalshi_fixtures.KalshiFilterCallbacks);entered=Event();release=Event();self.addCleanup(release.set)
        def slow(*args,**kwargs):
            entered.set()
            if not release.wait(4):raise AssertionError('Quotes were not released')
            return deepcopy(f.snapshot)
        f.exchange.all_quotes.side_effect=slow
        start=perf_counter();scan,_=f.cb['kalshi_quick_scan'](kalshi_fixtures.quick_request(),0,-100,['PPP'],['WHP'],f.game)
        self.assertLess(perf_counter()-start,1);self.assertTrue(entered.wait(1))
        self.assertNotIn('snapshot',scan);self.assertNotIn('ranked',scan);self.assertLess(len(json.dumps(scan)),3000)
        values={'kalshi-quick-scan':scan,'kalshi-context':f.game,'kalshi-quick-game-methods':['PPP'],
            'kalshi-quick-player-methods':['WHP'],'kalshi-quick-probability':1,'kalshi-quick-edge':-100,
            'kalshi-snapshot':'live','kalshi-category':FILTER,'workspace-page':'kalshi'}
        changed=post(f.app,'kalshi_quick_results',values,'kalshi-quick-probability.value')
        self.assertEqual(changed['sideUpdate']['kalshi-quick-state']['data']['status'],'changed')
        release.set();completed=finish_filter(f.app,scan)
        self.assertIn('ranked',completed);self.assertTrue(completed['ranked']['matches'])

    def test_two_filter_jobs_overlap_and_method_pool_remains_bounded(self):
        jobs=FilterJobs();self.addCleanup(jobs.tasks.queue.shutdown)
        entered=[Event(),Event()];release=Event();self.addCleanup(release.set)
        def work(index):
            entered[index].set()
            if not release.wait(3):raise AssertionError('Jobs did not overlap')
            return index
        jobs.tasks.read('a',lambda:work(0));jobs.tasks.read('b',lambda:work(1))
        self.assertTrue(all(event.wait(1) for event in entered));release.set();jobs.tasks.queue.tasks.join()
        self.assertEqual(jobs.tasks.peek('a'),0);self.assertEqual(jobs.tasks.peek('b'),1)
        guard=Lock();active=maximum=0;ready=Event();finish=Event();self.addCleanup(finish.set)
        def method():
            nonlocal active,maximum
            with guard:
                active+=1;maximum=max(maximum,active)
                if active==2:ready.set()
            finish.wait(2)
            with guard:active-=1
            return 1
        with ThreadPoolExecutor(max_workers=2) as pool:
            a=pool.submit(run_forecasts,{'a':method,'b':method},'NBA')
            b=pool.submit(run_forecasts,{'c':method,'d':method},'NFL')
            self.assertTrue(ready.wait(1));finish.set();a.result();b.result()
        self.assertEqual(maximum,2)

    def test_failed_background_work_can_be_retried_explicitly(self):
        jobs=FilterJobs();self.addCleanup(jobs.tasks.queue.shutdown)
        def fail():raise ValueError('Missing source')
        jobs.tasks.read('same-request',fail);jobs.tasks.queue.tasks.join()
        self.assertIn('Missing source',jobs.tasks.queue.state('same-request')['error'])
        jobs.tasks.read('same-request',lambda:'Recovered',refresh=True,force=True)
        jobs.tasks.queue.tasks.join()
        self.assertEqual(jobs.tasks.peek('same-request'),'Recovered')


if __name__=='__main__':main()

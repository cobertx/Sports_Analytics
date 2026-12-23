"""Offline quota failover, account attribution, combined balances and secret isolation."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic, sleep
from types import SimpleNamespace
from unittest import TestCase, main
from unittest.mock import Mock, patch

import requests
from dash.exceptions import PreventUpdate

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from scripts.callback_fixtures import callback_functions
from sports_analytics.data import DataSourceError
from sports_analytics.odds_api import OddsApiService
from sports_analytics.nfl_markets import NflMarketService
from sports_analytics.nba_markets import NbaMarketService
from sports_analytics.ncaaf_markets import NcaafMarketService
from sports_analytics.usage_log import ApiUsageLog, usage_summary
from app.dashboard import create_app

PRIMARY='primary-test-secret'; BACKUP='backup-test-secret'
P=sha256(PRIMARY.encode()).hexdigest(); B=sha256(BACKUP.encode()).hexdigest()
SECOND_BACKUP = 'second-backup-test-secret'
THIRD_BACKUP = 'third-backup-test-secret'
FOURTH_BACKUP = 'fourth-backup-test-secret'
FIFTH_BACKUP = 'fifth-backup-test-secret'


def response(body=None, *, used=10, remaining=490, last=0, status=200, code=None, headers=True):
    payload={'error_code':code,'message':PRIMARY+' '+BACKUP} if code else body
    return SimpleNamespace(status_code=status,
        headers={'x-requests-used':str(used),'x-requests-remaining':str(remaining),'x-requests-last':str(last)} if headers else {},
        json=Mock(return_value=payload))


def exhausted(**kwargs):
    return response(status=401,code='OUT_OF_USAGE_CREDITS',used=500,remaining=0,**kwargs)


def fixture(service_class=NflMarketService):
    sport=service_class.sport
    home,away=('Baltimore Ravens','Cleveland Browns') if sport=='NFL' else ('Boston Celtics','New York Knicks') if sport=='NBA' else ('Michigan Wolverines','Ohio State Buckeyes')
    game=dict(sport=sport,id='123',start='2026-11-01T17:00:00Z',home=dict(name=home,abbreviation='HOME'),away=dict(name=away,abbreviation='AWAY'))
    event=dict(id='a'*32,sport_key=service_class.sport_key,home_team=home,away_team=away,commence_time=game['start'])
    body={**event,'bookmakers':[dict(key='fanduel',markets=[dict(key='alternate_totals',outcomes=[dict(name='Over',point=44.5,price=-110),dict(name='Under',point=44.5,price=-110)])])]}
    return game,event,body


class OddsAccountsChecks(TestCase):
    def setUp(self):
        temporary=TemporaryDirectory();self.addCleanup(temporary.cleanup);self.root=Path(temporary.name)
        env=patch.dict(os.environ,{'ODDS_API_KEY':PRIMARY,'ODDS_API_KEY_2':BACKUP,'ODDS_API_KEY_3':'',
                                   'ODDS_API_KEY_4':'','ODDS_API_KEY_5':'','ODDS_API_KEY_6':''})
        env.start();self.addCleanup(env.stop)
        network=patch('requests.sessions.Session.request',side_effect=AssertionError('No external requests in tests'))
        network.start();self.addCleanup(network.stop)
        self.session=Mock();self.api=OddsApiService(self.session)

    def keys_sent(self):return [c.kwargs['params']['apiKey'] for c in self.session.get.call_args_list]

    def market(self, service_class=NflMarketService):
        return service_class(self.api,self.root/(service_class.sport+'.sqlite3'),self.root/'markets',ApiUsageLog(self.root/'log.csv'))

    def test_usage_shows_both_accounts_and_combined_totals_without_paid_calls(self):
        self.session.get.side_effect=[response(used=100,remaining=400),response(used=200,remaining=800)]
        usage=self.api.usage()
        self.assertEqual((usage.used,usage.remaining,usage.total),(300,1200,1500))
        self.assertEqual(len(usage.accounts),2)
        self.assertTrue(usage.accounts[0].active);self.assertFalse(usage.accounts[1].active)
        self.assertEqual(self.keys_sent(),[PRIMARY,BACKUP])
        self.assertTrue(all(c.args[0].endswith('/sports/') for c in self.session.get.call_args_list))
        self.assertEqual(self.api.usage(),usage);self.assertEqual(self.session.get.call_count,2)

    def test_exhaustion_retries_once_on_backup_and_stays_there(self):
        self.session.get.side_effect=[exhausted(),response(last=17),response(last=17)]
        first=self.api.get('sports/americanfootball_nfl/events/event/odds')
        self.assertEqual(first.odds_account_id,B)
        self.assertEqual(len(first.odds_attempts),1)
        self.api.get('sports/americanfootball_nfl/events/another/odds')
        self.assertEqual(self.keys_sent(),[PRIMARY,BACKUP,BACKUP])
        self.assertEqual(self.api.account_id(),P)

    def test_known_empty_balance_skips_the_primary_paid_request(self):
        self.session.get.side_effect=[response(used=500,remaining=0),response(),response(last=17)]
        usage=self.api.usage()
        self.assertTrue(usage.accounts[0].exhausted);self.assertTrue(usage.accounts[1].active)
        self.api.get('sports/americanfootball_nfl/events/event/odds')
        self.assertEqual(self.keys_sent(),[PRIMARY,BACKUP,BACKUP])

    def test_primary_is_preferred_again_after_credits_replenish(self):
        self.session.get.side_effect=[exhausted(),response(last=17),response(used=0,remaining=500),response(used=17,remaining=483,last=17)]
        with patch('sports_analytics.odds_api.time.monotonic',return_value=100):
            self.api.get('sports/americanfootball_nfl/events/event/odds')
        with patch('sports_analytics.odds_api.time.monotonic',return_value=401):
            result=self.api.get('sports/americanfootball_nfl/events/another/odds')
        self.assertEqual(result.odds_account_id,P)
        self.assertEqual(self.keys_sent(),[PRIMARY,BACKUP,PRIMARY,PRIMARY])
        self.assertTrue(self.session.get.call_args_list[-2].args[0].endswith('/sports/'))

    def test_nonquota_failures_and_timeouts_are_not_repeated(self):
        for failure in [response(status=401,code='INVALID_KEY'),response(status=429,code='EXCEEDED_FREQ_LIMIT'),
                        response(status=403,code='HISTORICAL_UNAVAILABLE_ON_FREE_USAGE_PLAN'),response(status=503),requests.Timeout(PRIMARY)]:
            with self.subTest(failure=type(failure).__name__):
                self.api=OddsApiService(self.session);self.session.reset_mock()
                self.session.get.side_effect=[failure]
                with self.assertRaises(DataSourceError) as caught:self.api.get('sports/americanfootball_nfl/events/event/odds')
                self.assertEqual(self.session.get.call_count,1)
                self.assertNotIn(PRIMARY,str(caught.exception));self.assertNotIn(BACKUP,str(caught.exception))

    def test_charged_quota_error_is_not_submitted_twice(self):
        self.session.get.side_effect=[exhausted(last=17)]
        with self.assertRaises(DataSourceError):self.api.get('sports/americanfootball_nfl/events/event/odds')
        self.assertEqual(self.session.get.call_count,1)

    def test_both_empty_keys_stop_without_a_loop(self):
        self.session.get.side_effect=[exhausted(),exhausted()]
        with self.assertRaisesRegex(DataSourceError,'All configured'):self.api.get('sports/americanfootball_nfl/events/event/odds')
        with self.assertRaises(DataSourceError):self.api.get('sports/americanfootball_nfl/events/event/odds')
        self.assertEqual(self.session.get.call_count,2)

    def test_identical_keys_are_counted_once_and_backup_can_be_used_alone(self):
        self.session.get.return_value=response()
        self.session.get.side_effect=None
        with patch.dict(os.environ,{'ODDS_API_KEY_2':PRIMARY}):
            self.assertEqual(len(self.api.usage().accounts),1)
        with patch.dict(os.environ,{'ODDS_API_KEY':'','ODDS_API_KEY_2':BACKUP}):
            self.assertEqual(self.api.account_ids(),[B])
            self.assertEqual(self.api.usage().accounts[0].account_id,B)

    def test_partial_and_stale_usage_is_labeled_and_not_fabricated(self):
        self.session.get.side_effect=[response(status=401,code='INVALID_KEY',headers=False),response(used=10,remaining=490)]
        usage=self.api.usage()
        self.assertEqual(usage.used,10);self.assertEqual(usage.remaining,490)
        self.assertIsNone(usage.accounts[0].usage);self.assertTrue(usage.stale)
        self.assertIn('unknown',usage.notice)
        self.session.get.side_effect=[response(used=20,remaining=480),response(used=30,remaining=470)]
        self.api.usage(refresh=True)
        self.session.get.side_effect=[requests.ConnectionError(PRIMARY),response(used=40,remaining=460)]
        usage=self.api.usage(refresh=True)
        self.assertEqual(usage.used,60);self.assertTrue(usage.accounts[0].usage.stale)
        self.assertNotIn(PRIMARY,usage.notice)

    def test_success_without_headers_does_not_reissue_odds(self):
        self.session.get.return_value=response({},headers=False)
        self.api.get('sports/americanfootball_nfl/events/event/odds')
        self.assertEqual(self.session.get.call_count,1)

    def test_concurrent_requests_switch_only_after_the_first_rejection(self):
        first=True
        def reply(url,**kwargs):
            nonlocal first
            if kwargs['params']['apiKey']==PRIMARY and first:
                first=False;return exhausted()
            return response(last=1)
        self.session.get.side_effect=reply
        with ThreadPoolExecutor(max_workers=4) as pool:
            results=list(pool.map(lambda i:self.api.get(f'sports/americanfootball_nfl/events/{i}/odds'),range(4)))
        self.assertTrue(all(r.odds_account_id==B for r in results))
        self.assertEqual(self.keys_sent().count(PRIMARY),1)
        self.assertEqual(self.keys_sent().count(BACKUP),4)

    def test_actual_paying_account_is_saved_and_history_survives_switch_for_all_sports(self):
        for cls in (NflMarketService,NbaMarketService,NcaafMarketService):
            self.api=OddsApiService(self.session);self.session.reset_mock()
            game,event,body=fixture(cls)
            self.session.get.side_effect=[response([event]),exhausted(),response(body,used=17,remaining=483,last=17)]
            markets=self.market(cls)
            saved=markets.pull(game,'click-'+cls.sport)
            self.assertEqual(saved['api_account_id'],B)
            with closing(markets._connect()) as db:
                self.assertEqual(db.execute(f'SELECT account FROM {markets.table}').fetchone()[0],B)
            self.assertEqual(markets.history('123')[0]['event_id'],event['id'])
            self.assertEqual(markets.pull(game,'click-'+cls.sport)['csv_file'],saved['csv_file'])
            self.assertEqual(self.session.get.call_count,3)
            rows=markets.usage_log.records([P,B])
            sport_rows=[r for r in rows if r['sport']==cls.sport]
            self.assertEqual(sum(r['credits'] or 0 for r in sport_rows),17)
            self.assertEqual({r['account_id'] for r in sport_rows},{P,B})
        for path in self.root.rglob('*'):
            if path.is_file() and path.suffix in {'.csv','.json'}:
                contents=path.read_text(encoding='utf-8-sig')
                self.assertNotIn(PRIMARY,contents);self.assertNotIn(BACKUP,contents)

    def test_each_sportsbook_uses_its_own_prices_and_snapshot_archive(self):
        for service_type,prop in [(NflMarketService,'player_pass_yds'),(NbaMarketService,'player_points'),
                                  (NcaafMarketService,'player_pass_yds')]:
            game,event,fanduel=fixture(service_type)
            markets = [
                dict(key='alternate_totals',outcomes=[dict(name='Over',point=44.5,price=-105)]),
                dict(key='totals',outcomes=[dict(name='Over',point=44.5,price=-120)]),
                dict(key='h2h',outcomes=[dict(name=event[side+'_team'],price=100) for side in ('home','away')]),
                dict(key=prop,outcomes=[dict(name='Over',point=19.5,price=-125,description='Fixture Player')]),
            ]
            draftkings={**fanduel,'bookmakers':fanduel['bookmakers']+[dict(key='draftkings',markets=markets)]}
            betmgm={**draftkings,'bookmakers':draftkings['bookmakers']+[dict(key='betmgm',markets=markets)]}
            original=self.market(service_type)
            book=service_type(self.api,original.path,original.csv_directory,original.usage_log,bookmaker='draftkings')
            mgm=service_type(self.api,original.path,original.csv_directory,original.usage_log,bookmaker='betmgm')
            self.session.reset_mock()
            self.session.get.side_effect=[response([event]),response(fanduel,last=1),
                                          response([event]),response(draftkings,last=4),
                                          response([event]),response(betmgm,last=3)]
            saved=original.pull(game,'same-click')
            snapshot=book.pull_paid(game,'same-click')
            self.assertEqual(self.session.get.call_args.kwargs['params']['bookmakers'],'draftkings')
            self.assertEqual(snapshot['bookmaker'],'draftkings')
            self.assertEqual(snapshot['cost'],4)
            self.assertNotEqual(snapshot['usage_log_id'],saved['usage_log_id'])
            self.assertEqual(len(snapshot['rows']),4)
            self.assertEqual([r['odds'] for r in snapshot['rows'] if r['market_key']=='alternate_totals'],[-120])
            self.assertEqual([r['line'] for r in snapshot['rows'] if r['market']=='Moneyline'],[0,0])
            self.assertIn(prop+'_alternate',[r['market_key'] for r in snapshot['rows']])
            self.assertEqual([row['bookmaker'] for row in book.history('123')],['draftkings'])
            self.assertEqual([row['bookmaker'] for row in original.history('123')],['fanduel'])
            self.assertEqual(book.pull_paid(game,'same-click')['csv_file'],snapshot['csv_file'])
            mgm_snapshot = mgm.pull(game, 'same-click')
            self.assertEqual(self.session.get.call_args.kwargs['params']['bookmakers'], 'betmgm')
            self.assertIn(prop, self.session.get.call_args.kwargs['params']['markets'].split(','))
            self.assertEqual(mgm_snapshot['bookmaker'], 'betmgm')
            self.assertEqual(mgm_snapshot['rows'], snapshot['rows'])
            self.assertNotIn(mgm_snapshot['usage_log_id'], {saved['usage_log_id'], snapshot['usage_log_id']})
            self.assertEqual([row['bookmaker'] for row in mgm.history('123')], ['betmgm'])
            self.assertEqual(mgm.csv_directory, original.csv_directory / 'betmgm')
            self.assertTrue((mgm.csv_directory / mgm_snapshot['csv_file']).is_file())
            self.assertEqual(mgm.pull(game, 'same-click')['csv_file'], mgm_snapshot['csv_file'])
            self.assertEqual(self.session.get.call_count, 6)

    def test_failed_backup_request_is_attributed_and_not_charged_twice(self):
        game,event,_=fixture();markets=self.market()
        self.session.get.side_effect=[response([event]),exhausted(),requests.Timeout(PRIMARY)]
        with self.assertRaises(DataSourceError):markets.pull(game,'failed')
        rows=markets.usage_log.records([P,B])
        self.assertEqual(len(rows),2)
        self.assertEqual(next(r['credits'] for r in rows if r['account_id']==P),0)
        self.assertIsNone(next(r['credits'] for r in rows if r['account_id']==B))
        with self.assertRaises(DataSourceError):markets.pull(game,'failed')
        self.assertEqual(self.session.get.call_count,3)

    def test_original_and_backup_snapshots_remain_visible_and_recover_the_combined_ledger(self):
        game,event,body=fixture();markets=self.market()
        self.session.get.side_effect=[response([event]),response(body,last=17),response([event]),exhausted(),response(body,last=17)]
        markets.pull(game,'first');markets.pull(game,'second')
        self.assertEqual(len(markets.history('123')),2)
        markets.usage_log.path.unlink()
        markets.export_existing()
        rows=markets.usage_log.records([P,B])
        self.assertEqual(len(rows),3);self.assertEqual(sum(r['credits'] for r in rows),34)
        with patch.dict(os.environ,{'ODDS_API_KEY_2':''}):
            self.assertEqual(len(markets.history('123')),1)

    def test_selected_export_read_is_scoped_and_falls_back_to_sqlite(self):
        game, event, body = fixture()
        markets = self.market()
        self.session.get.side_effect = [response([event]), exhausted(), response(body, last=17)]
        saved = markets.pull(game, 'selected')
        name = saved['csv_file']
        with patch.object(markets, 'history', side_effect=AssertionError('Selected exports need no archive scan')):
            selected = markets.saved_snapshot('123', name)
        self.assertEqual(selected['rows'], saved['rows'])
        self.assertIsNone(markets.saved_snapshot('456', name))
        with patch.dict(os.environ, {'ODDS_API_KEY_2': ''}):
            self.assertIsNone(markets.saved_snapshot('123', name))
        (markets.csv_directory / name).unlink()
        self.assertEqual(markets.saved_snapshot('123', name)['rows'], saved['rows'])
        self.assertEqual(self.session.get.call_count, 3)

    def test_browsing_merges_export_and_database_metadata_without_credit_log_work(self):
        game, event, body = fixture()
        markets = self.market()
        self.session.get.side_effect = [response([event]), response(body, last=17)]
        database = markets.pull(game, 'database')
        archive = {**database, 'pulled_at': '2030-01-01T00:00:00Z'}
        markets._export_csv(archive, B)
        (markets.csv_directory / database['csv_file']).unlink()
        markets.usage_log.path.unlink()

        with patch.object(markets, '_saved_account', side_effect=AssertionError('Browse loads only metadata')):
            options = markets.snapshot_options('123')
            self.assertEqual([item['csv_file'] for item in options], [archive['csv_file'], database['csv_file']])
            self.assertFalse(any({'account_id', 'rows', 'raw_response'} & item.keys() for item in options))
            self.assertEqual(markets.latest_pull_times(['123', '456']), {'123': {'pulled_at': archive['pulled_at']}})
            with patch.dict(os.environ, {'ODDS_API_KEY_2': ''}):
                self.assertEqual(markets.latest_pull_times(['123']), {'123': {'pulled_at': database['pulled_at']}})
                self.assertEqual([item['csv_file'] for item in markets.snapshot_options('123')], [database['csv_file']])

        self.assertFalse(markets.usage_log.path.exists())
        self.assertEqual(markets.saved_snapshot('123', database['csv_file'])['rows'], database['rows'])
        self.assertEqual(self.session.get.call_count, 2)

    def test_dashboard_combines_quota_and_history_for_five_keys_without_exposing_keys(self):
        self.check_dashboard_accounts(5)

    def test_dashboard_combines_quota_and_history_for_six_keys_without_exposing_keys(self):
        self.check_dashboard_accounts(6)

    def check_dashboard_accounts(self, count):
        game,event,body=fixture();markets=self.market()
        keys = [PRIMARY, BACKUP, SECOND_BACKUP, THIRD_BACKUP, FOURTH_BACKUP, FIFTH_BACKUP][:count]
        labels = ['Primary (ODDS_API_KEY)', 'Backup (ODDS_API_KEY_2)', 'Second backup (ODDS_API_KEY_3)',
                  'Third backup (ODDS_API_KEY_4)', 'Fourth backup (ODDS_API_KEY_5)', 'Fifth backup (ODDS_API_KEY_6)'][:count]
        env = patch.dict(os.environ, {f'ODDS_API_KEY_{i}': k for i, k in enumerate(keys[2:], 3)})
        env.start();self.addCleanup(env.stop)
        self.session.get.side_effect = [response([event]), *(exhausted() for _ in keys[:-1]), response(body, last=17)]
        saved = markets.pull(game, 'page')
        self.assertEqual(saved['api_account_id'], sha256(keys[-1].encode()).hexdigest())
        self.assertEqual(self.keys_sent(), [PRIMARY, *keys])
        entered, release = Event(), Event()
        replies = iter([*(response(used=500, remaining=0) for _ in keys[:-1]), response(used=17, remaining=483)])
        def check_quota(*args, **kwargs):
            entered.set()
            if not release.wait(5):
                raise AssertionError('Fixture quota check was not released')
            return next(replies)
        self.session.get.side_effect = check_quota
        app=create_app(service=Mock(path=self.root/'data.sqlite3'),odds_service=self.api,nfl_market_service=markets,
                       nba_market_service=Mock(),ncaaf_market_service=Mock(),api_usage_log=markets.usage_log,
                       schedule_service=Mock(),kalshi_service=Mock(),polymarket_service=Mock())
        callbacks=callback_functions(app)
        from dash import _callback_context
        context = _callback_context.CallbackContext
        def trigger(name):
            return patch.object(context, 'triggered_id', property(lambda _: name))
        try:
            with trigger('odds-refresh'):
                _, _, status, pending = callbacks['odds_usage']('ODDS_API', 1, 0)
            self.assertTrue(pending)
            self.assertIn('Checking credit balances', status)
            self.assertTrue(entered.wait(2))
            with trigger('nav-odds-active'):
                _, _, _, history, _, log_pending = callbacks['logged_usage']('ODDS_API', 0, 0, None)
            self.assertEqual(sum(r['credits'] for r in history), 17)
        finally:
            release.set()
        def poll(name, was_pending, *args):
            deadline = monotonic() + 5
            with trigger('odds-load-poll'):
                while monotonic() < deadline:
                    try:
                        return callbacks[name](*args, 1, was_pending)
                    except PreventUpdate:
                        sleep(.01)
            self.fail(f'{name} did not finish')
        graph, metrics, status, pending = poll('odds_usage', True, 'ODDS_API', 1, 0)
        self.assertFalse(pending)
        if log_pending:
            _, _, _, history, _, _ = poll('logged_usage', True, 'ODDS_API', 0, 0, None)
        self.assertEqual(list(graph.figure.data[0].values),[500*(count-1)+17,483])
        from dash._utils import to_json as dash_json
        rendered=dash_json(metrics)
        for label in labels:
            self.assertIn(label, rendered)
        self.assertEqual(sum(r['credits'] for r in history),17)
        self.assertEqual([row['account'] for row in history if row['credits']], [labels[-1]])
        with app.server.test_client() as client:
            layout_response = client.get('/_dash-layout')
            self.assertEqual(layout_response.status_code, 200)
            layout = json.dumps(layout_response.get_json())
        for key in keys:
            self.assertNotIn(key, rendered)
            self.assertNotIn(key, layout)
        self.assertEqual(self.keys_sent()[1+len(keys):], keys)


if __name__=='__main__':main()

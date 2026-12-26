"""Offline first-response, cache integrity and large report regression checks."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
from threading import Event
from unittest import TestCase, main
from unittest.mock import Mock, patch

import pandas as pd
from dash._utils import to_json

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.dashboard import create_app
from app.sections.backtesting.backtesting_results import render
from app.sections.backtesting.performance_summary import PerformanceSummaries
from app.sections.backtesting.report_pages import ReportPages, ReportView
from scripts.callback_fixtures import callback_functions
from sports_analytics.backtesting_service import BacktestingService, evaluated_records
from sports_analytics.dashboard_reports import DashboardBacktestingService
from sports_analytics.data import DataSourceError, Query
from sports_analytics.display_time import EASTERN
from sports_analytics.kalshi import KalshiService
from sports_analytics.page_cache import GameCatalogs
from sports_analytics.schedule import ScheduleService
from sports_analytics.service import DataService
from check_backtesting import saved_game_report


SCOPE = 'NBA', 'game-outcome', 'ppp'


class LocalData(TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.data = DataService(self.root / 'history.sqlite3')
        self.service = self.reopen()
        self.directory = self.service.root / 'nba/game-outcome/ppp'
        self.directory.mkdir(parents=True)
        self.path = self.directory / ('a' * 64 + '.json')
        self.report = saved_game_report()
        self.save()

    def reopen(self):
        return DashboardBacktestingService(root=self.root / 'reports', data=self.data, publish_latest=False)

    def save(self):
        self.path.write_text(json.dumps(dict(result=self.report)), encoding='utf-8')

    def test_index_matches_original_after_restart_edit_and_archive_fallback(self):
        archive = self.service.ensure_exports(self.report) / 'report.json'
        original = BacktestingService(root=self.service.root, publish_latest=False)
        expected = original.history(*SCOPE)
        self.assertEqual(self.service.history(*SCOPE), expected)
        index, = (self.service.root / '.dashboard').glob('*.idx')
        self.assertLess(index.stat().st_size, self.path.stat().st_size)
        with patch('sports_analytics.dashboard_reports.report_summary', side_effect=AssertionError('reparsed')):
            reopened = self.reopen()
            reopened.history(*SCOPE)[0]['entity_label'] = 'modified'
            self.assertEqual(reopened.history(*SCOPE), expected)
        self.report['context']['entity_label'] = 'New label'
        self.save()
        self.assertEqual(reopened.history(*SCOPE)[0]['entity_label'], 'New label')
        self.path.unlink()
        self.assertEqual(reopened.history(*SCOPE), expected)
        index.write_bytes(b'broken')
        self.assertEqual(self.reopen().history(*SCOPE), expected)
        archive.unlink()
        self.assertEqual(reopened.history(*SCOPE), [])
        self.assertEqual(self.reopen().history(*SCOPE), [])
        self.assertEqual(reopened.history('NBA', '../bad', 'ppp'), [])

    def test_concurrent_index_reads_and_readonly_disk(self):
        from sports_analytics.dashboard_reports import report_summary
        with patch('sports_analytics.dashboard_reports.report_summary', wraps=report_summary) as read:
            with ThreadPoolExecutor(max_workers=4) as pool:
                rows = list(pool.map(lambda _: self.service.history(*SCOPE), range(12)))
            self.assertEqual(read.call_count, 1)
            self.assertTrue(all(row == rows[0] for row in rows))
        self.report['records'].append(self.report['records'][0])
        self.save()
        with patch('sports_analytics.dashboard_reports.os.replace', side_effect=PermissionError):
            self.assertEqual(self.service.history(*SCOPE)[0]['evaluated'], 3)
        self.assertFalse(list((self.service.root / '.dashboard').glob('*.tmp')))

    def test_saved_comparison_reuses_identical_output_and_invalidates(self):
        manager = PerformanceSummaries(self.service, watch=False)
        context = dict(sport='NBA', group='game-outcome')
        args = context, 'margin', '__all__'
        manifest = manager.latest(*args)
        expected = to_json(manager.presentation(manifest, 'margin', 5))
        reopened = PerformanceSummaries(self.reopen(), watch=False)
        with patch.object(reopened.backtesting, 'saved', side_effect=AssertionError('reparsed')):
            self.assertEqual(reopened.latest(*args), manifest)
            self.assertEqual(to_json(reopened.presentation(manifest, 'margin', 5)), expected)
        with patch.object(reopened, 'reports', wraps=reopened.reports) as read:
            reopened.presentation(manifest, 'margin', 7)
            read.assert_called_once()
        self.report['created_at'] = '2025-12-20T00:00:00Z'
        self.save()
        changed = reopened.latest(*args)
        self.assertNotEqual(changed['created_at'], manifest['created_at'])
        self.path.unlink()
        self.assertIsNone(reopened.latest(*args))

    def test_selector_cutoff_and_menu_follow_clock_and_input_changes(self):
        selectors = self.service.selectors
        now = pd.Timestamp('2025-04-01', tz='UTC')
        selectors.now = lambda: now
        frame = pd.DataFrame(dict(
            event_date=[now - pd.Timedelta(days=2), now - pd.Timedelta(days=1), now],
            available_at=[now - pd.Timedelta(days=1), now, now - pd.Timedelta(hours=1)],
            entity_id=['a','b','c'], entity_name=['A','B','C'], team=['BOS','ATL','CLE'], pts=[1,2,3]))
        with patch.object(selectors._source, 'player_inputs', return_value=frame) as read:
            options, teams = selectors.player_menu('NBA')
            self.assertEqual(teams, ['BOS'])
            options.clear()
            self.assertEqual(len(selectors.player_menu('NBA')[0]), 1)
            now += pd.Timedelta(seconds=1)
            self.assertEqual(len(selectors.player_menu('NBA')[0]), 3)
            self.assertEqual(read.call_count, 1)
            with self.data.connect():
                pass
            selectors.player_menu('NBA')
            self.assertEqual(read.call_count, 2)
            with self.assertRaises(ValueError):
                selectors.player_menu('../bad')

    def test_large_report_pages_keep_all_rows_and_export(self):
        report = self.report
        report['records'] = [dict(report['records'][i%2], game_id=str(i), actual_margin=i,
                                  label='C @ D' if i == 1200 else 'A @ B') for i in range(1201)]
        report['attempted'] = 1202
        self.save()
        app = create_app(service=self.data, backtesting_service=self.service)
        callbacks = callback_functions(app)
        pages = app._report_pages
        context = report['context']
        ref = pages.reference(report)
        self.assertLess(len(to_json(ref)), 300)
        self.assertIsNone(pages.resolve(ref, dict(context, sport='NFL'), self.service))
        self.assertIsNone(pages.resolve(dict(ref, run_id='b'*64), context, self.service))
        pane = render(report, pages=pages)
        self.assertLess(len(to_json(pane)), 50000)
        self.assertNotIn('C @ D', to_json(pane))
        token, = [key for key, (entry, _) in pages._views.items() if isinstance(entry, ReportView)]
        view = pages._read(token)
        self.assertEqual(len(view.records), 1201)
        self.assertEqual(view.table('predictions', 100, [], None)[0][0]['game'], 'C @ D')
        filters = dict(type='relational-operator', subType='>=', left=dict(value='actual'), right=dict(value=1180))
        rows, count = view.table('predictions', 1, [dict(column_id='actual', direction='desc')], filters)
        self.assertEqual((count, len(rows), rows[-1]['actual']), (2, 9, 1180))
        self.assertEqual(view.table('skipped', 0, [], None)[0][0]['reason'], 'Insufficient history')
        chart, _ = callbacks['report_chart'](1, dict(section='parity', view=token))
        self.assertEqual(len(chart.children[0].figure.data[0].x), 1201)
        download = callbacks['export_backtest'](1, ref, context, 'total')
        self.assertEqual(download['content'], pd.DataFrame(evaluated_records(report, 'total')).to_csv(index=False))
        self.assertEqual(ReportPages().resolve(ref, context, self.service)['records'], report['records'])

    def test_initial_request_reads_local_rows_without_refreshing(self):
        schedule = ScheduleService(self.root / 'schedule.sqlite3', background=True)
        with self.assertRaises(DataSourceError):
            schedule.load('NBA', saved_only=True)
        self.assertFalse(schedule.path.exists())
        now = datetime.now(timezone.utc)
        teams = [dict(homeAway=side, team=dict(displayName=side)) for side in ('away', 'home')]
        event = dict(id='101', date=(now+timedelta(hours=1)).isoformat(),
                     competitions=[dict(status=dict(type=dict(state='pre')), competitors=teams)])
        with sqlite3.connect(schedule.path) as db:
            db.execute('CREATE TABLE schedules (key TEXT PRIMARY KEY, fetched_at TEXT, payload TEXT)')
            db.execute('INSERT INTO schedules VALUES (?,?,?)', (
                f'NBA:{now.astimezone(EASTERN):%Y%m%d}', now.isoformat(), json.dumps([event])))
        db.close()
        app = create_app(service=self.data, schedule_service=schedule, backtesting_service=self.service)
        season = app.layout['season'].value
        data = pd.DataFrame([dict(game_id=str(i), entity_id='team', entity_name='Local team', team='ATL',
                                  opponent='BOS', season=season, week=None, event_date=pd.Timestamp('2023-01-01',tz='UTC')+
                                  pd.Timedelta(days=i), pts=90+i, plus_minus=i) for i in range(12)])
        with patch('sports_analytics.service.fetch', return_value=data):
            self.data.load(Query('NBA',season,'team'))
        client = app.server.test_client()
        def first(route, **kw):
            response = client.post('/_dashboard/first', json=dict(route=route, **kw))
            self.assertEqual(response.status_code, 200)
            self.assertTrue(response.cache_control.no_store)
            self.assertLess(response.content_length, 4096)
            return response.json
        with patch.object(schedule, '_day', side_effect=AssertionError('network')), \
             patch('sports_analytics.service.fetch', side_effect=AssertionError('network')):
            self.assertEqual(first('#nba-games')['rows'][0][1:3], ['away', 'home'])
            self.assertIsNone(first('#nfl-games'))
            self.assertEqual(first('#backtesting-summary')['rows'][0][-1], '2')
            self.assertIsNone(first('#backtesting-summary', sport='NFL'))
            self.assertIsNone(first('#historical-team?sport=NFL'))
            self.assertIsNone(first('#historical-team?sport=NBA&as_of=bad'))
            self.assertIsNone(first('#unrelated'))
            self.assertEqual(len(first('')['rows']), 8)
            self.assertEqual(client.post('/_dashboard/first', json={'route':None}).status_code, 400)
            self.assertEqual(client.post('/_dashboard/first', json={'route':'', 'sport':'../bad'}).status_code, 400)


class ExchangeCatalogChecks(TestCase):
    def test_kalshi_expired_discovery_stays_pending_until_fresh_games_arrive(self):
        now = datetime(2026, 12, 21, tzinfo=timezone.utc)
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        client = Mock()
        service = KalshiService(root, client=client, now=lambda: now, background=True)
        self.addCleanup(service._refresh.shutdown)
        client.json.return_value = dict(events=[dict(event_ticker='KXNBAGAME-26DEC21OLD')])
        service.games('NBA', 7)
        now += timedelta(days=2)
        cache = GameCatalogs(service, root, service.now)
        self.addCleanup(cache.tasks.queue.shutdown)
        started, release = Event(), Event()
        fresh = 'KXNBAGAME-26DEC23CHAORL'

        def fetch(*args, **kwargs):
            started.set()
            if not release.wait(5):
                raise AssertionError('Timed out waiting for the test to release discovery')
            return dict(events=[dict(event_ticker=fresh, title='Charlotte at Orlando')])

        client.json.side_effect = fetch
        try:
            initial = cache.read('NBA', 7)
            self.assertTrue(started.wait(3))
            self.assertTrue(initial['pending'] and initial['updating'])
            self.assertEqual(initial['games'], [])
            self.assertTrue(cache.read('NBA', 7, poll=True)['pending'])
        finally:
            release.set()
        cache.tasks.queue.tasks.join()
        result = cache.read('NBA', 7, poll=True)
        self.assertFalse(result['updating'])
        self.assertEqual([game['id'] for game in result['games']], [fresh])
        self.assertEqual(cache.saved('NBA', 7)['games'], result['games'])
        self.assertEqual(client.json.call_count, 2)

    def test_provider_restart_coalesces_work_and_preserves_good_data(self):
        now = datetime(2026, 1, 1, tzinfo=timezone.utc)
        game = dict(sport='NBA', title='Away at Home', id='A', events=['A'], start=(now+timedelta(hours=1)).isoformat())
        catalog = dict(sport='NBA', games=[game], fetched_at=now.isoformat())
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        service = Mock()
        service.games.return_value = catalog
        def create():
            cache = GameCatalogs(service, root, lambda: now)
            self.addCleanup(cache.tasks.queue.shutdown)
            return cache
        original = create()
        original.read('NBA', 7)
        original.tasks.queue.tasks.join()
        path, = root.glob('*.json')
        payload = path.read_bytes()
        release = Event()
        def failed(*args, **kwargs):
            release.wait(3)
            raise DataSourceError('Disconnected')
        service.games.side_effect = failed
        restored = create()
        try:
            for _ in range(3):
                result = restored.read('NBA', 7)
                self.assertEqual(result['games'], [game])
                self.assertTrue(result['updating'])
                result['games'].clear()
        finally:
            release.set()
        restored.tasks.queue.tasks.join()
        self.assertEqual(service.games.call_count, 2)
        result = restored.read('NBA', 7, poll=True)
        self.assertIn('Disconnected', result['notices'][0])
        self.assertFalse(result['updating'])
        self.assertEqual(path.read_bytes(), payload)
        self.assertIsNone(restored.saved('NFL', 7))
        now += timedelta(hours=14)
        self.assertEqual(restored.saved('NBA', 7)['games'], [])
        now += timedelta(hours=11)
        self.assertIsNone(restored.saved('NBA', 7))
        path.write_bytes(b'corrupt')
        self.assertIsNone(restored.saved('NBA', 7))
        with self.assertRaises(ValueError):
            restored.saved('NBA', 90)


if __name__ == '__main__':
    main()

"""DraftKings uses the full sportsbook workspace with its own quotes and controls."""
from datetime import datetime, timedelta, timezone
import json
import requests
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
from unittest import TestCase, main
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.dashboard import create_app
from app.sections.markets.market_view import market_sections, player_probability_chart
from app.sections.markets.prop_probability import sportsbook_line
from app.sections.markets.schedule import game_card
from app.sections.parlay.callbacks import active_slip
from app.shell.navigation import full_market_label, market_detail_labels
from models.Game_Outcome.PPP.PPP import MarketProbability, PPPForecast
from scripts.callback_fixtures import callback_functions
from sports_analytics.filtered_results import FilteredResults
from sports_analytics.historical_links import history_target
from sports_analytics.data import DataSourceError
from sports_analytics.draftkings_public import PUBLIC_SOURCE
from sports_analytics.nba_markets import NBA_MARKETS, NbaMarketService
from sports_analytics.ncaaf_markets import NcaafMarketService
from sports_analytics.nfl_markets import NflMarketService
from sports_analytics.nfl_markets import NFL_MARKETS, snapshot_data, sportsbook_markets
from sports_analytics.parlay import quote_key
from check_mispricing import components

GAME = dict(id='123', start='2026-12-20T23:00:00Z', time_tbd=False, neutral=False, venue='Garden',
            location='Boston', home=dict(name='Boston Celtics', abbreviation='BOS'),
            away=dict(name='Charlotte Hornets', abbreviation='CHA'))
ROUTE = '#nba-draftkings-game-123'
STAMP = '2026-12-20T18:00:00Z'


def snapshot():
    event = dict(id='event', home_team=GAME['home']['name'], away_team=GAME['away']['name'],
                 commence_time=GAME['start'])
    points = dict(name='Over', description='Player A', point=19.5, price=105)
    lines = [
        dict(key='h2h', outcomes=[dict(name=event[k], price=-110) for k in ('home_team','away_team')]),
        dict(key='spreads', outcomes=[dict(name='Boston Celtics', point=5.5, price=-110)]),
        dict(key='alternate_spreads', outcomes=[dict(name='Boston Celtics', point=6.5, price=-120)]),
        dict(key='totals', outcomes=[dict(name='Over', point=250.5, price=110)]),
        dict(key='player_points', outcomes=[points, dict(points, name='Under', price=-120)]),
        dict(key='player_points_alternate', outcomes=[dict(points, price=120), dict(points, point=14.5)]),
        dict(key='player_points_rebounds_alternate', outcomes=[dict(points, point=23.5)]),
    ]
    payload = dict(id='event', bookmakers=[dict(key='draftkings', markets=lines)])
    data = snapshot_data(payload, event, GAME['id'], {}, sportsbook_markets(NBA_MARKETS),
                         'NBA', bookmaker_key='draftkings')
    return dict(data, pulled_at=STAMP, csv_file='dk.csv')


class PublicDraftKingsChecks(TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.api = Mock()
        self.api.account_ids.side_effect = DataSourceError("No API key")
        self.service = NbaMarketService(self.api, self.root/'markets.db', bookmaker='draftkings')
        now = datetime.now(timezone.utc)
        self.stamp = (now - timedelta(minutes=4)).isoformat()
        self.game = dict(GAME, start=(now + timedelta(hours=1)).isoformat(), token='private')
        self.prices = [
            dict(key='h2h', outcomes=[dict(name=GAME[side]['name'], price=-110) for side in ('home','away')]),
            dict(key='spreads', outcomes=[dict(name='Boston Celtics', point=5.5, price=-120),
                                         dict(name='Charlotte Hornets', point=-5.5, price=105)]),
            dict(key='totals', outcomes=[dict(name=side, point=250.5, price=-110) for side in ('Over','Under')]),
            dict(key='player_points', outcomes=[dict(name='Over', description='Ignore', point=10.5, price=-110)]),
        ]
        self.book = dict(key='draftkings', last_update=self.stamp, markets=self.prices)
        self.event = dict(id='a'*32, sport_key=self.service.sport_key, commence_time=self.game['start'],
                          home_team='Boston Celtics', away_team='Charlotte Hornets',
                          bookmakers=[dict(self.book, key='fanduel'), self.book])
        network = patch('requests.sessions.Session.request', side_effect=AssertionError('No network'))
        network.start()
        self.addCleanup(network.stop)

    def test_free_by_default_reusable_across_clicks_and_offline_without_keys(self):
        for cls in (NbaMarketService, NflMarketService, NcaafMarketService):
            service = cls(self.api, self.root/'test.db', bookmaker='draftkings')
            event = dict(self.event, sport_key=service.sport_key)
            with patch('sports_analytics.draftkings_public.requests.get') as download:
                response = download.return_value.__enter__.return_value
                response.status_code = 200
                response.iter_content.return_value = [json.dumps([event]).encode()]
                saved = service.pull(self.game, 'click')
                self.assertEqual(service.pull(self.game, 'again')['csv_file'], saved['csv_file'])
                download.assert_called_once()
                self.assertEqual(download.call_args.args, (
                    f'https://raw.githubusercontent.com/kevbowl/odds-fetcher/main/odds/{service.sport.lower()}.json',))
                self.assertFalse(download.call_args.kwargs['allow_redirects'])
                self.assertNotIn('params', download.call_args.kwargs)
            self.assertEqual(saved['source'], PUBLIC_SOURCE)
            self.assertEqual(saved['pulled_at'], self.stamp)
            self.assertEqual(saved['cost'], 0)
            self.assertEqual(saved['returned'], ['h2h','spreads','totals'])
            self.assertEqual(len(saved['rows']), 6)
            self.assertNotIn('token', saved['game'])
            self.assertNotIn('fanduel', str(saved['raw_response']))
            self.assertEqual(len(service.snapshot_options('123')), 1)
            offline = cls(None, service.path, bookmaker='draftkings')
            self.assertEqual(offline.latest_pull_times(['123'])['123']['pulled_at'], self.stamp)
            self.assertEqual(offline.saved_snapshot('123', saved['csv_file'])['rows'], saved['rows'])
            self.assertEqual(offline.latest(['123'])['123']['source'], PUBLIC_SOURCE)
            self.assertFalse(service.usage_log.path.exists())
        self.api.get.assert_not_called()
        self.api.account_id.assert_not_called()

    def test_skip_invalid_pairs_and_stale_markets(self):
        self.prices[0]['last_update'] = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
        self.prices[1]['outcomes'][0]['point'] = -5.5
        with patch.object(self.service.public_board, 'events', return_value=[self.event]):
            saved = self.service.pull(self.game, 'partial')
            self.assertEqual(saved['returned'], ['totals'])
            self.assertEqual(saved['missing'], ['h2h','spreads'])
            self.prices[2]['outcomes'][0]['price'] = 1.9
            with self.assertRaisesRegex(DataSourceError, 'No valid DraftKings'):
                self.service.pull(self.game, 'invalid')
            self.assertEqual(len(self.service.history('123')), 1)
        self.api.get.assert_not_called()

    def test_missing_stale_ambiguous_live_or_wrong_book_never_calls_api(self):
        now = datetime.now(timezone.utc)
        for events in ([], [self.event, self.event], [dict(self.event, sport_key='americanfootball_nfl')],
                       [dict(self.event, home_team='Miami Heat')],
                       [dict(self.event, commence_time=(now-timedelta(minutes=1)).isoformat())],
                       [dict(self.event, bookmakers=[self.event['bookmakers'][0]])],
                       [dict(self.event, bookmakers=[dict(self.book, last_update=STAMP+'invalid')])]):
            with self.subTest(events=len(events)), patch.object(self.service.public_board, 'events', return_value=events):
                with self.assertRaisesRegex(DataSourceError, 'No DraftKings API credits used'):
                    self.service.pull(self.game, 'click')
        for minutes in (-31, 10):
            self.book['last_update'] = (now + timedelta(minutes=minutes)).isoformat()
            with patch.object(self.service.public_board, 'events', return_value=[self.event]):
                with self.assertRaisesRegex(DataSourceError, 'No valid DraftKings'):
                    self.service.pull(self.game, 'click')
        self.assertFalse(self.service.csv_directory.exists())
        self.api.get.assert_not_called()

    def test_network_error_has_no_paid_fallback(self):
        with patch('sports_analytics.draftkings_public.requests.get', side_effect=requests.Timeout) as download:
            with self.assertRaisesRegex(DataSourceError, 'No DraftKings API credits used'):
                self.service.pull(self.game, 'free')
            self.assertEqual(download.call_count, 2)
        self.assertFalse(self.api.mock_calls)

    def test_fanduel_early_board_is_scoped_and_does_not_increase_credits(self):
        service = NbaMarketService(self.api, self.root/'fd.db')
        self.api.account_id.return_value = 'test'
        self.api.get.return_value.json.return_value = []
        with patch.object(service.public_board,'events',return_value=[self.event]):
            early = service.pull(self.game,'missing')
            self.api.get.assert_called_once_with('sports/basketball_nba/events')
            self.assertEqual(early['cost'],0)
            self.assertEqual(early['bookmaker'],'fanduel')
            self.assertNotIn('draftkings',str(early['raw_response']))
            self.assertEqual(len(early['rows']),6)
            self.assertEqual(service.saved_snapshot('123',early['csv_file'])['rows'],early['rows'])
            self.assertFalse(self.service.history('123'))
            self.api.get.reset_mock()
            events = SimpleNamespace(json=lambda:[self.event])
            empty = SimpleNamespace(json=lambda:dict(id=self.event['id'],bookmakers=[]),
                                    headers={'x-requests-last':'0'})
            self.api.get.side_effect = [events,empty]
            self.assertEqual(service.pull(self.game,'empty')['csv_file'],early['csv_file'])
            self.assertEqual(self.api.get.call_count,2)
            self.assertEqual(len(service.snapshot_options('123')),1)
            with self.assertRaises(DataSourceError):
                service.pull(self.game,'empty')
            self.assertEqual(self.api.get.call_count,2)

    def test_fanduel_rejects_other_dates_and_books(self):
        service = NbaMarketService(None, self.root/'fd.db')
        later = (datetime.fromisoformat(self.game['start'])+timedelta(days=2)).isoformat()
        for event in [dict(self.event,commence_time=later),dict(self.event,bookmakers=[self.book])]:
            with patch.object(service.public_board,'events',return_value=[event]), self.assertRaises(DataSourceError):
                service.pull_public(self.game)
        self.assertFalse(service.snapshot_options('123'))


class DraftKingsChecks(TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        network = patch('requests.sessions.Session.request', side_effect=AssertionError('No network'))
        network.start()
        self.addCleanup(network.stop)
        self.data = snapshot()
        self.dk = Mock(markets=sportsbook_markets(NBA_MARKETS))
        self.dk.history.return_value = [self.data]
        self.dk.pull.return_value = self.data
        self.fd = Mock()
        self.fd.history.return_value = [dict(self.data, bookmaker='fanduel', csv_file='fd.csv')]
        self.reports = FilteredResults(root/'reports.db', now=lambda:datetime(2026,12,20,tzinfo=timezone.utc))
        self.model = Mock()
        self.model.forecast.return_value = PPPForecast('BOS','CHA',116,110,12,18,dict(last_game_date='2026-12-18',as_of=STAMP))
        self.props = Mock()
        self.props.forecast.return_value = SimpleNamespace(forecasts={}, selection=lambda row:MarketProbability(.85,.15,0))
        self.app = create_app(service=Mock(path=root/'cache.db'), nba_market_service=self.fd,
                              draftkings_services={'NBA':self.dk}, nba_ppp_service=self.model,
                              whp_service=self.props, filtered_results_service=self.reports)
        self.cb = callback_functions(self.app)

    def test_fanduel_free_button_never_triggers_paid_pull(self):
        context = dict(GAME, sport='NBA', token='active')
        self.fd.pull_public.return_value = dict(self.data,bookmaker='fanduel',source=PUBLIC_SOURCE)
        with patch('app.sections.markets.callbacks.ctx',SimpleNamespace(triggered_id='market-detail-free')):
            result = self.cb['pull_game_detail'](3,0,1,context,'#nba-game-123','NBA','market')
        self.assertEqual(result['source'],PUBLIC_SOURCE)
        self.fd.pull_public.assert_called_once_with(context)
        self.fd.pull.assert_not_called()
        self.fd.pull_paid.assert_not_called()

    def test_cards_and_archives(self):
        for sport, package in [('NBA', NBA_MARKETS), ('NFL', NFL_MARKETS), ('NCAAF', NFL_MARKETS)]:
            prefix = '#'+sport.lower()+'-draftkings'
            card = game_card(GAME, sport, self.data, 'draftkings')
            self.assertIn(prefix+'-game-123', str(card))
            back, note = market_detail_labels(prefix+'-game-123')
            self.assertEqual(back, prefix+'-market')
            self.assertIn("0 API credits", note)
            self.assertIn("Get free lines", str(card))
            self.assertIn(f'{len(sportsbook_markets(package))} API credits', full_market_label(sport))
            self.assertIn(note, str(card))
        context = dict(GAME, sport='NBA', token='old')
        with patch('app.sections.markets.callbacks.ctx', SimpleNamespace(triggered_prop_ids={'nav-market.data':1})):
            _, _, header, options, selected, opened = self.cb['open_game'](
                ROUTE,'NBA','market',[GAME],None,'fd.csv',context)
        self.assertIn('DraftKings', str(header))
        self.assertEqual([option['value'] for option in options], ['dk.csv'])
        self.assertEqual(selected, 'dk.csv')
        self.assertEqual(opened['bookmaker'], 'draftkings')
        self.assertIn('error',self.cb['pull_game_detail'](1,0,0,context,ROUTE,'NBA','market'))
        self.dk.pull.assert_not_called()
        result = self.cb['pull_game_detail'](1,0,0,opened,ROUTE,'NBA','market')
        self.dk.pull.assert_called_once()
        self.assertEqual(self.cb['detail_pull_status'](result,'#nba-game-123'), [])
        self.dk.pull_paid.assert_not_called()
        self.dk.pull_paid.return_value = self.data
        trigger = SimpleNamespace(triggered_id='market-detail-full')
        with patch('app.sections.markets.callbacks.ctx',trigger):
            self.cb['pull_game_detail'](1,1,0,opened,ROUTE,'NBA','market')
            trigger.triggered_id = 'market-detail-pull'
            self.cb['pull_game_detail'](2,1,0,opened,ROUTE,'NBA','market')
        self.dk.pull_paid.assert_called_once()
        self.assertEqual(self.dk.pull.call_count, 2)
        self.fd.pull.assert_not_called()
        self.fd.history.assert_not_called()

    def test_all_categories_prices_and_history(self):
        tabs, _, status, _ = self.cb['snapshot_categories']('dk.csv', ROUTE, 'Game')
        self.assertEqual([tab.label for tab in tabs],
                         ['Game Lines','Points','Combos','Additional Information','Mispricing Filter'])
        self.assertIn('9 selections', str(status))
        self.assertIn('Alternate turnovers', str(status))
        for tab, count in [('Game',5),('Points',3),('Combos',1)]:
            sections = market_sections(self.data,tab,method='PPP' if tab=='Game' else 'WHP',lazy=False)
            elements = list(components(sections))
            prices = [c.children for c in elements if 'market-price-button' in getattr(c,'className','')]
            self.assertEqual(len(prices),count)
            if tab=='Points':
                self.assertEqual(prices,['+105','+105','-120'])
            if tab=='Game':
                self.assertEqual(sum(bool(getattr(c,'open',False)) for c in elements if 'sportsbook-market' in getattr(c,'className','')),3)
                self.assertIn('2 selections',str(sections))
                self.assertIn('Moneyline',str(sections))
                self.assertIn('Spreads',str(sections))
            for button in elements:
                if getattr(button,'className','')=='market-history-button market-history-link':
                    self.assertEqual(history_target(button.href)['origin'],ROUTE)
        line = sportsbook_line(next(row for row in self.data['rows'] if row['group']=='Points'))
        chart = player_probability_chart(self.data,line,{'WHP':self.props.forecast.return_value})
        self.assertIn('DraftKings implied',str(chart))
        self.assertIn('edge vs DraftKings',str(chart))
        self.assertNotIn('FanDuel',str(chart))

    def test_filter_and_parlay_stay_with_the_selected_book(self):
        request, _ = self.cb['request_quick_filter'](1,80,1,['PPP'],['WHP'],ROUTE,'dk.csv')
        self.cb['quick_filter_markets'](request,'Mispricing',ROUTE,'dk.csv',['PPP'],['WHP'],80,1,None)
        saved = self.reports.upcoming('NBA')
        props = [r for r in saved if r['category']=='Player Props']
        self.assertEqual(len(props),4)
        self.assertTrue(all(r['provider']=='DraftKings' and r['href']==ROUTE and r['probability']==.85 for r in props))
        self.assertNotIn('probability_policy',props[0])
        row = self.data['rows'][0]
        state = None
        for book, route, file in [('draftkings',ROUTE,'dk.csv'), ('fanduel','#nba-game-123','fd.csv')]:
            key = quote_key(dict(self.data,bookmaker=book),row,0)
            button = {'type':'parlay-add','key':key}
            with patch('app.sections.parlay.callbacks.ctx',SimpleNamespace(triggered_id=button)):
                state, _ = self.cb['update_parlay']([1],[],0,0,[button],[],route,file,state)
            self.assertEqual([leg['quote_key'] for leg in active_slip(state,route)['legs']], [key])
        self.assertEqual(len(active_slip(state,ROUTE)['legs']),1)
        self.assertNotEqual(active_slip(state,ROUTE)['legs'],active_slip(state,'#nba-game-123')['legs'])
        self.dk.pull.assert_not_called()
        self.fd.pull.assert_not_called()


if __name__ == '__main__':
    main()

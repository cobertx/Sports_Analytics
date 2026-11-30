"""Retain market views, skip hidden work, and reuse only current game catalogs."""
from pathlib import Path
import sys
import tempfile
from time import time
from types import SimpleNamespace
from unittest import TestCase,main
from unittest.mock import Mock,patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from dash import html, no_update
from dash.exceptions import PreventUpdate
from models.season_weights import POLICY_VERSION
from scripts.callback_fixtures import callback_functions
from app.dashboard import create_app
from sports_analytics.kalshi_analysis import FILTER
from app.sections.markets.mispricing import filter_context
from app.sections.exchanges import kalshi_view
import check_kalshi as fixtures


class MarketTransitionChecks(TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.schedule=Mock();self.markets=Mock();self.exchange=Mock();self.poly=Mock()
        self.markets.latest.return_value={}
        self.source=Mock(path=Path(self.tmp.name)/'cache.sqlite3')
        self.app=create_app(service=self.source,schedule_service=self.schedule,nfl_market_service=self.markets,
                            kalshi_service=self.exchange,polymarket_service=self.poly)
        self.cb=callback_functions(self.app)
        self.network=patch('requests.sessions.Session.request',side_effect=AssertionError('No external HTTP'))
        self.network.start();self.addCleanup(self.network.stop)

    def test_fanduel_departure_preserves_controls_snapshot_and_results_without_io(self):
        with self.assertRaises(PreventUpdate):
            self.cb['open_game']('#nfl-kalshi-market','NFL','kalshi',[],None,'saved.csv',{'id':'123'})
        with self.assertRaises(PreventUpdate):self.cb['snapshot_categories']('saved.csv','#nfl-kalshi-market','Game')
        with self.assertRaises(PreventUpdate):
            self.cb['show_saved_markets']('Game','saved.csv','#nfl-kalshi-market',None,'PPP','WHP',None,'kalshi')
        with self.assertRaises(PreventUpdate):
            self.cb['quick_filter_markets'](None,'Mispricing','#nfl-kalshi-market','saved.csv',['PPP'],['WHP'],75,5,None,'kalshi')
        self.markets.history.assert_not_called()
        shown=self.cb['open_game']('#nfl-games','NFL','market',[],None,'saved.csv',{'id':'123'})
        self.assertTrue(all(value is no_update for value in shown[2:]))

    def test_return_to_fanduel_game_does_not_reload_snapshots_or_rebuild_header(self):
        with patch('app.sections.markets.callbacks.ctx',SimpleNamespace(triggered_prop_ids={'market-url.hash':'market-url'})):
            result=self.cb['open_game']('#nfl-game-123','NFL','market',[],None,'saved.csv',dict(sport='NFL',id='123',token='same'))
        self.assertTrue(all(value is no_update for value in result));self.markets.history.assert_not_called()
        history=dict(context=['#nfl-game-123','saved.csv'],view_key=['Game','PPP','WHP',None,POLICY_VERSION])
        with patch('app.sections.markets.callbacks.ctx',SimpleNamespace(triggered_id='market-url')):
            shown=self.cb['show_saved_markets']('Game','saved.csv','#nfl-game-123',None,'PPP','WHP',history,'market')
        self.assertEqual(shown,(no_update,no_update));self.markets.history.assert_not_called()
        request=filter_context('#nfl-game-123','saved.csv',['PPP'],['WHP'],dict(probability=.75,edge=.05))
        previous=dict(context=['#nfl-game-123','saved.csv'],filter_key=request)
        with patch('app.sections.markets.callbacks.ctx',SimpleNamespace(triggered_id='market-url')):
            filtered=self.cb['quick_filter_markets'](request,'Mispricing','#nfl-game-123','saved.csv',['PPP'],['WHP'],75,5,previous,'market')
        self.assertEqual(filtered,(no_update,no_update));self.markets.history.assert_not_called()

    def test_fanduel_catalog_scope_expires_and_manual_refresh_always_works(self):
        scope=dict(sport='NFL',days=7,checked_at=time())
        with patch('app.sections.markets.schedule.ctx',SimpleNamespace(triggered_id='workspace-page')):
            with self.assertRaises(PreventUpdate):self.cb['upcoming_games']('market','NFL',7,0,0,None,[],scope)
        self.schedule.load.assert_not_called();self.markets.latest.assert_not_called()
        self.schedule.load.return_value=SimpleNamespace(games=[],fetched_at='2026-10-24T00:00:00Z',stale_days=[],failed_days=[])
        for trigger,stale_scope,days in [('workspace-page',dict(scope,checked_at=time()-301),7),
                                         ('workspace-page',scope,14),('market-refresh',scope,7),('market-timer',scope,7)]:
            with patch('app.sections.markets.schedule.ctx',SimpleNamespace(triggered_id=trigger)):
                result=self.cb['upcoming_games']('market','NFL',days,1,1,None,[],stale_scope)
            self.assertEqual(result[-1]['sport'],'NFL');self.assertEqual(result[-1]['days'],days)
            self.assertGreater(result[-1]['checked_at'],scope['checked_at']-1)
        self.assertEqual(self.schedule.load.call_count,4)

    def test_exchange_catalogs_reuse_current_window_and_keep_manual_and_timer_updates(self):
        for provider,service in [('kalshi',self.exchange),('polymarket',self.poly)]:
            previous=dict(sport='NFL',window_days=7,checked_at=time(),games=[],fetched_at='2026-10-24T00:00:00Z',notices=[])
            service.games.return_value=previous
            with patch('app.sections.exchanges.kalshi_callbacks.ctx',SimpleNamespace(triggered_id='workspace-page')):
                with self.assertRaises(PreventUpdate):self.cb[provider+'_games'](provider,'NFL',7,0,0,previous)
            service.games.assert_not_called()
            for trigger in [provider+'-list-refresh',provider+'-list-timer']:
                with patch('app.sections.exchanges.kalshi_callbacks.ctx',SimpleNamespace(triggered_id=trigger)):
                    self.cb[provider+'_games'](provider,'NFL',7,1,1,previous)
            self.assertEqual(service.games.call_count,2)
            with patch('app.sections.exchanges.kalshi_callbacks.ctx',SimpleNamespace(triggered_id='workspace-page')):
                self.cb[provider+'_games'](provider,'NFL',14,1,1,previous)
            self.assertEqual(service.games.call_count,3)

    def test_leaving_exchange_games_never_clears_retained_context_or_tabs(self):
        for provider,href in [('kalshi','#nfl-polymarket-market'),('polymarket','#nfl-kalshi-market')]:
            with self.assertRaises(PreventUpdate):self.cb[provider+'_game']({'sport':'NFL','games':[]},href,'NFL',{'id':'retained'},'Passing Props')
            with self.assertRaises(PreventUpdate):self.cb[provider+'_game']({'sport':'NFL','games':[]},'#nfl-'+provider+'-market','NFL',{'id':'retained'},'Passing Props')

    def test_exchange_list_entry_and_hidden_render_do_not_request_or_build_quotes(self):
        for provider,service,g in [('kalshi',self.exchange,dict(sport='NFL',id=fixtures.GAME)),
                                   ('polymarket',self.poly,dict(sport='NFL',id='123'))]:
            with self.assertRaises(PreventUpdate):
                self.cb[provider+'_quotes'](provider,'NFL',g,'Game Lines','live',0,0,5,'#nfl-'+provider+'-market')
            with self.assertRaises(PreventUpdate):
                self.cb[provider+'_table']({},g,'Game Lines',False,False,None,'historical','#historical-team')
            service.quotes.assert_not_called()
        g=dict(sport='NFL',id=fixtures.GAME)
        with self.assertRaises(PreventUpdate):
            self.cb['kalshi_models'](None,None,g,'PPP','WHP','live','kalshi',FILTER,None,'#nfl-kalshi-market')

    def test_local_visibility_assets_and_callback_are_served_without_heavy_inputs(self):
        meta=self.app.callback_map['app-shell.className']
        self.assertNotIn('callback',meta)
        self.assertNotIn('kalshi-quotes',{item['id'] for item in meta['inputs']})
        self.assertNotIn('kalshi-models',{item['id'] for item in meta['inputs']})
        with self.app.server.test_client() as client:
            for url in ['/assets/js/market_transition.js','/assets/css/market_transition.css','/_dash-dependencies']:
                with client.get(url) as response:self.assertEqual(response.status_code,200)

    def test_provider_headers_only_contain_brand_and_open_link(self):
        headers = [component for component in fixtures.components(self.app.layout)
                   if 'market-provider-heading' in (getattr(component, 'className', '') or '').split()]
        self.assertEqual(len(headers), 5)
        providers = set()
        with self.app.server.test_client() as client:
            for header in headers:
                brand, link = header.children
                *logos, title = brand.children
                self.assertIsInstance(title, html.H2)
                self.assertIsInstance(link, html.A)
                provider = title.children.removesuffix(' Market')
                self.assertEqual(title.children, provider + ' Market')
                self.assertEqual(link.children, f'Open {provider} ↗')
                self.assertTrue(link.href.startswith('https://'))
                self.assertEqual(len(logos), 0 if provider == 'BetMGM' else 1)
                for logo in logos:
                    self.assertIsInstance(logo, html.Img)
                    with client.get(logo.src) as response:
                        self.assertEqual(response.status_code, 200)
                providers.add(provider)
        self.assertEqual(providers, {'FanDuel', 'DraftKings', 'BetMGM', 'Kalshi', 'Polymarket'})

    def test_provider_header_precedes_market_loading_status(self):
        for page in fixtures.components(self.app.layout):
            if getattr(page, 'id', None) not in ('market-page', 'kalshi-page', 'polymarket-page'):
                continue
            children = [getattr(child, 'className', '') or '' for child in page.children]
            position = next(i for i, name in enumerate(children) if 'market-provider-heading' in name.split())
            self.assertEqual(children[position + 1], 'section-page-status')

    def test_late_quick_filter_cannot_replace_the_current_game_forecast_poll_state(self):
        metadata=next(m for m in self.app.callback_map.values() if m.get('callback')
                      and m['callback'].__wrapped__.__name__=='quick_filter_markets')
        outputs={output.component_id for output in metadata['output']}
        self.assertNotIn('market-forecast-history',outputs)
        self.assertIn('mispricing-forecast-history',outputs)
        active=dict(context=['#nfl-game-456','new.csv'],pending=True,view_key=['Game'])
        old=dict(context=['#nfl-game-123','old.csv'],game={'PPP':{'latest_date':'2026-10-10'}})
        game,_=self.cb['forecast_history'](active,'#nfl-game-456','new.csv','PPP','WHP',old)
        self.assertIn('Calculating',game)
        quick=dict(context=['#nfl-game-456','new.csv'],game={'EPA':{'latest_date':'2026-10-20'}})
        game,_=self.cb['forecast_history'](None,'#nfl-game-456','new.csv','EPA','WHP',quick)
        self.assertIn('10/20/2026',game)


if __name__=='__main__':main()

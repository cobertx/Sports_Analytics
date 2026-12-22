"""Exercise Kalshi game pulls, exact archive isolation, prop tabs and game information."""
import csv
from datetime import timedelta
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest import TestCase, main
from unittest.mock import Mock, patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import check_kalshi as fixture
from dash import no_update
from dash.exceptions import PreventUpdate
from app.sections.exchanges import kalshi_archive, kalshi_information, kalshi_slip, kalshi_view
from app.sections.exchanges.kalshi_analysis_callbacks import filter_snapshot
from sports_analytics.data import DataSourceError
from sports_analytics.kalshi import ALL_MARKETS, GAME_ARCHIVE, game_slice
from sports_analytics.kalshi_analysis import adapter, tradable, FILTER
from sports_analytics.schedule import ScheduleService


class KalshiGameArchive(TestCase):
    def setUp(self):
        self.f=fixture.KalshiChecks()
        self.f.setUp()
        self.addCleanup(self.f.doCleanups)
        self.service=self.f.service
        self.game=self.service.games('NFL')['games'][0]

    def test_pull_from_card_and_detail_view_share_one_offline_selection(self):
        app,callbacks=self.f.app()
        self.addCleanup(app._filter_jobs.tasks.queue.shutdown)
        game=self.game
        catalog=dict(sport='NFL',games=[game])
        with (patch.object(kalshi_archive,'ctx',SimpleNamespace(triggered_id=dict(game=game['id']))),
              patch.object(kalshi_archive,'set_props') as update):
            message=callbacks['kalshi_card_pull'](1,catalog,'kalshi','NFL',kalshi_view.href('NFL'))
            signal=update.call_args.args[1]['data']
        self.assertIn('3 fresh contracts',message)
        self.assertNotIn('rows',signal)
        token=signal['selection']
        self.assertTrue(token.startswith(GAME_ARCHIVE))
        self.assertEqual(len(self.service.history(game,ALL_MARKETS)),1)
        self.f.client.json.reset_mock()
        self.f.client.json.side_effect=AssertionError('Archive requested live prices')
        href=kalshi_view.href('NFL',game['id'])
        def quotes(trigger,category,selected,previous=None):
            with (patch('app.sections.exchanges.kalshi_callbacks.ctx',SimpleNamespace(triggered_id=trigger)),
                  patch('app.sections.exchanges.kalshi_callbacks.set_props')):
                return callbacks['kalshi_quotes']('kalshi','NFL',game,category,selected,0,0,30,href,
                    None,None,previous,None,None,signal)
        first,_,options,chosen=quotes('kalshi-context','Game Lines','live')
        self.assertEqual(chosen,token)
        self.assertEqual(quotes('nav-kalshi','Game Lines','live',first)[3],token)
        self.assertEqual(len(first['rows']),2)
        self.assertIn(token,[item['value'] for item in options])
        props,_,_,chosen=quotes('kalshi-category','Passing Props',token,first)
        self.assertIs(chosen,no_update)
        self.assertEqual([r['event_ticker'] for r in props['rows']],[fixture.PASS])
        for tab in (FILTER,'Additional Information'):
            self.assertIs(quotes('kalshi-category',tab,token,props)[3],no_update)
        board,message=filter_snapshot(self.service,game,token)
        self.assertIn('No live quotes',message)
        self.assertEqual(len(board['rows']),3)
        with self.assertRaises(PreventUpdate):
            quotes('kalshi-quote-timer','Game Lines',token,first)
        with self.assertRaises(PreventUpdate):
            callbacks['kalshi_table'](first,game,'Game Lines')
        self.f.client.json.assert_not_called()

    def test_one_missing_category_does_not_hide_healthy_groups(self):
        def partial(url,params):
            if params.get('tickers')==fixture.PASS:
                raise DataSourceError('Passing lines unavailable')
            return self.f.api(url,params)
        self.f.client.json.side_effect=partial
        signal=kalshi_archive.pull(self.service,self.game)
        self.assertIn('Passing Props',signal['message'])
        snapshot,_=filter_snapshot(self.service,self.game,signal['selection'])
        self.assertEqual(snapshot['missing'],['Passing Props'])
        self.assertEqual(len(snapshot['rows']),2)
        self.assertFalse(game_slice(snapshot,'Passing Props')['rows'])

    def test_stale_prices_stay_visible_but_cannot_rank_or_replace_a_good_archive(self):
        kalshi_archive.pull(self.service,self.game)
        names=self.service.history(self.game,ALL_MARKETS)
        self.f.clock+=timedelta(minutes=3)
        self.f.client.json.side_effect=DataSourceError('offline')
        snapshot=self.service.all_quotes(self.game,refresh=True)
        self.assertTrue(all(r['quote_stale'] and not tradable(r) for r in snapshot['rows']))
        with self.assertRaisesRegex(DataSourceError,'No fresh contracts'):
            self.service.save_game(snapshot)
        self.assertEqual(self.service.history(self.game,ALL_MARKETS),names)

    def test_archive_preserves_mixed_fee_fields_and_ignores_other_games(self):
        snapshot=self.service.all_quotes(self.game)
        snapshot['rows'][-1].update(fee_rate='0.06',quote_stale=True)
        path=Path(self.service.save_game(snapshot))
        with path.open(encoding='utf8',newline='') as source:
            rows=list(csv.DictReader(source))
        self.assertEqual(rows[-1]['fee_rate'],'0.06')
        self.assertEqual(rows[-1]['quote_stale'],'True')
        token=GAME_ARCHIVE+path.with_suffix('.json').name
        with self.assertRaises(ValueError):
            filter_snapshot(self.service,self.game,GAME_ARCHIVE+'../foo.json')
        with self.assertRaises((OSError,ValueError,DataSourceError)):
            filter_snapshot(self.service,dict(self.game,id='KXNFLGAME-OTHER'),token)

    def test_category_subsets_request_each_event_once(self):
        events=['KXNBA'+code+'-FIXTURE' for code in ('GAME','PTS','PRA','REB','BLK','STL','TOV')]
        game=dict(sport='NBA',id=events[0],events=events)
        self.assertEqual(kalshi_view.categories(game),['Game Lines','Player Props','Points','Rebounds',
                         'Combos','Defense','Turnovers',FILTER,'Additional Information'])
        self.f.client.json.reset_mock()
        board=self.service.all_quotes(game,refresh=True)
        sent=[t for call in self.f.client.json.call_args_list for t in call.kwargs['params']['tickers'].split(',')]
        self.assertCountEqual(sent,events)
        self.assertEqual(len(game_slice(board,'Player Props')['rows']),6)
        self.assertEqual(len(game_slice(board,'Defense')['rows']),2)
        self.assertEqual(self.service.quotes(game,'Points')['rows'][0]['event_ticker'],events[1])
        self.assertEqual(self.f.client.json.call_args.kwargs['params']['tickers'],events[1])

    def test_combined_contract_requires_one_player_and_the_exact_stats(self):
        row=dict(event_ticker='KXNBAPRA-FIXTURE',event_title='Philadelphia at Charlotte',
                 category='Player Props',market_type='binary',line=14.5,strike_type='greater',
                 title='Test Player: 15+ combined points, rebounds, and assists')
        target,_=adapter(row,'NBA',[])
        self.assertEqual((target['subject'],target['line'],target['market_key']),
                         ('Test Player',14.5,'player_points_rebounds_assists_alternate'))
        for change in [dict(title='Other Player and '+row['title']),dict(rules_primary='Protected prop'),
                       dict(event_title='First half'),dict(title=row['title'].replace('assists','steals')),
                       dict(event_ticker='KXNBAPRAPROT-FIXTURE'),dict(cap_strike=19)]:
            self.assertIsNone(adapter(dict(row,**change),'NBA',[]))
        self.assertIsNone(adapter(dict(row,event_ticker='KXNFLRRYDS-FIXTURE',title='Test Player: 50+ yards'),'NFL',[]))

    def test_information_requires_one_exact_scheduled_match(self):
        schedule=Mock()
        game=self.game
        candidate=dict(id='432',away=dict(name='Pittsburgh Steelers'),home=dict(name='New Orleans Saints'),
                       start=game['start'],venue='Fixture Stadium')
        reverse=dict(candidate,id='421',away=candidate['home'],home=candidate['away'])
        schedule.near_start.return_value=([candidate,reverse],False)
        resolved,pending=kalshi_information.resolve(game,schedule)
        self.assertEqual(resolved['id'],'432')
        self.assertFalse(pending)
        for candidates in ([reverse],[candidate,dict(candidate,id='434')],[dict(candidate,time_tbd=True)]):
            schedule.near_start.return_value=(candidates,True)
            resolved,pending=kalshi_information.resolve(game,schedule)
            self.assertTrue(pending)
            self.assertEqual(resolved['id'],game['id'])
            self.assertNotIn('venue',resolved)
        ambiguous=dict(game,matchup_title='Pittsburgh vs New Orleans')
        schedule.near_start.return_value=([],False)
        self.assertIsNone(kalshi_information.resolve(ambiguous,schedule)[0])

    def test_information_requests_only_the_relevant_scoreboard(self):
        schedule=ScheduleService(self.f.root/'schedule.db')
        with patch.object(schedule,'_day',return_value=([],None,False,True)) as day:
            self.assertEqual(schedule.near_start('NFL',fixture.NOW),([],True))
            day.assert_called_once()
            self.assertTrue(day.call_args.args[4])

    def test_packed_batches_and_protected_props_are_independent_of_stat_tabs(self):
        events=['KXNBAGAME-TEST','KXNBAPTS-TEST','KXNBAPTSPROT-TEST']
        events.extend(f'KXNBAOTHER{i}-TEST' for i in range(21))
        game=dict(sport='NBA',id=events[0],events=events)
        self.f.client.json.reset_mock()
        board=self.service.all_quotes(game)
        self.assertEqual(len(board['rows']),len(events))
        self.assertEqual(self.f.client.json.call_count,3)
        self.assertTrue(all(len(c.kwargs['params']['tickers'].split(','))<=20 for c in self.f.client.json.call_args_list))
        self.assertEqual(len(game_slice(board,'Points')['rows']),1)
        protected=game_slice(board,'Protected Props')['rows']
        self.assertEqual(len(protected),1)
        self.assertIsNone(adapter(protected[0],'NBA',[]))

    def test_selection_slip_uses_unique_contracts_and_rejects_missing_or_stale_quotes(self):
        board=self.service.quotes(self.game)
        row=board['rows'][0]
        self.assertTrue(kalshi_slip.available(board,row,.51))
        self.assertFalse(kalshi_slip.available(board,dict(row,quote_stale=True),.51))
        self.assertFalse(kalshi_slip.available(board,row,None))
        leg=dict(ticker=row['ticker'],side='yes',game=self.game['title'],ask=.51,payout=1,stamp=board['fetched_at'],
                 label='Fixture',method='PPP',model=.60)
        hidden,heading,lines=kalshi_slip.render([leg,dict(leg,side='no',ask=.42),dict(leg,ask=-1)])
        self.assertFalse(hidden)
        self.assertIn('$0.4200',str(heading))
        self.assertEqual(len(lines),1)
        self.assertIn('No · Fixture',str(lines))
        self.assertIn('+18.00 pp',str(lines))
        self.assertTrue(kalshi_slip.render([dict(leg,model=2)])[0])

    def test_passing_touchdown_code_and_combined_yards_are_distinct(self):
        row=dict(event_ticker='KXNFLPASSTDS-GAME',event_title='Houston at Philadelphia',
                 category='Passing Props',market_type='binary',line=.5,strike_type='greater',
                 title='Test Player: 1+ passing touchdowns')
        self.assertEqual(adapter(row,'NFL',[])[0]['market_key'],'player_pass_tds_alternate')
        self.assertIsNone(adapter(dict(row,event_ticker='KXNFLPASSTDSPROT-GAME'),'NFL',[]))

    def test_failed_detail_pull_keeps_the_previous_view(self):
        app,callbacks=self.f.app()
        self.addCleanup(app._filter_jobs.tasks.queue.shutdown)
        href=kalshi_view.href('NFL',self.game['id'])
        with patch.object(self.service,'all_quotes',side_effect=DataSourceError('offline')):
            event=callbacks['kalshi_game_pull'](1,self.game,'kalshi','NFL',href)
        self.assertNotIn('selection',event)
        with (patch('app.sections.exchanges.kalshi_callbacks.ctx',SimpleNamespace(triggered_id='kalshi-game-archive')),
              self.assertRaises(PreventUpdate)):
            callbacks['kalshi_quotes']('kalshi','NFL',self.game,'Game Lines','live',0,0,30,href,
                                       None,None,None,None,None,event)


if __name__=='__main__':
    main()

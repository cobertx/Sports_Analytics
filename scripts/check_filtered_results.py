"""Saved qualifying selections, concurrent runs, upcoming scopes and Dash wiring."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import datetime,timedelta,timezone
from pathlib import Path
import sys
import tempfile
from unittest import TestCase,main
from unittest.mock import Mock,patch
import pandas as pd

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
sys.path.insert(0,str(Path(__file__).resolve().parent))
from dash.exceptions import PreventUpdate
from scripts.callback_fixtures import callback_functions,wire_value
from app.dashboard import create_app
from sports_analytics.filtered_results import FilteredResults,route
from app.sections.markets.filtered_results_view import rows
from app.sections.markets.mispricing import nba_context
from sports_analytics.data import Query
from sports_analytics.service import DataService
from check_mispricing import FILTER_CATEGORY,components
import check_mispricing as mispricing_checks
import check_kalshi_analysis as kalshi_checks

NOW=datetime(2026,10,21,12,tzinfo=timezone.utc)


def source(sport='NBA',game_id='123',hours=24):
    return dict(sport=sport,game_id=game_id,away_team='Indiana Pacers',home_team='Brooklyn Nets',
        commence_time=(NOW+timedelta(hours=hours)).isoformat(),pulled_at=NOW.isoformat())


def ranking(probabilities=(.90,.91,.90),edges=(.4,.05,.3)):
    return dict(matches=[dict(row=dict(market_key='player_points_alternate',market='Alt Points',group='Points',
        subject=f'Player {i}',selection='Over',line=20.5,odds=-110),method='WHP, UO',probability=p,implied=p-e,edge=e,
        estimates=[dict(method='WHP',probability=p+.01,edge=e+.01),dict(method='UO',probability=p,edge=e)])
        for i,(p,e) in enumerate(zip(probabilities,edges))])


CRITERIA=dict(probability=.75,edge=.01)


class SavedFilteringChecks(TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.store=FilteredResults(Path(self.temp.name)/'filtered.sqlite3',now=lambda:NOW)
        self.network=patch('requests.sessions.Session.request',side_effect=AssertionError('No HTTP'))
        self.network.start();self.addCleanup(self.network.stop)

    def test_calibration_rechecks_edges_preserves_archive_and_never_double_adjusts(self):
        import json
        from app.sections.markets.mispricing import filter_probability, ranking_sections
        from sports_analytics.nba_quick_probability import CALIBRATED
        ranked = ranking((.90, .91, .76), (.4, .05, .3))
        original = deepcopy(ranked)
        fit = dict(slope=.75, games=40, checked=20)
        history = [dict(group='Player props', methods='UO, WHP', bands={}, calibration=fit)]
        with patch.object(self.store, 'nba_history', return_value=history):
            for _ in range(2):
                self.store.attach_history(source(), ranked, CRITERIA, 'FanDuel')
        self.assertEqual(len(ranked['matches']), 1)
        item, = ranked['matches']
        self.assertAlmostEqual(item['probability'], 1/(1+(1/9)**.75))
        self.assertAlmostEqual(item['edge'], item['probability']-.5)
        self.assertEqual(item['estimates'], original['matches'][0]['estimates'])
        self.assertEqual(item['probability_policy'], CALIBRATED)
        self.assertIn('Calibrated on 40 games', str(filter_probability(item)))
        self.assertEqual(ranked['calibration_counts']['FanDuel'], dict(checked=3, excluded=2))
        self.assertIn('2 fell below', str(next(ranking_sections(ranked, None))))
        self.store.save(source(), ranked, CRITERIA)
        visible = self.store.upcoming('NBA')
        self.assertEqual(len(visible), 1)
        self.assertEqual(visible[0]['raw_probability'], .9)
        rendered, tips = rows(visible)
        self.assertIn('Calibrated', rendered[0]['method'])
        self.assertNotIn('Midpoint', str(tips))
        with self.store.connect() as db:
            saved = json.loads(db.execute('SELECT payload FROM quick_runs').fetchone()[0])
        self.assertEqual([m['raw_probability'] for m in saved['calibration_excluded']], [.91, .76])

    def test_calibration_keeps_custom_filters_and_other_sources_isolated(self):
        from sports_analytics.nba_quick_probability import apply_calibration
        history = [dict(group='Player props', methods='UO, WHP', calibration=dict(slope=.75, games=40))]
        ranked = ranking()
        expected = deepcopy(ranked)
        apply_calibration(ranked, ranked['matches'], history, 'FanDuel', dict(CRITERIA, edge=0))
        self.assertEqual(ranked, expected)
        ranked['custom_criteria'] = True
        apply_calibration(ranked, ranked['matches'], history, 'FanDuel', CRITERIA)
        del ranked['custom_criteria']
        self.assertEqual(ranked, expected)
        ranked['probability_first'] = True
        first = ranked['matches'][0]
        apply_calibration(ranked, [first], history, 'FanDuel', CRITERIA)
        self.assertEqual(ranked['matches'][0], expected['matches'][1])
        self.assertEqual(ranked['matches'][1], expected['matches'][2])
        self.assertIs(ranked['matches'][-1], first)

    def test_reopen_persists_all_qualifying_markets_and_orders_probability_before_edge(self):
        self.store.save(source(),ranking(),CRITERIA)
        restored=FilteredResults(self.store.path,now=lambda:NOW)
        data=restored.upcoming('NBA')
        self.assertEqual(len(data),3)
        self.assertEqual([(r['probability'],r['edge']) for r in data],[(.91,.05),(.9,.4),(.9,.3)])
        self.assertEqual(data[0]['method'],'WHP, UO')
        self.assertEqual(data[0]['criteria'],CRITERIA)
        rendered,tooltips=rows(data)
        self.assertEqual(rendered[0]['probability'],.91)
        self.assertEqual(rendered[0]['edge'],5)
        self.assertIn('UO: 91.00%',tooltips[0]['method']['value'])
        self.assertIn('#nba-game-123',rendered[0]['open'])

    def test_latest_empty_run_replaces_stale_matches_while_all_runs_stay_saved(self):
        first=self.store.save(source(),ranking(),CRITERIA,request={'sequence':1})
        self.assertEqual(first,self.store.save(source(),ranking(),CRITERIA,request={'sequence':1}))
        self.assertEqual(len(self.store.upcoming('NBA','all')),3)
        self.store.save(source(),dict(matches=[]),CRITERIA,request={'sequence':2})
        self.assertFalse(self.store.upcoming('NBA'))
        self.assertEqual(len(self.store.upcoming('NBA','all')),3)
        self.store.save(source(),ranking((.8,),(.1,)),CRITERIA,request={'sequence':3})
        self.assertEqual(len(self.store.upcoming('NBA')),1)
        self.assertEqual(len(self.store.upcoming('NBA','all')),4)

    def test_upcoming_cutoff_sport_and_source_are_independent(self):
        for sport in ('NBA','NFL','NCAAF'):
            self.store.save(source(sport),ranking(),CRITERIA)
        self.store.save(source(hours=0,game_id='started'),ranking(),CRITERIA)
        self.store.save(source(hours=-1,game_id='past'),ranking(),CRITERIA)
        exchange=dict(sport='NBA',id='KXNBAGAME-TEST',title='Indiana Pacers at Brooklyn Nets',start=source()['commence_time'])
        snapshot=dict(sport='NBA',game_id=exchange['id'],fetched_at=NOW.isoformat())
        match=dict(row=dict(ticker='KXNBATOTAL-TEST',title='Over 220.5',category='Game Lines',yes_label='Over',no_label='Under'),
                   side='no',probability=.82,implied=.5,edge=.32,method='PPP')
        self.store.save(snapshot,dict(matches=[match]),CRITERIA,provider='Kalshi',game=exchange)
        self.assertEqual(len(self.store.upcoming('NBA')),4)
        self.assertEqual(len(self.store.upcoming('NFL')),3)
        self.assertEqual(len(self.store.upcoming('NCAAF')),3)
        self.assertEqual({row['provider'] for row in self.store.upcoming('NBA')},{'FanDuel','Kalshi'})
        self.store.now=lambda:NOW+timedelta(hours=24)
        self.assertFalse(self.store.upcoming('NBA','all'))

    def test_betmgm_summary_and_standalone_results_do_not_replace_one_another(self):
        snapshot={**source(),'bookmaker':'betmgm','rows':[ranking()['matches'][0]['row']]}
        bundle=dict(game=dict(id='123',start=snapshot['commence_time'],home={'name':snapshot['home_team']},
                              away={'name':snapshot['away_team']}),sport='NBA',providers={'BetMGM':dict(snapshot=snapshot)})
        item=dict(ranking()['matches'][0],provider='BetMGM',index=0,side=None,target=snapshot['rows'][0])
        ranked=dict(matches=[item])
        self.store.save_summary(dict(bundle,mode='betmgm'),ranked,CRITERIA)
        self.store.save_summary(bundle,ranked,CRITERIA)
        saved=self.store.upcoming('NBA')
        self.assertEqual({r['href'] for r in saved},{'#nba-market-summary?game=123','#nba-betmgm-market?game=123'})
        self.assertEqual({r['provider'] for r in saved},{'BetMGM'})
        self.assertTrue(all(r['quote_time']==snapshot['pulled_at'] for r in saved))
        self.assertTrue(all(r['target']['subject']=='Player 0' for r in saved))
        self.assertEqual(sum('Summary' in r['provider'] for r in rows(saved)[0]),1)
        self.store.save_summary(bundle,dict(matches=[]),CRITERIA)
        self.assertEqual([r['href'] for r in self.store.upcoming('NBA')],['#nba-betmgm-market?game=123'])

    def test_exchange_sides_remain_distinct_when_the_labels_match(self):
        game=dict(sport='NBA',id='KXNBAGAME-TEST',title='Indiana Pacers at Brooklyn Nets',start=source()['commence_time'])
        snapshot=dict(sport='NBA',game_id=game['id'],fetched_at=NOW.isoformat())
        prompt=dict(ticker='KXNBAPTS-TEST',title='Stephon Castle: 25+ points',category='Player Props',
                    yes_label='Stephon Castle: 25+',no_label='Stephon Castle: 25+')
        matches=[dict(row=prompt,side=side,probability=probability,implied=.4,edge=probability-.4,method='WHP')
                 for side,probability in [('yes',.6),('no',.8)]]
        self.store.save(snapshot,dict(matches=matches),CRITERIA,provider='Kalshi',game=game)
        records=self.store.upcoming('NBA')
        self.assertEqual([r['direction'] for r in records],['No','Yes'])
        self.assertEqual([r['selection'] for r in rows(records)[0]],
                         ['No · Stephon Castle: 25+ points','Yes · Stephon Castle: 25+ points'])

        ambiguous=dict(records[0],direction=None,selection='Stephon Castle: 25+ points — Stephon Castle: 25+')
        explicit=dict(ambiguous,selection='Stephon Castle: 25+ points — No')
        self.assertEqual([r['selection'] for r in rows([ambiguous,explicit])[0]],
                         ['Side unavailable · Stephon Castle: 25+ points — Stephon Castle: 25+',
                          'No · Stephon Castle: 25+ points'])

    def test_summary_screens_its_own_provider_and_restores_raw_no(self):
        from sports_analytics.nba_quick_audit import load, replay_forecasts
        base = ranking((.85,), (.04,))['matches'][0]
        target = base['row']
        book = dict(source(), rows=[target])
        exchange = dict(sport='NBA', fetched_at=NOW.isoformat(), rows=[dict(
            ticker='KXNBAPTS-TEST', title='Player 0: 21+ points', category='Player Props')])
        bundle = dict(sport='NBA', game=dict(id='123', start=book['commence_time'],
                      home=dict(name=book['home_team']), away=dict(name=book['away_team'])),
                      providers={'Kalshi': dict(snapshot=exchange), 'FanDuel': dict(snapshot=book)})
        ranked = dict(matches=[dict(base, index=0, target=target, provider=name, side=side)
                               for name, side in [('Kalshi', 'no'), ('FanDuel', None)]])
        def history(*args, provider):
            return [dict(group='Player props', methods='UO, WHP', bands={},
                         calibration=dict(slope=.7, games=40, checked=20))] if provider=='Kalshi' else []
        with patch.object(self.store, 'nba_history', side_effect=history):
            self.store.save_summary(bundle, ranked, CRITERIA)
        saved, = self.store.upcoming('NBA')
        self.assertEqual(saved['provider'], 'FanDuel')
        self.assertEqual(saved['probability'], .85)
        tip = pd.Timestamp(book['commence_time'])
        common = dict(event_date=tip, available_at=tip+pd.Timedelta(hours=4))
        teams = pd.DataFrame([dict(common, entity_name=name, pts=n) for name, n in
                              [(book['home_team'], 100), (book['away_team'], 110)]])
        players = pd.DataFrame([dict(common, entity_name='Player 0', pts=20, min=25)])
        self.store.history_path.touch()
        with patch('sports_analytics.nba_quick_audit.boxes',
                   side_effect=lambda db, year, kind: {'123': teams if kind=='team' else players}):
            def audit(include):
                return load(self.store.path, self.store.history_path, 2026, provider='Kalshi',
                            include_screened=include)[0]
            self.assertTrue(audit(False).empty)
            graded = audit(True)
        self.assertEqual(graded.won.tolist(), [1])
        self.assertLess(graded.probability.iloc[0], .81)
        original = replay_forecasts(graded)
        self.assertAlmostEqual(original.probability.iloc[0], .85)
        self.assertAlmostEqual(original.edge.iloc[0], .04)

    def test_concurrent_saves_are_atomic_and_duplicate_quotes_do_not_repeat(self):
        ranked=ranking();ranked['matches'].append(deepcopy(ranked['matches'][0]))
        with ThreadPoolExecutor(max_workers=4) as pool:
            futures=[pool.submit(self.store.save,source(game_id=str(i)),ranked,CRITERIA) for i in range(12)]
            for future in futures:future.result()
        self.assertEqual(len(self.store.upcoming('NBA')),36)
        self.assertFalse(self.store.upcoming('NFL'))

    def test_nba_review_uses_prior_finals_and_preserves_quote_ranking(self):
        ranked = ranking((.90, .85), (.05, .04))
        for index, item in enumerate(ranked['matches']):
            item['row'].update(subject='Player 0', line=19.5+index)
        self.store.save(source(), ranked, CRITERIA)
        self.store.save(source(), ranked, CRITERIA, request={'sequence':2})
        saved = deepcopy(ranked)
        history = DataService(self.store.history_path)
        tip = pd.Timestamp(NOW) + pd.Timedelta(days=1)
        common = dict(game_id='espn:123', event_date=tip, available_at=tip+pd.Timedelta(hours=6))
        teams = pd.DataFrame([dict(common, entity_name=name, pts=score)
                              for name,score in [('Indiana Pacers',100), ('Brooklyn Nets',110)]])
        players = pd.DataFrame([dict(common, entity_name='Player 0', min=34, pts=20)])
        import zlib
        with history.connect() as db:
            for kind, frame in [('player',players), ('team',teams)]:
                encoded = zlib.compress(frame.to_json(orient='table').encode())
                db.execute('INSERT INTO datasets VALUES (?,?,?,?,?)',
                           (history.key(Query('NBA',2026,kind,'regular')), '{}', 'fixture', NOW.isoformat(), encoded))
        self.assertEqual(self.store.nba_history(source(), ranked, CRITERIA), [])
        later = dict(source(game_id='124',hours=72), pulled_at=(NOW+timedelta(hours=48)).isoformat())
        archived = deepcopy(ranked)
        self.store.attach_history(later, archived, CRITERIA, 'FanDuel', quote_time=NOW.isoformat())
        self.assertEqual(archived['prior_results'], [])
        result = self.store.nba_history(later, ranked, CRITERIA)
        self.assertEqual([(r['hits'], r['lines'], r['games']) for r in result], [(1,2,1)])
        from sports_analytics.nba_quick_audit import comparable_band
        from sports_analytics.nba_quick_probability import POLICY
        self.assertEqual(comparable_band(ranked['matches'][0],result)['per_game'],1)
        self.assertEqual(comparable_band(ranked['matches'][1],result)['per_game'],0)
        self.assertIsNone(comparable_band(dict(ranked['matches'][0],estimates=[dict(method='PPP')]),result))
        adjusted = self.store.nba_history(later,dict(ranked,probability_policy=POLICY),CRITERIA)
        self.assertAlmostEqual(adjusted[0]['estimate'],.8525)
        self.assertEqual(self.store.nba_history(later, ranked, CRITERIA), result)
        self.assertEqual(ranked, saved)
        view = str(nba_context(dict(ranked,prior_results=result)))
        self.assertIn('2 props depend on Player 0', view)
        self.assertIn('1/2 hit (50.0%)', view)
        self.assertIn('87.5% average estimate', view)
        self.assertIn('Compare forecast accuracy', view)
        self.assertIn('Brier', view)
        self.assertIn('Quote', view)
        self.assertEqual(self.store.nba_history(later, dict(ranked,custom_criteria=True), CRITERIA), [])
        self.assertEqual(self.store.nba_history(later, ranked, dict(probability=.90,edge=.01)), [])
        for provider in ('DraftKings','BetMGM','Polymarket','Kalshi'):
            with self.subTest(provider=provider):
                self.assertEqual(self.store.nba_history(later,ranked,CRITERIA,provider=provider),[])
                first=deepcopy(ranked['matches'][0])
                if provider in ('DraftKings','BetMGM'):
                    self.store.save(source(),dict(matches=[first]),CRITERIA,provider=provider)
                else:
                    first.update(target=first['row'],side='no',invert=False,row=dict(ticker='O19',
                        title='Player 0 20+ points',category='Player Props',yes_label='Over',no_label='Under'))
                    game=dict(sport='NBA',id='555',title='Indiana Pacers at Brooklyn Nets',start=tip.isoformat())
                    self.store.save(dict(sport='NBA',game_id='555',fetched_at=NOW.isoformat()),dict(matches=[first]),
                                    CRITERIA,provider=provider,game=game)
                scan=deepcopy(ranked)
                self.store.attach_history(later,scan,CRITERIA,provider)
                summary,=scan['prior_results']
                self.assertEqual(summary['lines'],1)
                self.assertEqual(summary['provider'],provider)
                self.assertEqual(summary['hits'],int(provider in ('DraftKings','BetMGM')))
                self.assertEqual(scan['matches'][0]['prior_band']['per_game'],summary['hits'])
        self.assertEqual(self.store.nba_history(later, ranked, CRITERIA),result)

    def test_updated_start_time_cannot_resurrect_an_older_upcoming_report(self):
        self.store.save(source(),ranking(),CRITERIA)
        self.store.save(source(hours=-1),ranking(),CRITERIA)
        self.assertFalse(self.store.upcoming('NBA'))
        self.assertFalse(self.store.upcoming('NBA','all'))

    def test_injury_filter_uses_scan_time_evidence_before_one_per_game(self):
        ranked=ranking((.96,.91,.8),(.03,.05,.04))
        ranked['matches'][1]['injury_impact']=dict(label='Projected points',
            changes=[dict(method='WHP',delta=1.25,before=14.,after=15.25,absences=['Absent Player'])])
        ranked['matches'][2]['injury_impact']=dict(team='IND',status='Questionable',share='15.0% of IND points')
        self.store.save(source(),ranked,CRITERIA)
        cb=callback_functions(create_app(filtered_results_service=self.store))['show_filtered_results']
        args=('filtered-results','NBA','latest',0,0)
        data,tips,status=cb(*args,['injuries','one'])
        self.assertEqual([row['probability'] for row in data],[.91])
        self.assertIn('2 of 3',status)
        self.assertIn('+1.25',data[0]['impact'])
        self.assertIn('Absent Player',tips[0]['impact']['value'])
        self.assertIn('15.25',tips[0]['impact']['value'])
        self.assertIn('Questionable',cb(*args,['injuries'])[0][1]['impact'])
        self.assertEqual(len(cb(*args,['injuries','strict'])[0]),1)
        self.assertEqual(len(cb(*args)[0]),3)

    def test_strict_view_rechecks_each_line_across_mixed_saved_defaults(self):
        self.store.save(source(),ranking((.7914,.81),(.13,.02)),CRITERIA)
        self.store.save(source(game_id='124'),ranking((.7117,.8,.85),(.019,.07,.01000000000000001)),
                        dict(probability=.7,edge=.01))
        cb = callback_functions(create_app(filtered_results_service=self.store))['show_filtered_results']
        args = ('filtered-results','NBA','latest',0,0)
        self.assertIn('70%, 75%', cb(*args)[2])
        data, tips, status = cb(*args, ['strict'])
        self.assertEqual([row['probability'] for row in data], [.81])
        self.assertEqual(len(tips), 1)
        self.assertIn('1 of 5', status)
        self.assertEqual(len(self.store.upcoming('NBA')), 5)

    def test_one_per_game_applies_after_thresholds_and_displays_saved_observations(self):
        from sports_analytics.nba_quick_probability import POLICY
        ranked=ranking((.95,.85,.89),(.005,.05,.03))
        ranked['matches'][2].update(prior_band=dict(lower=85,per_game=.75,lines=8,games=4),
                                    raw_probability=.92,probability_policy=POLICY)
        self.store.save(source(),ranked,CRITERIA)
        self.store.save(source(game_id='124'),ranking((.86,),(.04,)),CRITERIA)
        cb=callback_functions(create_app(filtered_results_service=self.store))['show_filtered_results']
        data, tips, status=cb('filtered-results','NBA','latest',0,0,['one','strict'])
        self.assertEqual([row['probability'] for row in data],[.89,.86])
        self.assertIn('75.0%', data[0]['history'])
        self.assertIn('4 games',tips[0]['history']['value'])
        self.assertIn('92.00%',tips[0]['method']['value'])
        self.assertIn('2 of 3',status)
        self.assertEqual(len(self.store.upcoming('NBA')),4)

    def test_midpoint_appears_beside_lowest_method_without_changing_filter_edge(self):
        from sports_analytics.nba_quick_probability import adjust
        from app.sections.markets.mispricing import filter_probability
        ranked=ranking((.92,.86),(.06,.03))
        item=ranked['matches'][0]
        adjust(item,item['row'])
        self.store.save(source(),ranked,CRITERIA)
        data,tips=rows(self.store.upcoming('NBA'))
        self.assertAlmostEqual(data[0]['minimum'],.92)
        self.assertAlmostEqual(data[0]['probability'],.89)
        self.assertAlmostEqual(data[0]['edge'],3)
        self.assertIn('86.00%',tips[0]['probability']['value'])
        self.assertIn('UO: 92.00%',tips[0]['minimum']['value'])
        self.assertIn('lowest forecast 92.00%',str(filter_probability(item)))
        self.assertEqual(data[1]['minimum'],data[1]['probability'])
        self.assertEqual(filter_probability(ranked['matches'][1]),'86.00%')

    def test_page_routes_table_order_empty_state_and_off_page_guard(self):
        self.store.save(source(),ranking(),CRITERIA)
        app=create_app(filtered_results_service=self.store)
        callbacks=callback_functions(app)
        table=next(c for c in components(app.layout) if getattr(c,'id',None)=='filtered-results-table')
        self.assertEqual(table.sort_by,[dict(column_id='probability',direction='desc'),dict(column_id='edge',direction='desc')])
        for sport in ('NBA','NFL','NCAAF'):
            href=f'#{sport.lower()}-filtered-results'
            self.assertEqual(route(href),sport)
            self.assertEqual(callbacks['restore_game_route'](href,None,None),(sport,'filtered-results'))
            self.assertEqual(callbacks['filtered_visibility']('filtered-results',sport),
                ({'display':'grid'},href,'sport-page-link active',False))
            self.assertEqual(callbacks['navigate']('filtered-results',sport)[0],{'display':'none'})
        values=callbacks['show_filtered_results']('filtered-results','NBA','latest',0,0)
        self.assertEqual(len(values[0]),3)
        self.assertIn('No saved qualifying selections',callbacks['show_filtered_results']('filtered-results','NFL','latest',0,0)[2])
        self.assertTrue(callbacks['filtered_visibility']('market','NBA')[3])
        with self.assertRaises(PreventUpdate):callbacks['show_filtered_results']('market','NBA','latest',0,0)
        self.assertIsNone(route('#nba-filtered-results-extra'))

    def test_fanduel_callback_saves_top_three_and_remaining_without_additional_forecasts(self):
        fixture=mispricing_checks.MispricingChecks();fixture.setUp();self.addCleanup(fixture.doCleanups)
        cb=fixture.cb;selection=fixture.saved['pulled_at'];location='#nfl-game-123'
        request,_=cb['request_quick_filter'](1,75,5,['PPP'],['WHP'],location,selection)
        cb['quick_filter_markets'](request,FILTER_CATEGORY,location,selection,['PPP'],['WHP'],75,5,None)
        saved=FilteredResults(fixture.source.path.with_name('filtered_results.sqlite3'),now=lambda:NOW)
        self.assertEqual(len(saved.upcoming('NFL')),5)
        fixture.game_services['PPP'].forecast.assert_called_once()
        fixture.player_services['WHP'].forecast.assert_called_once()
        with patch.object(FilteredResults,'save',side_effect=OSError('Disk is read-only')):
            rendered,_=cb['quick_filter_markets'](request,FILTER_CATEGORY,location,selection,['PPP'],['WHP'],75,5,None)
            self.assertIn('5 qualifying selections',str(rendered))
            self.assertIn('report was not saved',str(rendered))

    def test_saved_page_http_callback_serializes_numeric_sort_values_and_game_links(self):
        self.store.save(source(),ranking(),CRITERIA)
        app=create_app(filtered_results_service=self.store)
        key,meta=next((key,meta) for key,meta in app.callback_map.items() if meta.get('callback')
                      and meta['callback'].__wrapped__.__name__=='show_filtered_results')
        values={'workspace-page':'filtered-results','sport':'NBA','filtered-results-scope':'latest',
                'filtered-results-refresh':0,'filtered-results-clock':0}
        response=app.server.test_client().post('/_dash-update-component',json=dict(output=key,
            outputs=[dict(id=out.component_id,property=out.component_property) for out in meta['output']],
            inputs=[dict(item,value=wire_value(item,values)) for item in meta['inputs']],
            state=[dict(item,value=wire_value(item,values)) for item in meta['state']],
            changedPropIds=['workspace-page.value']))
        self.assertEqual(response.status_code,200,response.get_data(as_text=True))
        data=response.get_json()['response']['filtered-results-table']['data']
        self.assertEqual([row['probability'] for row in data],[.91,.9,.9])
        self.assertEqual([row['edge'] for row in data],[5,40,30])
        self.assertIn('#nba-game-123',data[0]['open'])

    def test_kalshi_callback_saves_both_outcomes_and_original_snapshot(self):
        fixture=kalshi_checks.KalshiFilterCallbacks();fixture.setUp();self.addCleanup(fixture.doCleanups)
        scan,_=fixture.quick(methods=['PPP'],players=['WHP'])
        saved=FilteredResults(fixture.source.path.with_name('filtered_results.sqlite3'),now=lambda:NOW)
        records=saved.upcoming('NFL')
        self.assertEqual(len(records),len(scan['ranked']['matches']))
        self.assertTrue(records)
        self.assertTrue(all(row['provider']=='Kalshi' for row in records))
        self.assertTrue(all(row['quote_time']==fixture.snapshot['fetched_at'] for row in records))
        self.assertTrue(all('-kalshi-game-' in row['href'] for row in records))


if __name__=='__main__':main()

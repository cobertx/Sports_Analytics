"""Quick Filtering lifecycle and independently checked binary consensus math."""
from itertools import count
from datetime import datetime, timezone
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import pandas as pd
from threading import Event
from types import SimpleNamespace
from unittest import TestCase,main
from unittest.mock import Mock,patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from models.Game_Outcome.PPP.PPP import MarketProbability
from sports_analytics import kalshi_analysis
from sports_analytics.availability import AvailabilityStore, SCHEMA_VERSION
from sports_analytics.kalshi_roles import screen
from sports_analytics.data import DataSourceError
from sports_analytics.kalshi_analysis import FILTER,quick_calculate
import check_kalshi_analysis as fixtures
from check_dashboard_efficiency import post
from check_navigation_pipeline import node


class QuickLifecycleChecks(TestCase):
    def setUp(self):
        self.f=fixtures.KalshiFilterCallbacks();self.f.setUp();self.addCleanup(self.f.doCleanups)
        self.revision=[1]
        revision=patch('sports_analytics.kalshi_analysis.availability_revision',side_effect=lambda sport:list(self.revision))
        revision.start();self.addCleanup(revision.stop)

    def submit(self,click=1,**changes):
        values=dict(probability=0,edge=-100,methods=['PPP'],players=['WHP'],selected='live')
        values.update(changes)
        scan,_=self.f.cb['kalshi_quick_scan'](fixtures.quick_request(click,values['selected']),
            values['probability'],values['edge'],values['methods'],values['players'],self.f.game)
        return json.loads(json.dumps(scan))

    def ready(self):self.f.app._filter_jobs.tasks.queue.tasks.join()

    def display(self,scan,trigger='kalshi-quick-poll.n_intervals',**changes):
        values={'kalshi-quick-scan':scan,'kalshi-context':self.f.game,'kalshi-quick-game-methods':['PPP'],
            'kalshi-quick-player-methods':['WHP'],'kalshi-quick-probability':0,'kalshi-quick-edge':-100,
            'kalshi-snapshot':'live','kalshi-category':FILTER,'workspace-page':'kalshi',
            'market-url':fixtures.view.href('NFL',self.f.game['id'])}
        values.update(changes)
        return post(self.f.app,'kalshi_quick_results',values,trigger)

    def assert_terminal(self,response,status):
        updates=response['sideUpdate']
        self.assertEqual(updates['kalshi-quick-state']['data']['status'],status)
        self.assertNotIn('calculating in the background',str(updates['kalshi-quick-status']['children']))

    def test_click_queues_the_visible_game_when_context_is_stale_and_acknowledges_progress(self):
        entered,release=Event(),Event();self.addCleanup(release.set)
        def quotes(game,**kwargs):
            self.assertEqual(game,self.f.game)
            entered.set()
            if not release.wait(5):raise AssertionError('Quote fixture was not released')
            return self.f.snapshot
        self.f.exchange.all_quotes.side_effect=quotes
        stale=dict(self.f.game,id='KXNFLGAME-PREVIOUS')
        values={'kalshi-quick-request':fixtures.quick_request(),'kalshi-quick-probability':0,'kalshi-quick-edge':-100,
                'kalshi-quick-game-methods':['PPP'],'kalshi-quick-player-methods':['WHP'],'kalshi-context':stale,
                'kalshi-games':dict(sport='NFL',games=[self.f.game])}
        client=self.f.app.server.test_client()
        output=post(self.f.app,'kalshi_quick_scan',values,'kalshi-quick-request.data',client=client)['response']
        self.assertTrue(entered.wait(1))
        self.assertIn('kalshi-submitted-quick-progress',str(output['kalshi-quick-status']))
        self.assertEqual(output['kalshi-quick-status']['children']['props']['data-quick-sequence'],'1')
        sidebar=post(self.f.app,'poll_quick_monitor',{'quick-monitor-timer':1},
                     'quick-monitor-timer.n_intervals',client=client)['response']
        tracked,=sidebar['quick-monitor-state']['data']['jobs']
        self.assertEqual((tracked['provider'],tracked['percent']),('Kalshi',5))
        scan=output['kalshi-quick-scan']['data']
        self.assertEqual(scan['scope'][:3],['NFL',self.f.game['id'],'live'])
        for _ in range(2):
            pending=self.display(scan,**{'kalshi-context':stale,'kalshi-snapshot':None,
                                        'kalshi-quick-request':fixtures.quick_request()})
            self.assertIn('Loading market quotes',str(pending['response']))
            self.assertEqual(pending['sideUpdate']['kalshi-quick-state']['data']['status'],'pending')
            meter=pending['response']['kalshi-quick-results']['children']['props']
            self.assertEqual(meter['data-quick-job'],f"{tracked['id']}:{tracked['run']}")
        release.set();self.ready()
        completion=post(self.f.app,'poll_quick_monitor',{'quick-monitor-timer':2},'quick-monitor-timer.n_intervals',
                        client=client)['response']['quick-monitor-completions']['data']
        finished=self.display(scan,'quick-monitor-completions.data',**{'kalshi-context':stale,
                              'quick-monitor-completions':completion,
                              'kalshi-quick-state':pending['sideUpdate']['kalshi-quick-state']['data']})
        self.assert_terminal(finished,'complete')
        self.f.exchange.all_quotes.assert_called_once()

    def test_missing_game_returns_a_scoped_error_instead_of_dropping_the_click(self):
        values={'kalshi-quick-request':fixtures.quick_request(),'kalshi-quick-probability':0,'kalshi-quick-edge':-100,
                'kalshi-quick-game-methods':['PPP'],'kalshi-quick-player-methods':['WHP']}
        output=post(self.f.app,'kalshi_quick_scan',values,'kalshi-quick-request.data')['response']
        self.assertIn('still loading',output['kalshi-quick-scan']['data']['error'])
        self.assertIn('still loading',str(output['kalshi-quick-status']))
        self.assertEqual(output['kalshi-quick-status']['children']['props']['data-quick-sequence'],'1')
        self.f.exchange.all_quotes.assert_not_called()

    def test_pending_job_survives_availability_revision_and_discovery_metadata_updates(self):
        entered,release=Event(),Event();self.addCleanup(release.set)
        def blocked(*args,**kwargs):
            entered.set()
            if not release.wait(10):raise AssertionError('Quote fixture was not released')
            return self.f.snapshot
        self.f.exchange.all_quotes.side_effect=blocked
        scan=self.submit();self.assertTrue(entered.wait(2))
        response=self.display(scan)
        self.assertEqual(response['sideUpdate']['kalshi-quick-state']['data']['status'],'pending')
        progress=response['response']['kalshi-quick-results']['children']
        self.assertEqual(progress['props']['children'][1]['props']['value'],5)
        self.assertIn('Loading market quotes',str(progress))
        self.assertEqual(response['sideUpdate']['kalshi-quick-status']['children'],'')
        self.revision=[2]
        changed=dict(self.f.game,title='PIT at NO',milestone_id='new metadata')
        response=self.display(scan,**{'kalshi-context':changed})
        self.assertEqual(response['sideUpdate']['kalshi-quick-state']['data']['status'],'pending')
        release.set();self.ready()
        pending=response['sideUpdate']['kalshi-quick-state']['data']
        response=self.display(scan,**{'kalshi-context':changed,'kalshi-quick-state':pending})
        self.assert_terminal(response,'complete')
        self.assertIn('Top 3 by edge',str(response['response']))
        self.assertNotIn('Click Quick Filtering to compare',str(response['response']))
        self.assertNotIn('snapshot',scan);self.assertLess(len(json.dumps(scan)),3000)
        self.f.engines['PPP'].forecast.assert_called_once()

    def test_a_completed_job_is_not_discarded_at_the_five_minute_revision_boundary(self):
        scan=self.submit();self.ready();self.revision=[999]
        response=self.display(scan)
        self.assert_terminal(response,'complete')
        status=response['sideUpdate']['kalshi-quick-status']['children']['props']
        self.assertIn('16 evaluated',status['children'])
        self.assertEqual(json.loads(status['data-quick-scope']),[fixtures.view.href('NFL',self.f.game['id']),'live'])
        legacy=dict(scan);legacy.pop('scope')
        self.assert_terminal(self.display(legacy),'complete')

    def test_failure_is_visible_and_retry_does_not_display_the_previous_success_as_new(self):
        scan=self.submit();self.ready();self.assert_terminal(self.display(scan),'complete')
        self.f.exchange.all_quotes.side_effect=DataSourceError('offline fixture')
        failed=self.submit(2);self.ready()
        pending=dict(job=failed['job'],sequence=failed['sequence'],status='pending',progress=5)
        response=self.display(failed,**{'kalshi-quick-state':pending});self.assert_terminal(response,'error')
        self.assertIn('offline fixture',str(response));self.assertIn('retry',str(response))
        self.assertNotIn('Top 3 by edge',str(response['response']))
        self.f.exchange.all_quotes.side_effect=None
        retried=self.submit(3);self.ready();self.assert_terminal(self.display(retried),'complete')

    def test_settings_game_snapshot_and_prompt_changes_cannot_show_the_wrong_results(self):
        scan=self.submit();self.ready()
        for changes in [{'kalshi-quick-probability':10},{'kalshi-quick-edge':0},
                        {'kalshi-quick-game-methods':['EPA']},{'kalshi-quick-player-methods':['PGE']},
                        {'kalshi-snapshot':'archive.json'}]:
            response=self.display(scan,**changes)
            self.assert_terminal(response,'changed')
            self.assertIn('Click Quick Filtering',str(response['response']))
            self.assertNotIn('Top 3 by edge',str(response['response']))
        another='KXNFLGAME-ANOTHER'
        response=self.display(scan,**{'kalshi-context':dict(self.f.game,id=another),
                                     'market-url':fixtures.view.href('NFL',another)})
        self.assertIn('Click Quick Filtering',str(response['response']))
        self.assertNotIn('sideUpdate',response)

    def test_zero_matches_and_unsupported_contracts_are_completed_results_with_explanations(self):
        scan=self.submit(probability=100);self.ready()
        response=self.display(scan,**{'kalshi-quick-probability':100})
        self.assert_terminal(response,'complete');self.assertIn('No qualifying markets',str(response))
        self.assertIn('0 qualifying selections',str(response))
        self.f.snapshot['rows']=[dict(self.f.snapshot['rows'][0],market_type='scalar')]
        scan=self.submit(2);self.ready();response=self.display(scan)
        self.assert_terminal(response,'complete');self.assertIn('2 unavailable',str(response))

    def test_empty_quotes_with_no_timestamp_and_display_errors_terminate_cleanly(self):
        self.f.snapshot.update(rows=[],fetched_at=None)
        scan=self.submit();self.ready();response=self.display(scan)
        self.assert_terminal(response,'complete')
        self.assertIn('timestamp unavailable',str(response));self.assertIn('No qualifying markets',str(response))
        with patch('app.sections.exchanges.kalshi_analysis_callbacks.results',side_effect=ValueError('display fixture')):
            response=self.display(scan)
        self.assert_terminal(response,'error');self.assertIn('display fixture',str(response))

    def test_job_finishing_between_the_state_and_value_reads_is_not_reported_as_expired(self):
        scan=self.submit();self.ready();tasks=self.f.app._filter_jobs.tasks
        record=tasks.peek(scan['job'])
        with tasks.lock:tasks.values.pop(scan['job'])
        def finished(key):
            tasks.put(key,record)
            return dict(pending=False,error=None)
        with patch.object(tasks.queue,'state',side_effect=finished):response=self.display(scan)
        self.assert_terminal(response,'complete')

    def test_cold_background_quotes_are_resolved_inside_the_worker_before_forecasts(self):
        self.f.exchange.background=True
        scan=self.submit();self.ready();response=self.display(scan)
        self.assert_terminal(response,'complete')
        self.f.exchange.all_quotes.assert_called_once_with(self.f.game,refresh=True,save=False)
        self.f.exchange.history.return_value=['archive.json']
        self.f.exchange.saved.return_value=self.f.snapshot
        scan=self.submit(2,selected='archive.json');self.ready()
        response=self.display(scan,**{'kalshi-snapshot':'archive.json'})
        self.assert_terminal(response,'complete')
        self.f.exchange.all_quotes.assert_called_once()
        self.f.exchange.saved.assert_called_once_with(self.f.game,'Game Lines','archive.json')

    def test_threshold_only_change_reuses_live_quotes_and_estimates(self):
        self.f.exchange.background=True
        for engine in self.f.engines.values():
            engine.forecast.return_value=SimpleNamespace(
                diagnostics={},total=lambda line,side:MarketProbability(.78,.22,0))
        client=self.f.app.server.test_client()
        values={'kalshi-context':self.f.game,'kalshi-quick-game-methods':['PPP','EPA'],
                'kalshi-quick-player-methods':['WHP'],'kalshi-quick-edge':-100}
        tasks=self.f.app._filter_jobs.tasks

        def scan(sequence,probability,client=client):
            values.update({'kalshi-quick-request':fixtures.quick_request(sequence),
                           'kalshi-quick-probability':probability})
            response=post(self.f.app,'kalshi_quick_scan',values,'kalshi-quick-request.data',client=client)
            request=response['response']['kalshi-quick-scan']['data']
            self.ready()
            return request,tasks.peek(request['job'])

        with patch.object(kalshi_analysis,'rank',wraps=kalshi_analysis.rank) as price:
            _,first=scan(1,80)
            request,warm=scan(2,75)
            self.f.exchange.all_quotes.assert_called_once_with(self.f.game,refresh=True,save=False)
            self.assertEqual(price.call_count,2)
        self.assertEqual(first['ranked']['matches'],[])
        self.assertTrue(warm['reused_quotes'])
        self.assertEqual(warm['refilter_until'],first['refilter_until'])
        self.assertEqual(warm['snapshot']['fetched_at'],first['snapshot']['fetched_at'])
        self.assertEqual(len(warm['ranked']['matches']),8)
        for method in ['PPP','EPA']:
            self.f.engines[method].forecast.assert_called_once()
        response=self.display(request,**{'kalshi-quick-game-methods':['PPP','EPA'],
            'kalshi-quick-probability':75,'kalshi-quick-state':dict(job=request['job'],sequence=2,status='pending',progress=5)})
        self.assert_terminal(response,'complete')
        self.assertIn('8 qualifying selections',str(response))

        with patch('app.sections.exchanges.kalshi_analysis_callbacks.monotonic',return_value=warm['refilter_until']):
            _,expired=scan(3,76)
        self.assertFalse(expired['reused_quotes'])
        self.assertEqual(self.f.exchange.all_quotes.call_count,2)

    def test_reducing_methods_reuses_the_completed_live_snapshot_and_method_estimates(self):
        snapshot=self.f.snapshot
        player=dict(snapshot['rows'][0],ticker='KXNFLPASSYDS-PLAYER',event_ticker='KXNFLPASSYDS-26OCT25PITNO',
                    event_title='Test Quarterback: Passing Yards',category='Passing Props',line=200,strike_type='greater_or_equal')
        snapshot['rows'].append(player)
        self.f.players['WHP'].forecast.return_value=SimpleNamespace(
            forecasts={},selection=lambda row:MarketProbability(.8,.2,0))
        self.f.engines['ELO'].forecast.return_value=SimpleNamespace(
            diagnostics={},total=lambda line,side:MarketProbability(.5,.5,0))
        values={'kalshi-quick-probability':60,'kalshi-quick-edge':-100,
                'kalshi-quick-player-methods':['WHP'],'kalshi-context':self.f.game}
        client=self.f.app.server.test_client()
        tasks=self.f.app._filter_jobs.tasks

        def scan(sequence,methods,client=client):
            values.update({'kalshi-quick-request':fixtures.quick_request(sequence),'kalshi-quick-game-methods':methods})
            reply=post(self.f.app,'kalshi_quick_scan',values,'kalshi-quick-request.data',client=client)
            self.ready()
            return tasks.peek(reply['response']['kalshi-quick-scan']['data']['job'])

        full=['PPP','EPA','ELO']
        subset=['PPP','EPA']
        with patch.object(kalshi_analysis,'rank',wraps=kalshi_analysis.rank) as rank:
            first=scan(1,full)
            self.assertFalse(first['reused_quotes'])
            warm=scan(2,subset)
            self.assertTrue(warm['reused_quotes'])
            self.assertGreater(len(warm['ranked']['matches']),len(first['ranked']['matches']))
            self.assertEqual(warm['snapshot']['fetched_at'],first['snapshot']['fetched_at'])
            self.f.exchange.all_quotes.assert_called_once()
            self.assertEqual(rank.call_count,4)
            for engine in [*self.f.engines.values(),self.f.players['WHP']]:
                engine.forecast.assert_called_once()

        tasks.method_results.clear()
        fresh=scan(3,subset,client=self.f.app.server.test_client())
        self.assertFalse(fresh['reused_quotes'])
        self.assertEqual({key:value for key,value in warm['ranked'].items() if key!='player_fits'},
                         {key:value for key,value in fresh['ranked'].items() if key!='player_fits'})
        expired_again=scan(4,full)
        with patch('app.sections.exchanges.kalshi_analysis_callbacks.monotonic',return_value=expired_again['refilter_until']):
            after_expiry=scan(5,subset)
        self.assertFalse(after_expiry['reused_quotes'])
        self.assertEqual(self.f.exchange.all_quotes.call_count,4)

    def test_evicted_job_reports_expiry_and_client_polling_does_not_restart_terminal_jobs(self):
        scan=self.submit();self.ready()
        with self.f.app._filter_jobs.tasks.lock:self.f.app._filter_jobs.tasks.values.pop(scan['job'])
        response=self.display(scan);self.assert_terminal(response,'error');self.assertIn('expired',str(response))
        if not node():self.skipTest('Node runtime unavailable')
        meta=next(m for m in self.f.app._callback_list if isinstance(m['output'],str) and
                  'kalshi-quick-poll.disabled' in m['output'] and m.get('clientside_function'))
        kickoff=next(m for m in self.f.app._callback_list if 'kalshi-quick-request.data' in m['output'])
        worker=next(m for m in self.f.app._callback_list if 'kalshi-quick-scan.data' in m['output'])
        indicator='kalshi-starting-quick-progress.hidden'
        self.assertIs(worker['running']['running'][indicator],False)
        self.assertIs(worker['running']['runningOff'][indicator],True)
        config=dict(inline=self.f.app._inline_scripts,client=meta['clientside_function'],kickoff=kickoff['clientside_function'])
        script=Path(__file__).with_name('check_kalshi_quick_lifecycle.js')
        result=subprocess.run([node(),str(script)],input=json.dumps(config),text=True,capture_output=True,check=True)
        self.assertIn('Passed',result.stdout)


class WorkloadChecks(TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        now = datetime(2026, 12, 26, 15, tzinfo=timezone.utc)
        self.store = AvailabilityStore(directory=temp.name, now=lambda:now,
                                       fetch=Mock(side_effect=AssertionError('Unexpected fetch')))
        self.packet = dict(sport='NBA', version=SCHEMA_VERSION, fetched_at=now.isoformat(),
                           reports=[dict(team_code='ATL', player=name, status='Out', reported_at=now.isoformat())
                                    for name in ('Starting Guard','Starting Forward')])
        self.path = Path(temp.name)/'nba.json'
        self.path.write_text(json.dumps(self.packet))
        self.game = dict(sport='NBA', id='KXNBAGAME-26DEC26CHAATL', title='Charlotte at Atlanta',
                         start='2026-12-26T20:30:00+00:00')
        row = dict(fixtures.row(), event_ticker='KXNBA3PT-26DEC26CHAATL', ticker='KXNBA3PT-26DEC26CHAATL-2',
                   category='Player Props', title='Reserve Guard: 2+ threes', event_title='Charlotte at Atlanta: Threes',
                   line=1.5, yes_label='Reserve Guard: 2+', no_label='Reserve Guard: 2+', yes_ask=.7, no_ask=.4)
        self.snapshot = dict(rows=[row], sport='NBA', game_id=self.game['id'], category='All Markets',
                             fetched_at='2026-12-26T14:59:00+00:00')
        self.rows = []
        for name,position,minutes,games in [('Reserve Guard','G',20,range(6)), ('Starting Guard','G',30,range(3)),
                                             ('Starting Forward','F',32,range(3))]:
            for n in games:
                self.rows.append(dict(team='ATL', entity_id=name, _name=name.lower(), season=2026, game_id=str(n),
                                      event_date=pd.Timestamp('2026-12-01',tz='UTC')+pd.Timedelta(days=n),
                                      position=position, min=minutes, played=True))
        self.inputs = Mock(side_effect=lambda *_:(pd.DataFrame(self.rows),None,pd.DataFrame(self.rows)))
        self.availability = SimpleNamespace(store=self.store,_inputs=self.inputs)

    def scan(self, missing=False):
        def forecast(source,method):
            # A second publication arriving mid-scan must not split the methods.
            self.path.write_text(json.dumps(dict(self.packet,reports=[])))
            packet,_ = self.store.at_cutoff(source) if method=='ILA' else self.store.load(source)
            self.assertEqual(packet,self.packet)
            exclusions = [] if missing else [['ATL',r['player'].lower()] for r in packet['reports']]
            fit = SimpleNamespace(diagnostics={'minutes_if_playing':34.875})
            return SimpleNamespace(selection=lambda target:MarketProbability(.16,.84,0),
                                   forecasts={('Reserve Guard','player_threes'):fit},
                                   injury_report=dict(fetched_at=packet['fetched_at'],teams=['CHA','ATL'],players=[]),
                                   availability=dict(fetched_at=packet['fetched_at'],excluded=exclusions)),None,{}
        ranked,errors=quick_calculate(self.game,self.snapshot,'live',['PPP'],['PTR','ILA'],
                                     dict(probability=.75,edge=.01),None,forecast,availability=self.availability)
        self.assertEqual(errors,[])
        return ranked

    def test_same_report_across_methods_preserves_supported_probability_and_minutes(self):
        result=self.scan()
        item,=result['matches']
        self.assertEqual(item['side'],'no')
        self.assertAlmostEqual(item['probability'],.84)
        for text in ['ATL','PTR 34.9','ILA 34.9']:
            self.assertIn(text,item['role_context'])
        self.assertIn('3 games without Starting Forward, Starting Guard',item['injury_impact']['workload_sample'])
        self.assertEqual(self.store.load({'sport':'NBA','commence_time':self.game['start'],
                                          'pulled_at':self.packet['fetched_at']})[0]['reports'],[])

    def test_incomplete_rotation_exclusions_cannot_back_a_pick(self):
        result=self.scan(missing=True)
        self.assertFalse(result['matches'])
        self.assertIn('rotation exclusions',result['withheld']['Reserve Guard'])

    def test_joint_absences_and_both_directions(self):
        self.rows.append(dict(self.rows[-1],game_id='5', event_date=self.rows[5]['event_date']))
        result=self.scan()
        self.assertEqual(result['withheld_count'],1)
        self.assertIn('2 games without',result['withheld']['Reserve Guard'])
        for row in self.rows:
            row.update(team='PHI',position='RB',carries=4 if row['min']==20 else 15)
        source=dict(sport='NFL',pulled_at=self.packet['fetched_at'],commence_time=self.game['start'],
                    home_team='PHI',away_team='HOU')
        packet=dict(reports=[dict(team_code='PHI',player='Starting Guard',status='Out'),
                             dict(team_code='HOU',player='Starting Forward',status='Out')])
        game_line=dict(target=dict(market_key='alternate_totals',subject='Over'))
        props=[dict(target=dict(market_key='player_rush_attempts_alternate',subject='Reserve Guard'),
                    side=side,estimates=[]) for side in ('yes','no')]
        ranked=dict(matches=[game_line,*props])
        # The forward is on the other side of this report. The final game
        # lacks verified participation so it cannot count as a third absence.
        self.inputs.side_effect=lambda *_:(pd.DataFrame(self.rows),None,pd.DataFrame(self.rows).query("game_id != '5'"))
        screen(ranked,source,self.availability,packet,{})
        self.assertEqual(ranked['matches'],[game_line])
        self.assertEqual(ranked['withheld_count'],2)
        self.assertNotIn('Starting Forward',ranked['withheld']['Reserve Guard'])


class QuickProbabilityChecks(TestCase):
    def setUp(self):
        self.game=fixtures.game();self.snapshot=fixtures.snapshot()
        self.snapshot['rows']=[dict(self.snapshot['rows'][0],yes_ask=.5,no_ask=.125)]
        self.probabilities={'PPP':.875,'EPA':.75,'ELO':.9375}
        self.sources=[]
        def forecast(source,method):
            self.sources.append((source,method))
            p=self.probabilities[method]
            return SimpleNamespace(total=lambda line,side:MarketProbability(p,1-p,0),
                spread=lambda name,line:MarketProbability(p,1-p,0),home_team='NO',away_team='PIT',diagnostics={}),None
        self.forecast=Mock(side_effect=forecast)
        self.player=Mock(return_value=(SimpleNamespace(selection=lambda target:MarketProbability(.875,.125,0)),None,{}))

    def run_scan(self,criteria=None,methods=None,overrides=None):
        return quick_calculate(self.game,self.snapshot,'live',methods or ['PPP','EPA','ELO'],['WHP'],
            criteria or dict(probability=0,edge=-1),self.forecast,self.player,overrides)

    def test_consensus_uses_each_asks_own_probability_and_lowest_method_edge_with_strict_thresholds(self):
        ranked,errors=self.run_scan()
        yes=next(item for item in ranked['matches'] if item['side']=='yes')
        no=next(item for item in ranked['matches'] if item['side']=='no')
        self.assertEqual((yes['probability'],yes['implied'],yes['edge']),(.75,.5,.25))
        self.assertEqual((no['probability'],no['implied'],no['edge']),(.0625,.125,-.0625))
        self.assertEqual(len(yes['estimates']),3);self.assertEqual(errors,[])
        for criteria in [dict(probability=.75,edge=0),dict(probability=0,edge=.25)]:
            ranked,_=self.run_scan(criteria)
            self.assertFalse(any(item['side']=='yes' for item in ranked['matches']))
        self.assertTrue(all(source['pulled_at']=='2026-10-23T20:00:00+00:00' for source,_ in self.sources))

    def test_availability_changes_during_fitting_cannot_erase_calculated_probabilities(self):
        revisions=count()
        with patch('sports_analytics.kalshi_analysis.availability_revision',side_effect=lambda sport:[next(revisions)]) as revision:
            ranked,errors=self.run_scan()
        self.assertEqual(ranked['evaluated'],2);self.assertEqual(len(ranked['matches']),2)
        self.assertEqual(revision.call_count,1);self.assertEqual(errors,[])

    def test_quick_scan_prepares_quotes_once_and_skips_unused_presentation(self):
        self.snapshot['rows'].append(dict(self.snapshot['rows'][0],ticker='PLAYER',event_ticker='KXNFLPASSYDS-PLAYER',
            event_title='Player One: Passing yards',category='Passing Props',line=20,strike_type='greater_or_equal'))
        self.player.return_value[0].detail=Mock(side_effect=AssertionError('Quick Filtering does not display model details'))
        with patch.object(kalshi_analysis,'definition',wraps=kalshi_analysis.definition) as definitions, patch.object(
                kalshi_analysis,'implied',wraps=kalshi_analysis.implied) as prices, patch(
                'app.sections.markets.game_distribution.distributions',side_effect=AssertionError('Quick Filtering has no game charts')):
            ranked,errors=self.run_scan()
        self.assertEqual(definitions.call_count,2)
        self.assertEqual(prices.call_count,4)
        selected={(item['row']['ticker'],item['side']):item for item in ranked['matches']}
        self.assertEqual((selected['PLAYER','yes']['probability'],selected['PLAYER','yes']['edge']),(.875,.375))
        self.assertEqual((ranked['evaluated'],ranked['unavailable'],errors),(4,0,[]))

    def test_unavailable_asks_and_missing_selected_methods_are_excluded(self):
        self.snapshot['rows'][0]['yes_ask']=None
        ranked,_=self.run_scan()
        self.assertEqual(ranked['evaluated'],1);self.assertEqual(ranked['unavailable'],1)
        self.assertTrue(all(item['side']=='no' for item in ranked['matches']))
        self.forecast.side_effect=lambda source,method:(None,'Missing EPA history') if method=='EPA' else (
            SimpleNamespace(total=lambda line,side:MarketProbability(.875,.125,0),diagnostics={}),None)
        ranked,errors=self.run_scan()
        self.assertEqual(ranked['matches'],[]);self.assertEqual(ranked['unavailable'],2)
        self.assertIn('EPA: Missing EPA history',errors)

    def test_player_integer_thresholds_and_spread_sides_retain_binary_equality_mass(self):
        player=dict(self.snapshot['rows'][0],ticker='PLAYER',event_ticker='KXNFLPASSYDS-PLAYER',
            event_title='Player One: Passing yards',category='Passing Props',line=20,strike_type='greater_or_equal')
        spread=dict(self.snapshot['rows'][0],ticker='SPREAD',event_ticker='KXNFLSPREAD-GAME',
            yes_label='Pittsburgh wins by over 3.5 points',line=3.5)
        self.snapshot['rows']=[player,spread]
        ranked,errors=self.run_scan(methods=['PPP'])
        values={(item['row']['ticker'],item['side']):item['probability'] for item in ranked['matches']}
        self.assertEqual(values,{('PLAYER','yes'):.875,('PLAYER','no'):.125,('SPREAD','yes'):.875,('SPREAD','no'):.125})
        target=self.player.call_args.args[0]['rows'][0]
        self.assertEqual((target['line'],target['selection']),(19.5,'Over'))
        self.assertEqual(self.forecast.call_args.args[0]['rows'][0]['line'],-3.5)
        self.player.assert_called_once();self.forecast.assert_called_once();self.assertEqual(errors,[])


if __name__=='__main__':main()

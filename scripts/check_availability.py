"""Offline injury comparisons, source provenance, probability mass and dispatch."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from types import SimpleNamespace
from unittest import TestCase, main
from unittest.mock import Mock, patch
import json
import sys

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import numpy as np
import pandas as pd
from models.availability_effects import estimate
from models.Game_Outcome.PPP.PPP import PPPForecast
from models.Player_Stats.Usage_Opportunity.distributions import UsageOpportunityForecast
from models.Player_Stats.Usage_Opportunity.prediction_service import UsageMarketForecast
from models.Player_Stats.Weighted_Historical_Performance.core import WHPForecast
from models.Player_Stats.Weighted_Historical_Performance.prediction_service import PlayerMarketForecast
from sports_analytics.availability import AvailabilityStore, parse
from sports_analytics.data import DataSourceError
from sports_analytics.availability_adjustment import AvailabilityAdjuster, inputs, absence_columns, adjusted_distribution, summary, note, club
from models.Player_Stats.Playing_Time_Rotation.prediction_service import PlayingTimeRotationMarketService, team_code
from app.sections.information.availability_view import panel

NOW = datetime(2026,11,12,12,tzinfo=timezone.utc)


def payload(status='Out'):
    return dict(injuries=[dict(displayName='Boston Celtics',injuries=[dict(status=status,date='2026-11-12T10:00Z',
        athlete=dict(id='1',displayName='Player Alpha',team=dict(abbreviation='BOS')))])])


def snapshot():
    return dict(sport='NBA',game_id='upcoming',home_team='Boston Celtics',away_team='New York Knicks',
                pulled_at='2026-11-12T11:00:00Z',commence_time='2026-11-13T00:00:00Z',rows=[])


def history(n=40):
    players,teams = [],[]
    for i in range(n):
        day = pd.Timestamp('2026-10-01',tz='UTC')+pd.Timedelta(days=i)
        absent = bool(i%2 and i<n-1)
        opponent = ['NYK','ATL','LAL'][i%3]
        own_points = 110-12*absent+(i%3)
        other_points = 99+3*absent+(i%3)
        for team,other,points,allowed in [('BOS',opponent,own_points,other_points),(opponent,'BOS',other_points,own_points)]:
            common = dict(game_id=str(i),team=team,opponent=other,event_date=day,
                          available_at=day+pd.Timedelta(hours=8),season=2026,matchup=other+' @ '+team)
            teams.append(dict(**common,entity_id=team,entity_name=team,pts=points,min=240))
            b_minutes = 20+12*absent if team=='BOS' else 0
            a_minutes = 30 if team=='BOS' and not absent else 0
            b_points = 12+8*absent if team=='BOS' else 0
            a_points = 20 if a_minutes else 0
            if b_minutes:players.append(dict(**common,entity_id='B',entity_name='Player Beta',min=b_minutes,pts=b_points))
            if a_minutes:players.append(dict(**common,entity_id='A',entity_name='Player Alpha',min=a_minutes,pts=a_points))
            for j in range(8):
                players.append(dict(**common,entity_id=team+str(j),entity_name=team+' Bench '+str(j),
                                    min=(240-b_minutes-a_minutes)/8,pts=(points-b_points-a_points)/8))
    return pd.DataFrame(players),pd.DataFrame(teams)


class AvailabilityChecks(TestCase):
    def setUp(self):
        temp = TemporaryDirectory(); self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.fetch = Mock(return_value=payload())
        self.clock = NOW
        self.store = AvailabilityStore(self.root/'availability',fetch=self.fetch,now=lambda:self.clock)
        self.players,self.teams = history()
        self.repo = SimpleNamespace(root=self.root,load=Mock(return_value=(self.players,self.teams)))
        self.engine = AvailabilityAdjuster(self.repo,self.store,nfl_directory=self.root/'raw')
        self.network = patch('requests.sessions.Session.request',side_effect=AssertionError('No live network in tests'))
        self.network.start();self.addCleanup(self.network.stop)

    def role_feeds(self, *, starter=False, listed=True):
        def fetch(url):
            if url.endswith('/injuries'):
                return {'injuries': []}
            team = url.split('/')[-2].upper()
            data = dict(team=dict(abbreviation=team),status='success',timestamp=self.clock.isoformat())
            names=['Wing One', 'Player Beta' if listed else 'New Signing']+[f'Reserve {i}' for i in range(11)]
            players=[dict(id=str(i),displayName=name,status=dict(name='Active')) for i,name in enumerate(names)]
            if url.endswith('/roster'):
                return dict(data,athletes=players)
            if starter:
                players[:2]=players[1::-1]
            return dict(data,depthchart=[dict(positions={p:dict(athletes=players) for p in ['pg','sg','sf','pf','c']})])
        self.fetch.side_effect=fetch

    def minutes(self, values):
        for i,value in enumerate(values,40-len(values)):
            game=self.players.game_id.eq(str(i))
            player=game & self.players.entity_id.eq('B')
            bench=game & self.players.entity_id.eq('BOS0')
            self.players.loc[bench,'min']+=self.players.loc[player,'min'].item()-value
            self.players.loc[player,'min']=value
            if not value:
                self.players.loc[bench,'pts']+=self.players.loc[player,'pts'].item()
                self.players.drop(index=self.players.index[player],inplace=True)

    def test_reserve_minutes_drop_reaches_every_method_and_quick_filter(self):
        from app.sections.markets.mispricing import rank_markets, ALL_PROBABILITIES
        from sports_analytics.filtered_results import completed_scan
        from sports_analytics.injury_report import with_report, from_forecasts
        from app.sections.information.availability_view import injury_cards
        self.role_feeds()
        self.minutes([24,25,30,25,16])
        key=('Player Beta','player_points')
        game=dict(snapshot(),rows=[dict(subject=key[0],market_key='player_points_alternate',
                                        line=2.5,selection=side,odds=-290) for side in ('Over','Under')])
        base=PlayerMarketForecast({key:WHPForecast(9,16,'normal',True,[],[],{})})
        self.assertEqual(rank_markets(game,None,base,ALL_PROBABILITIES)['evaluated'],2)
        forecasts=[]
        for method in ('WHP','UO','OAM','PGE','PTR','ILA'):
            result=self.engine.apply(game,base,method)
            self.assertIn('median of 25',result.errors[key])
            self.assertEqual(rank_markets(game,None,result,ALL_PROBABILITIES)['matches'],[])
            self.assertIn(key,base.forecasts)
            forecasts.append(with_report(Mock(),game,(result,None),method=method)[0])
        report=from_forecasts(*forecasts)
        self.assertTrue(completed_scan(dict(evaluated=0,unavailable=2,injury_report=report)))
        self.assertFalse(completed_scan(dict(evaluated=0,unavailable=2)))
        cards=str(injury_cards(report,matches=[]))
        self.assertIn('Player Beta',cards)
        self.assertIn('Props withheld for 1 player',cards)
        self.assertEqual(self.fetch.call_count,5)
        self.clock+=timedelta(minutes=6)
        self.role_feeds(starter=True)
        self.assertIn(key,self.engine.apply(game,base,'WHP').forecasts)

    def test_recurring_nonparticipation_with_injury_feed_down_and_return(self):
        self.fetch.side_effect=DataSourceError('Unavailable')
        self.minutes([22,18,19,0,0])
        key=('Player Beta','player_points')
        base=PlayerMarketForecast({key:WHPForecast(12,16,'normal',True,[],[],{})})
        result=self.engine.apply(snapshot(),base,'WHP')
        self.assertIn('No minutes',result.errors[key])
        self.assertIn('injury report',result.role_check['missing'])
        self.clock+=timedelta(minutes=6)
        # Remove a teammate to invalidate one box. It cannot count as a missed game.
        self.players.drop(index=self.players.index[self.players.game_id.eq('39') &
                                                  self.players.entity_id.eq('BOS1')],inplace=True)
        self.assertIn(key,self.engine.apply(snapshot(),base,'WHP').forecasts)

    def test_stable_reserve_recent_return_and_roster_removal(self):
        self.minutes([0,0,0,0,23])
        self.role_feeds()
        key=('Player Beta','player_points')
        base=PlayerMarketForecast({key:WHPForecast(12,16,'normal',True,[],[],{})})
        self.assertEqual(self.engine.apply(snapshot(),base,'WHP').forecasts,base.forecasts)
        self.clock+=timedelta(minutes=6)
        self.role_feeds(listed=False)
        self.assertIn('roster',self.engine.apply(snapshot(),base,'WHP').errors[key])
        self.clock+=timedelta(days=1)
        self.fetch.reset_mock()
        self.assertIs(self.engine.apply(snapshot(),base,'WHP'),base)
        self.fetch.assert_not_called()

    def test_rotation_uses_current_exclusion_without_double_adjusting(self):
        alpha=('Player Alpha','player_points')
        beta=('Player Beta','player_points')
        base=PlayerMarketForecast({key:WHPForecast(12,16,'normal',True,[],[],{}) for key in (alpha,beta)})
        for method in ('PTR','ILA'):
            result=self.engine.apply(snapshot(),base,method)
            self.assertNotIn(alpha,result.forecasts)
            self.assertEqual(result.forecasts[beta],base.forecasts[beta])
            self.assertIn(alpha,base.forecasts)
        base.forecasts[beta].diagnostics['play_probability']=.25
        self.assertIn('25%',self.engine.apply(snapshot(),base,'ILA').errors[beta])

    def test_last_starter_with_returning_first_choice_and_doubtful_status(self):
        self.role_feeds()
        self.minutes([25]*5)
        key=('Player Beta','player_points')
        base=PlayerMarketForecast({key:WHPForecast(12,16,'normal',True,[],[],{})})
        game=snapshot()
        with patch.object(self.engine.rosters,'load',return_value={
            'BOS':dict(roster={'player beta':'active','wing one':'active'},depth=[['wing one','player beta']],
                       starters={'player beta'},fetched_at=NOW.isoformat())}):
            self.assertIn('Started the last game',self.engine.apply(game,base,'PTR').errors[key])
            self.clock+=timedelta(minutes=6)
            self.fetch.side_effect=None
            self.fetch.return_value=payload('Out')
            self.fetch.return_value['injuries'][0]['injuries'][0]['athlete']['displayName']='Wing One'
            self.assertIn(key,self.engine.apply(game,base,'PTR').forecasts)
            self.clock+=timedelta(minutes=6)
            self.fetch.return_value=payload('Doubtful')
            self.fetch.return_value['injuries'][0]['injuries'][0]['athlete']['displayName']='Player Beta'
            self.assertIn('doubtful',self.engine.apply(game,base,'PTR').errors[key])

    def test_injury_display_matches_actual_adjusted_projections(self):
        from sports_analytics.injury_report import annotate, with_report, from_forecasts
        from app.sections.information.availability_view import injury_cards, line_impact
        data=Mock()
        data.cached.return_value=None
        base=PPPForecast('BOS','NYK',110,100,12,15,{})
        prop=('Player Beta','player_points')
        player=PlayerMarketForecast({prop:WHPForecast(15,16,'normal',True,[],[],{})})
        def display(forecast,method):
            adjusted=self.engine.apply(snapshot(),forecast,method)
            return with_report(data,snapshot(),(adjusted,None),method=method)[0]
        game,props=display(base,'PPP'),display(player,'WHP')
        report=from_forecasts(game,props)
        total=dict(row=dict(market_key='alternate_totals'),estimates=[dict(method='PPP')])
        points=dict(target=dict(subject=prop[0],market_key='player_points_alternate'),method='WHP')
        other=dict(points,method='UO')
        matched=[total,points,other]
        annotate(dict(injury_report=report,matches=matched))
        self.assertNotIn('injury_impact',other)
        shift,=total['injury_impact']['changes']
        self.assertAlmostEqual(shift['delta'],game.home_mean+game.away_mean-210)
        self.assertEqual(shift['absences'],['Player Alpha'])
        shift,=points['injury_impact']['changes']
        self.assertEqual(shift['before'],15.)
        self.assertAlmostEqual(shift['after'],props.forecasts[prop].mean)
        self.assertIn('Projected points',str(line_impact(points)))
        self.assertIn('15.00',str(line_impact(points)))
        cards=str(injury_cards(report,matches=matched))
        self.assertIn('Team scoring with and without this player',cards)
        self.assertIn('2 qualifying lines with a recorded projection change',cards)
        self.assertIn('Teammate projections',cards)
        self.assertIn('minutes',cards)
        self.assertNotIn('Teammate projections',str(injury_cards(report,matches=[total,other])))
        duplicates=str(injury_cards(report,matches=[points,dict(points)]))
        self.assertEqual(duplicates.count('injury-teammate'),1)

    def test_structured_status_and_concurrent_single_fetch(self):
        def delayed_clock(_):
            self.clock += timedelta(seconds=1)
            return payload()
        self.fetch.side_effect=delayed_clock
        with ThreadPoolExecutor(max_workers=6) as pool:
            packets = list(pool.map(lambda _:self.store.load(snapshot()),range(6)))
        self.assertEqual(self.fetch.call_count,1)
        self.assertTrue(all(p[0]['reports'][0]['status']=='Out' for p in packets))
        self.assertEqual(packets[0][0]['reports'][0]['player_id'],'1')
        self.assertEqual(len(list((self.root/'availability/archive/nba').rglob('*.json'))),1)

    def test_input_preparation_shares_only_matching_work_and_retries_failures(self):
        game = snapshot()
        cutoff = pd.Timestamp(game['pulled_at'])
        entered, release, joined = Event(), Event(), Event()
        def blocked(*args):
            entered.set()
            if not release.wait(10):
                raise AssertionError('Input worker did not resume')
            raise DataSourceError('History temporarily unavailable')
        self.repo.load.side_effect = blocked
        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(self.engine._inputs, game, cutoff)
            try:
                self.assertTrue(entered.wait(5))
                pending = next(iter(self.engine._pending_inputs.values()))
                wait = pending.result
                def observe_join():
                    joined.set()
                    return wait()
                with patch.object(pending, 'result', observe_join):
                    second = pool.submit(self.engine._inputs, game, cutoff)
                    self.assertTrue(joined.wait(5))
            finally:
                release.set()
            for task in (first, second):
                with self.assertRaises(DataSourceError):
                    task.result()
        self.repo.load.assert_called_once()
        self.assertFalse(self.engine.input_cache)
        self.assertFalse(self.engine._pending_inputs)
        self.repo.load.side_effect = None
        value = self.engine._inputs(game, cutoff)
        self.assertIs(value, self.engine._inputs(game, cutoff))
        self.assertEqual(self.repo.load.call_count, 2)
        self.engine._inputs(dict(game, away_team='Atlanta Hawks'), cutoff)
        self.engine._inputs(game, cutoff - pd.Timedelta(hours=1))
        self.clock += timedelta(minutes=6)
        self.engine._inputs(game, cutoff)
        self.assertEqual(self.repo.load.call_count, 5)

    def test_opponent_alignment_uses_game_and_team_and_excludes_missing_scores(self):
        teams = self.teams.sample(frac=1, random_state=7)
        missing = teams.game_id.eq('3') & teams.team.ne('BOS')
        _, games, _ = inputs(self.players, teams[~missing], 'NBA', NOW)
        self.assertNotIn('3', set(games.game_id))
        scores = self.teams.set_index(['game_id','team']).pts.to_dict()
        self.assertEqual(games.points_allowed.tolist(),
                         [scores[row.game_id, row.opponent] for row in games.itertuples()])

    def test_public_feed_player_card_ids_and_active_status(self):
        source=payload('Active')
        athlete=source['injuries'][0]['injuries'][0]['athlete']
        athlete.pop('id');athlete['links']=[dict(href='https://www.espn.com/nba/player/_/id/12345/player-alpha')]
        packet=parse(source,'NBA',NOW.isoformat())
        self.assertEqual(packet['reports'][0]['player_id'],'12345')
        self.fetch.return_value=source
        result=self.engine.apply(snapshot(),PPPForecast('BOS','NYK',110,100,12,15,{}),'PPP')
        self.assertFalse(summary(result)['uncertain'])

    def test_historical_replay_only_uses_pre_cutoff_archives(self):
        self.store.load(snapshot())
        self.clock += timedelta(days=2)
        game = {**snapshot(),'pulled_at':NOW.isoformat()}
        packet,error = self.store.load(game)
        self.assertIsNotNone(packet);self.assertIsNone(error)
        self.assertEqual(self.fetch.call_count,1)
        packet,error = self.store.load({**game,'pulled_at':(NOW-timedelta(hours=1)).isoformat()})
        self.assertIsNone(packet);self.assertIn('archive',error)
        self.assertEqual(self.fetch.call_count,1)

    def test_rotation_keeps_eligible_archive_when_refresh_crosses_scan_cutoff(self):
        game = dict(snapshot(), pulled_at=(NOW+timedelta(minutes=6)).isoformat())
        self.store.load(snapshot())  # Out at noon
        self.clock += timedelta(minutes=7)
        self.fetch.return_value = payload('Active')
        service = PlayingTimeRotationMarketService(availability=self.store)
        def rotation(at):
            return service._availability(dict(game, pulled_at=at.isoformat()), pd.Timestamp(at), ['BOS','NYK'])
        earlier = rotation(NOW+timedelta(minutes=6))
        self.assertEqual(earlier['excluded'], [['BOS', 'player alpha']])
        self.assertEqual(pd.Timestamp(earlier['fetched_at']), NOW)
        self.assertEqual(rotation(self.clock)['excluded'], [])
        self.assertEqual(rotation(NOW-timedelta(seconds=1)), {})
        self.assertEqual(self.fetch.call_count, 2)

    def test_nba_report_clubs_match_box_score_clubs_in_both_forecast_paths(self):
        for source, canonical in [('NY', 'NYK'), ('NO', 'NOP'), ('SA', 'SAS'),
                                  ('GS', 'GSW'), ('UTAH', 'UTA'), ('WSH', 'WAS')]:
            with self.subTest(source=source):
                self.assertEqual(club(source, 'NBA'), canonical)
                self.assertEqual(team_code(source), canonical)
        self.assertEqual(club('WAS', 'NFL'), 'WSH')
        self.assertEqual(club('NO', 'NFL'), 'NO')

    def test_evening_game_uses_eastern_return_day_across_forecasts(self):
        game = dict(snapshot(), pulled_at=NOW.isoformat())
        injury = self.fetch.return_value['injuries'][0]
        injury['displayName'] = 'New York Knicks'
        entry = injury['injuries'][0]
        entry['athlete']['team']['abbreviation'] = 'NY'
        entry['details'] = {'returnDate': '2026-11-13'}
        service = PlayingTimeRotationMarketService(availability=self.store)
        key = ('Player Alpha', 'player_points')
        base = PlayerMarketForecast({key: WHPForecast(20,9,'normal',True,[],[],{})})
        # Midnight UTC is still the Nov 12 slate. A Nov 13 return is too late.
        for time, expected_out in [('2026-11-13T00:00Z', True), ('2026-11-13T04:30Z', True),
                                   ('2026-11-13T23:00Z', False)]:
            with self.subTest(tipoff=time):
                game['commence_time'] = time
                state = service._availability(game, pd.Timestamp(NOW), ['BOS','NYK'])
                self.assertEqual(state['excluded'], [['NYK','player alpha']] if expected_out else [])
                adjusted = self.engine.apply(game, base, 'WHP')
                self.assertEqual(key not in adjusted.forecasts, expected_out)
                self.assertIn(key, base.forecasts)

    def test_latest_status_correction_wins_and_ambiguous_status_does_not_exclude(self):
        entry = self.fetch.return_value['injuries'][0]['injuries'][0]
        entries = self.fetch.return_value['injuries'][0]['injuries']
        entries.append(dict(entry, status='Active', date='2026-11-12T11:00Z'))
        entries.append(dict(entry, date='2026-11-12T13:00Z'))  # unpublished at retrieval
        for stamp in ('2026-11-12T10:00Z', '2026-11-12T11:00Z'):
            entry['date'] = stamp
            self.clock += timedelta(minutes=6)
            base = PPPForecast('BOS','NYK',110,100,12,15,{})
            result = self.engine.apply(snapshot(), base, 'PPP')
            self.assertEqual(result.home_mean, base.home_mean)
            self.assertFalse(summary(result)['applied'])
            self.repo.load.assert_not_called()

    def test_bad_or_stale_feed_never_makes_an_adjustment(self):
        with self.assertRaises(Exception):parse(dict(articles=[]),'NBA',NOW.isoformat())
        self.store.load(snapshot());self.clock += timedelta(minutes=6)
        self.fetch.side_effect = ValueError('feed schema changed')
        packet,error = self.store.load(snapshot())
        self.assertIsNone(packet);self.assertIn('schema',error)
        self.store.load(snapshot());self.assertEqual(self.fetch.call_count,2)

    def test_team_effects_change_each_game_method_and_preserve_original(self):
        for method in ('PPP','EPA','ELO','PACE','AODE','FF'):
            base = PPPForecast('BOS','NYK',110,100,12,15,dict(as_of=snapshot()['pulled_at']))
            original = deepcopy(base)
            result = self.engine.apply(snapshot(),base,method)
            self.assertLess(result.home_mean,base.home_mean)
            self.assertGreater(result.away_mean,base.away_mean)
            self.assertGreaterEqual(result.margin_sd,base.margin_sd)
            self.assertGreaterEqual(result.total_sd,base.total_sd)
            self.assertNotEqual(result.spread('BOS',0).probability,base.spread('BOS',0).probability)
            self.assertEqual(base,original)
            evidence = summary(result)['applied'][0]
            self.assertGreaterEqual(evidence['joint_absence_games'],3)
            self.assertIn('win_rate',evidence['players'][0]['playing'])
            self.assertIsNotNone(panel(result))

    def test_established_absence_does_not_hide_a_supported_team_change(self):
        # Both are out together only twice, but the veteran was already
        # missing for the entire recent window. Keep the Alpha contrast.
        self._add_veteran()
        base = PPPForecast('BOS','NYK',110,100,12,15,dict(as_of=snapshot()['pulled_at']))
        for method in ('PPP','EPA','ELO','PACE','AODE','FF'):
            result = self.engine.apply(snapshot(),base,method)
            info = summary(result)
            self.assertEqual([p['player'] for p in info['applied'][0]['players']], ['absent:player alpha'])
            self.assertEqual(info['applied'][0]['joint_absence_games'],19)
            self.assertIn('Veteran Guard',info['team_notes'][0])
            self.assertLess(result.spread('BOS',11.5).probability,base.spread('BOS',11.5).probability)

    def test_two_recent_changes_still_require_joint_support(self):
        self._add_veteran(played_recently=True)
        base = PPPForecast('BOS','NYK',110,100,12,15,dict(as_of=snapshot()['pulled_at']))
        result = self.engine.apply(snapshot(),base,'PPP')
        self.assertEqual(summary(result)['applied'],[])
        self.assertIn('Insufficient joint history',summary(result)['team_notes'][0])
        self.assertEqual(result.spread('BOS',11.5).probability,base.spread('BOS',11.5).probability)

    def _add_veteran(self, played_recently=False):
        before = self.players.game_id.astype(int).lt(35)
        if played_recently:
            before |= self.players.game_id.eq('38')
        veteran = self.players.entity_id.eq('BOS0') & before
        self.players.loc[veteran, ['entity_id','entity_name']] = ['V','Veteran Guard']
        report = payload()
        injuries = report['injuries'][0]['injuries']
        second = deepcopy(injuries[0])
        second['athlete'].update(id='23',displayName='Veteran Guard')
        injuries.append(second)
        self.fetch.return_value = report

    def test_player_workload_updates_every_method_and_exact_mass(self):
        key = ('Player Beta','player_points')
        for method in ('WHP','UO','OAM','PGE'):
            base = WHPForecast(15,16,'normal',True,[],[],{}) if method=='WHP' else UsageOpportunityForecast([10,15,20],[.2,.6,.2],1000,{})
            forecast = PlayerMarketForecast({key:base}) if method=='WHP' else UsageMarketForecast({key:base})
            result = self.engine.apply(snapshot(),forecast,method)
            fitted = result.forecasts[key]
            self.assertGreater(fitted.mean,base.mean)
            self.assertAlmostEqual(sum(fitted.probabilities),1,places=12)
            self.assertTrue(all(int(x)==x for x in fitted.values))
            for line in (0,15,15.5,30):
                over,under = fitted.market(line,'Over'),fitted.market(line,'Under')
                self.assertAlmostEqual(over.win+over.loss+over.push,1,places=12)
                self.assertAlmostEqual(over.win,under.loss,places=12)
            self.assertEqual(forecast.forecasts[key].mean,15)

    def test_constant_teammate_absence_does_not_erase_supported_workload_change(self):
        # The veteran had a real role before Beta joined. Every appearance
        # in Beta's sample already reflects the veteran's absence.
        veteran = self.players.entity_id.eq('BOS0') & self.players.game_id.astype(int).lt(6)
        self.players.loc[veteran, ['entity_id','entity_name']] = ['V','Veteran Guard']
        before = self.players.entity_id.eq('B') & self.players.game_id.astype(int).lt(6)
        self.players.loc[before, ['entity_id','entity_name']] = ['R','Earlier Guard']
        report = payload()
        second = deepcopy(report['injuries'][0]['injuries'][0])
        second['athlete'].update(id='23',displayName='Veteran Guard')
        report['injuries'][0]['injuries'].append(second)
        self.fetch.return_value = report
        key = ('Player Beta','player_points')
        result = self.engine.apply(snapshot(),PlayerMarketForecast({key:WHPForecast(15,16,'normal',True,[],[],{})}),'WHP')
        effect = result.forecasts[key].diagnostics['availability']
        self.assertEqual([row['player'] for row in effect['players']],['absent:player alpha'])
        self.assertGreater(effect['workload_change'],0)
        self.assertGreater(result.forecasts[key].mean,15)

    def test_fractional_shift_preserves_mean_with_uncertainty(self):
        base = UsageOpportunityForecast([0,1,3],[.4,.5,.1],100,{})
        for shift in (-.25,.006,.25,2.75):
            for width in (0,1e-7,.025,.6,3):
                fit = adjusted_distribution(base,shift,width,nonnegative=False)
                self.assertAlmostEqual(fit.mean,base.mean+shift,places=11)
                self.assertAlmostEqual(sum(fit.probabilities),1,places=12)
                self.assertGreaterEqual(min(fit.probabilities),0)
        small = adjusted_distribution(base,.006,.001,nonnegative=True)
        self.assertGreater(small.market(1.5,'Over').win,base.market(1.5,'Over').win)
        self.assertAlmostEqual(small.market(1.5,'Over').win + small.market(1.5,'Under').win,1)

    def test_incomplete_box_scores_do_not_imply_absence(self):
        # Removing a small bench participant breaks minutes reconciliation.
        broken = self.players[~self.players.entity_id.eq('BOS0')]
        _,games,ledger = inputs(broken,self.teams,'NBA',NOW)
        self.assertFalse(games.team.eq('BOS').any())
        self.assertFalse(ledger.team.eq('BOS').any())

    def test_unknown_inactive_prop_not_priced_as_under_even_without_history(self):
        self.repo.load.side_effect = DataSourceError('No saved player history.')
        key = ('Player Alpha','player_points')
        base = PlayerMarketForecast({key:WHPForecast(20,9,'normal',True,[],[],{})})
        result = self.engine.apply(snapshot(),base,'WHP')
        self.assertNotIn(key,result.forecasts)
        self.assertIn('void',result.errors[key])
        self.assertIn('Player Alpha',result.role_check['withheld'])

    def test_questionable_is_not_assigned_arbitrary_probability(self):
        self.fetch.return_value = payload('Questionable')
        base = PPPForecast('BOS','NYK',110,100,12,15,{})
        result = self.engine.apply(snapshot(),base,'PPP')
        self.assertEqual(result.home_mean,base.home_mean)
        self.repo.load.assert_not_called()
        self.assertIn('Questionable',summary(result)['reason'])

    def test_filter_notice_lists_only_game_injuries_once_across_methods(self):
        source=payload('Questionable')
        source['injuries'][0]['injuries'].append(dict(status='Active',date='2026-11-12T10:00Z',
            athlete=dict(id='2',displayName='Healthy Player',team=dict(abbreviation='BOS'))))
        source['injuries'].append(dict(displayName='Los Angeles Lakers',injuries=[dict(status='Out',date='2026-11-12T10:00Z',
            athlete=dict(id='3',displayName='Other Game Player',team=dict(abbreviation='LAL')))]))
        self.fetch.return_value=source
        base=PPPForecast('BOS','NYK',110,100,12,15,{})
        ppp=self.engine.apply(snapshot(),base,'PPP')
        epa=self.engine.apply(snapshot(),base,'EPA')
        message=note(ppp,epa)
        self.assertEqual(message,'Game injuries: BOS — Player Alpha (Questionable).')
        self.assertNotIn('baseline',message)
        self.assertEqual(ppp.home_mean,base.home_mean)

    def test_filter_notice_does_not_expand_missing_history_explanations(self):
        self.repo.load.side_effect=DataSourceError('No saved player history.')
        result=self.engine.apply(snapshot(),PPPForecast('BOS','NYK',110,100,12,15,{}),'PPP')
        self.assertEqual(note(result),'Game injuries: BOS — Player Alpha (Out).')
        self.assertIn('baseline retained',summary(result)['reason'])

    def test_future_outcomes_and_revisions_do_not_leak(self):
        p,g,l = inputs(self.players,self.teams,'NBA',NOW)
        frame,columns,_ = absence_columns(g,l,[parse(payload(),'NBA',NOW.isoformat())['reports'][0]],'BOS',NOW)
        effect = estimate(frame,columns,['points','points_allowed'],NOW,'NBA')
        future = frame.iloc[:1].copy()
        future['event_date']=NOW+timedelta(days=1);future['available_at']=NOW+timedelta(days=2)
        future['points']=10000
        again = estimate(pd.concat([frame,future]),columns,['points','points_allowed'],NOW,'NBA')
        np.testing.assert_array_equal(effect.delta,again.delta)
        revised = frame.copy();revised.loc[revised[columns[0]].eq(1),'points']-=10
        changed = estimate(revised,columns,['points','points_allowed'],NOW,'NBA')
        self.assertLess(changed.delta[0],effect.delta[0])

    def test_established_absence_is_not_deducted_twice(self):
        _,games,ledger = inputs(self.players,self.teams,'NBA',NOW)
        frame,columns,_ = absence_columns(games,ledger,[parse(payload(),'NBA',NOW.isoformat())['reports'][0]],'BOS',NOW)
        frame.loc[frame.tail(5).index,columns]=1
        effect = estimate(frame,columns,['points','points_allowed'],NOW,'NBA')
        np.testing.assert_array_equal(effect.delta,[0,0])

    def test_integer_shift_keeps_fractional_mean_and_negative_yards(self):
        base = UsageOpportunityForecast([-4,0,10],[.1,.2,.7],100,{})
        shifted = adjusted_distribution(base,2.25,0,nonnegative=False)
        self.assertAlmostEqual(shifted.mean,base.mean+2.25)
        self.assertLess(min(shifted.values),0)
        bounded = adjusted_distribution(base,-20,0,nonnegative=True)
        self.assertEqual(bounded.values,[0]);self.assertAlmostEqual(bounded.probabilities[0],1)

    def test_nfl_scoring_rows_are_not_a_participation_ledger(self):
        players,teams = history()
        teams=teams.rename(columns={'pts':'pf'});teams['pa']=100
        _,games,ledger = inputs(players,teams,'NFL',NOW)
        self.assertTrue(ledger.empty)

    def test_nfl_snap_ledger_drives_game_and_teammate_usage(self):
        rename = {'BOS':'BAL','NYK':'CLE','ATL':'PIT','LAL':'CIN'}
        players,teams = history()
        for frame in (players,teams):
            for c in ('team','opponent'):frame[c]=frame[c].replace(rename)
        teams=teams.rename(columns={'pts':'pf'})
        players['attempts']=players['min'];players['carries']=players['min']/2;players['targets']=players['min']/3
        snaps=[]
        for (game,team),group in players.groupby(['game_id','team']):
            a=bool(group.entity_name.eq('Player Alpha').any())
            if a:snaps.append(dict(game_id=game,team=team,player='Player Alpha',pfr_player_id='A',offense_snaps=40,defense_snaps=0))
            snaps.append(dict(game_id=game,team=team,player='Player Beta' if team=='BAL' else team+' Lead',pfr_player_id=team+'B',offense_snaps=60,defense_snaps=0))
            for j in range(10):snaps.append(dict(game_id=game,team=team,player=team+' Off '+str(j),pfr_player_id=team+'o'+str(j),offense_snaps=(600-40*a)/10,defense_snaps=0))
            for j in range(11):snaps.append(dict(game_id=game,team=team,player=team+' Def '+str(j),pfr_player_id=team+'d'+str(j),offense_snaps=0,defense_snaps=60))
        self.engine.nfl_directory.mkdir(parents=True)
        pd.DataFrame(snaps).to_csv(self.engine.nfl_directory/'snap_counts_2026.csv',index=False)
        self.repo.load.return_value=(players,teams)
        self.fetch.return_value=payload()
        self.fetch.return_value['injuries'][0]['displayName']='Baltimore Ravens'
        self.fetch.return_value['injuries'][0]['injuries'][0]['athlete']['team']['abbreviation']='BAL'
        game={**snapshot(),'sport':'NFL','home_team':'Baltimore Ravens','away_team':'Cleveland Browns'}
        original=PPPForecast('BAL','CLE',26,22,12,15,{})
        result=self.engine.apply(game,original,'PPP')
        self.assertLess(result.home_mean,original.home_mean)
        for market in ('player_pass_yds','player_rush_yds','player_reception_yds'):
            key=('Player Beta',market)
            base=UsageOpportunityForecast([100,150,200],[.2,.6,.2],1000,{})
            result=self.engine.apply(game,UsageMarketForecast({key:base}),'UO')
            self.assertGreater(result.forecasts[key].mean,base.mean)
            self.assertTrue(summary(result)['applied'])

    def test_new_base_forecast_cannot_reuse_an_old_adjusted_value(self):
        first=self.engine.apply(snapshot(),PPPForecast('BOS','NYK',110,100,12,15,{}),'PPP')
        second=self.engine.apply(snapshot(),PPPForecast('BOS','NYK',120,100,12,15,{}),'PPP')
        self.assertAlmostEqual(second.home_mean-first.home_mean,10)

    def test_unseen_joint_absences_are_not_added_independently(self):
        _,games,ledger=inputs(self.players,self.teams,'NBA',NOW)
        frame,columns,_=absence_columns(games,ledger,[parse(payload(),'NBA',NOW.isoformat())['reports'][0]],'BOS',NOW)
        frame['absent:other']=1-frame[columns[0]]
        self.assertIsNone(estimate(frame,[*columns,'absent:other'],['points','points_allowed'],NOW,'NBA'))


if __name__=='__main__':main()

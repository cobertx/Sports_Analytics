"""Offline settlement and report selection checks for the accuracy audit."""
from pathlib import Path
from datetime import date
import sys
from unittest import TestCase, main

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from sports_analytics.nba_quick_audit import POLICY_VERSION, score, settle


class AuditChecks(TestCase):
    def sample(self, outcomes):
        start = pd.date_range('2026-10-20', periods=len(outcomes), tz='UTC')
        return pd.DataFrame(dict(game=start.strftime('%Y%m%d'), probability=.85, won=outcomes,
                                 quote=start-pd.Timedelta(hours=5), start=start,
                                 available=start+pd.Timedelta(hours=5), family='Player props',
                                 methods='UO, WHP', forecasts=[dict(UO=.85, WHP=.9) for _ in outcomes],
                                 selection='Player 2+', market='Threes',
                                 edge=.04, implied=.81))

    def test_temperature_requires_independent_games_and_improvement_on_later_quotes(self):
        from models.selection_calibration import validated_fit, scale_probability
        part = self.sample([0, 1, 1] * 10)
        self.assertIsNone(validated_fit(part.iloc[:-1]))
        fit = validated_fit(part)
        self.assertEqual((fit['games'], fit['checked']), (30, 10))
        self.assertLess(fit['log_delta'], 0)
        self.assertLess(fit['brier_delta'], 0)
        ladder = pd.concat([part] + [part.iloc[:1]] * 30)
        self.assertAlmostEqual(validated_fit(ladder)['slope'], fit['slope'])
        self.assertIsNone(validated_fit(self.sample([0] * 20 + [1] * 10)))
        self.assertIsNone(validated_fit(self.sample([1] * 35)))
        p = [scale_probability(x, fit['slope']) for x in [0, .1, .5, .9, 1]]
        self.assertEqual(p, sorted(p))
        self.assertAlmostEqual(p[2], .5)
        self.assertLess(p[3], .9)
        self.assertAlmostEqual(p[1] + p[3], 1)

    def test_method_comparison_weights_each_game_once_on_the_same_lines(self):
        from sports_analytics.nba_quick_audit import method_scores
        part = self.sample([1, 1, 0])
        part.loc[1, 'game'] = part.loc[0, 'game']
        part.at[2, 'forecasts'] = dict(UO=.92, WHP=.85)
        scores = {row['method']: row for row in method_scores(part)}
        self.assertAlmostEqual(scores['UO']['probability'], (.85+.92)/2)
        self.assertAlmostEqual(scores['WHP']['brier'], (.1**2+.85**2)/2)
        self.assertAlmostEqual(scores['Lowest']['probability'], .85)
        self.assertAlmostEqual(scores['Quote']['brier'], (.19**2+.81**2)/2)
        part.at[0, 'forecasts'] = {}
        self.assertFalse(method_scores(part))

    def test_separate_yes_no_rates_do_not_count_alternate_lines_as_extra_games(self):
        from sports_analytics.nba_quick_audit import side_scores
        part = self.sample([1, 1, 0, 0]).assign(side=['No', 'No', 'No', 'Yes'])
        part.loc[1, 'game'] = part.loc[0, 'game']
        no, yes = side_scores(part)
        self.assertEqual((no['side'], no['games'], no['hit']), ('No', 2, .5))
        self.assertEqual((yes['side'], yes['games'], yes['hit']), ('Yes', 1, 0))
        self.assertFalse(side_scores(part.assign(side='Over')))

    def test_published_after_quote_or_mismatched_panel_cannot_supply_support(self):
        from sports_analytics.nba_quick_audit import calibration_fits
        part = self.sample([1, 0, 1] * 10)
        final = part.available.max()
        before = final + pd.Timedelta(seconds=1)
        self.assertFalse(calibration_fits(part, final))
        self.assertTrue(calibration_fits(part, before))
        for name, value in [('methods', 'UO'), ('family', 'Totals'), ('edge', .01),
                            ('probability', .75), ('available', pd.NaT)]:
            changed = part.copy()
            changed.loc[0, name] = value
            self.assertFalse(calibration_fits(changed, before), name)
        part.at[0, 'forecasts'] = dict(UO=.84, WHP=.90)
        self.assertFalse(calibration_fits(part, before))

    def test_each_candidate_uses_only_earlier_finals(self):
        from models.selection_calibration import replay
        part = self.sample([0, 1] * 16)
        part.loc[0, 'available'] = part.loc[20, 'quote']
        original = replay(part)
        self.assertFalse(original.loc[20, 'tested'])
        self.assertTrue(original.loc[21, 'tested'])
        part.loc[21:, 'won'] = 1
        self.assertEqual(original.loc[21, 'candidate'], replay(part).loc[21, 'candidate'])
        part.loc[0, 'quote'] = part.loc[0, 'start']
        with self.assertRaises(ValueError):
            replay(part)

    def test_filter_replay_agrees_with_the_live_gate_and_ignores_future_outcomes(self):
        from models.selection_calibration import replay, scale_probability, validated_fit
        part = self.sample([0, 1, 1] * 12)
        scored = replay(part, simulate_filter=True)
        self.assertTrue(scored.calibrated.iloc[:30].eq(.85).all())
        for index in range(30, len(part)):
            fit = validated_fit(part.iloc[:index])
            self.assertAlmostEqual(scored.calibrated.iloc[index], scale_probability(.85, fit['slope']))
        part.loc[30:, 'won'] = 1
        updated = replay(part, simulate_filter=True)
        self.assertEqual(scored.calibrated.iloc[30], updated.calibrated.iloc[30])

    def test_forecast_replay_restores_full_edge_before_thresholds_without_rewriting(self):
        from sports_analytics.nba_quick_probability import POLICY
        from sports_analytics.nba_quick_audit import replay_forecasts, select
        rows = pd.DataFrame(dict(game=['1','2','3'], market=['Points']*3, selection=['Player 3+']*3,
                                 probability=[.80,.81,.80], implied=[.76]*3, edge=[.04,.05,.04],
                                 raw_probability=[.84,None,None], policy=[POLICY,'original',POLICY], won=[1,0,1]))
        restored = replay_forecasts(rows)
        pd.testing.assert_frame_equal(restored,replay_forecasts(restored))
        settled,_ = select(restored,{},probability=.80,edge=.05)
        self.assertEqual(settled.game.tolist(),['1'])
        self.assertAlmostEqual(settled.iloc[0].probability,.84)
        self.assertAlmostEqual(settled.iloc[0].edge,.08)
        self.assertEqual(rows.iloc[0].probability,.80)

    def test_normalized_targets_preserve_team_side_and_player_stat_combinations(self):
        from models.Player_Stats.Weighted_Historical_Performance.historical_data import identity_name
        teams={'Boston Celtics':100,'Chicago Bulls':102}
        players={identity_name('Test Player'):[dict(min=12,pts=20,ast=6,reb=2)]}
        def result(market,subject,line,direction='Over',opposite=False):
            target=dict(market_key=market,subject=subject,line=line,selection=direction,opposite=opposite)
            return settle(dict(target=target),teams,players)
        self.assertTrue(result('alternate_spreads','Boston Celtics',2.5))
        self.assertIsNone(result('alternate_spreads','Boston Celtics',2))
        self.assertFalse(result('team_totals','Chicago Bulls',101.5,'Under'))
        self.assertTrue(result('team_totals','Chicago Bulls',101.5,'Under',True))
        self.assertIsNone(result('team_totals','Unknown',50.5))
        self.assertTrue(result('player_points_rebounds_assists_alternate','Test Player',27.5))
        self.assertFalse(result('player_assists','Test Player',5.5,opposite=True))
        self.assertIsNone(result('player_blocks','Test Player',1.5))
        self.assertIsNone(result('player_points','Test Player',20))
        players[identity_name('Test Player')][0]['min']=0
        self.assertIsNone(result('player_points','Test Player',19.5))

    def test_price_replay_is_idempotent_and_bands_weight_each_game_once(self):
        from sports_analytics.nba_quick_probability import POLICY
        from sports_analytics.nba_quick_audit import replay_adjustment, _bands, probability_band
        rows = pd.DataFrame(dict(game=['1','1','1','2'], probability=[.88,.82,.82,.82],
                                 implied=[.76]*4, edge=[.12,.06,.06,.06], won=[1,1,1,0],
                                 policy=['original',POLICY,POLICY,POLICY]))
        repriced = replay_adjustment(rows)
        pd.testing.assert_frame_equal(repriced,replay_adjustment(repriced))
        self.assertEqual(rows.probability.iloc[0],.88)
        self.assertAlmostEqual(repriced.probability.iloc[0],.82)
        self.assertEqual(_bands(repriced)[80],dict(lower=80,games=2,lines=4,per_game=.5))
        self.assertEqual([probability_band(p) for p in [.7999,.8,.85,1]],[75,80,85,95])

    def test_legacy_kalshi_labels_require_exact_market_side_and_team(self):
        from sports_analytics.nba_quick_audit import archived_kalshi_target, settle_target
        teams={'Boston Celtics':100,'Chicago Bulls':102}
        players={'test player':[dict(min=30,fg3m=2)]}
        def grade(market,label,side='Yes',category='Game Lines',clubs=teams):
            match=dict(market='Boston vs Chicago: '+market,selection=label,direction=side,category=category)
            target=archived_kalshi_target(match,clubs)
            return settle_target(target,clubs,players) if target else None
        self.assertFalse(grade('Total Points','Full Game: Over 201.5 points scored','No'))
        self.assertTrue(grade('Team Total','Chicago over 101.5 points scored'))
        self.assertFalse(grade('Spread','Chicago wins by over 2.5 points'))
        self.assertTrue(grade('Threes','Test Player: 2+ threes','Yes','Player Props'))
        self.assertFalse(grade('Threes','Test Player: 2+ threes','No','Player Props'))
        self.assertTrue(grade('Threes','Test Player: 2+ threes — Test Player: 2+','Yes','Player Props'))
        self.assertIsNone(grade('Threes','Test Player: 2+ threes — Test Player: 3+','Yes','Player Props'))
        self.assertTrue(grade('Total Points','Full Game: Over 201.5 points scored — Over 201.5 points'))
        self.assertIsNone(grade('Threes','Test Player: 2+ threes',None,'Player Props'))
        self.assertIsNone(grade('Assists','Test Player: 2+ threes','Yes','Player Props'))
        self.assertIsNone(grade('Total Points','First Half: Over 99.5 points scored'))
        self.assertIsNone(grade('Spread','Los Angeles wins by over 2.5 points',
                                clubs={'Los Angeles Lakers':101,'Los Angeles Clippers':100}))

    def test_game_lines_and_pushes(self):
        teams = {'Boston Celtics': 100, 'Chicago Bulls': 102}
        def game(market, text):
            return settle(dict(market=market, category='Game Lines', selection=text), teams, {})
        self.assertTrue(game('Alternate points total', 'Over 201.5 Points'))
        self.assertFalse(game('Alternate points total', 'Under 201.5 Points'))
        self.assertTrue(game('Alternate spreads', 'Boston Celtics +2.5'))
        self.assertFalse(game('Alternate spreads', 'Chicago Bulls -2.5'))
        self.assertIsNone(game('Alternate spreads', 'Boston Celtics +2'))
        self.assertIsNone(game('Alternate spreads', 'Other Team +2.5'))

    def test_milestones_require_unique_playing_player_and_observed_values(self):
        match = dict(category='Player Props', market='Alt Points + Rebounds',
                     selection='A. Player 15+ Points + Rebounds')
        row = dict(pts=10, reb=5, min=20)
        def resolve(*rows):
            return settle(match, {}, {'a player': rows})
        self.assertTrue(resolve(row))
        self.assertFalse(resolve(dict(row, reb=4)))
        for rows in ((), (row, row), (dict(row, min=0),), (dict(row, reb=None),)):
            self.assertIsNone(resolve(*rows))

    def test_only_first_pre_game_occurrence_counts(self):
        start = pd.Timestamp('2026-12-03T01:00Z')
        teams = {'7': pd.DataFrame(dict(entity_name=['A','B'], pts=[100,102], event_date=[start,start]))}
        match = dict(market='Alternate points total', selection='Over 201.5 Points',
                     category='Game Lines', probability=.8, estimates=[dict(probability=.8),dict(probability=.92)])
        run = dict(game_id='7', matchup='A at B', start='2026-12-03T01:10Z', weighting_policy=POLICY_VERSION,
                   quote_time='2026-12-02T21:00Z', saved_at='2026-12-02T22:00Z', matches=[match])
        runs = [dict(run, weighting_policy='old'), dict(run, saved_at=start.isoformat()),
                dict(run, quote_time='2026-12-02T23:00Z'), run, dict(run, matches=[dict(match, probability=.9)])]
        rows, counts = score(runs, teams, {})
        self.assertEqual(counts, dict(eligible_runs=2, repeat=1))
        self.assertEqual(rows.probability.tolist(), [.8])
        self.assertAlmostEqual(rows.gap.iloc[0], .12)
        self.assertAlmostEqual(rows.brier.iloc[0], .04)

    def test_thresholds_method_set_and_publication_precede_deduplication(self):
        start = pd.Timestamp('2026-12-19T00:00Z')
        final = start + pd.Timedelta(hours=5)
        teams = {'7': pd.DataFrame(dict(entity_name=['A','B'], pts=[100,102], event_date=[start]*2,
                                        available_at=[final]*2))}
        run = dict(game_id='7', matchup='A at B', start=start.isoformat(), weighting_policy=POLICY_VERSION,
                   quote_time='2026-12-18T20:00Z', saved_at='2026-12-18T21:00Z')
        def match(p, edge, method='PPP'):
            return dict(market='Alternate points total', selection='Over 201.5 Points', category='Game Lines',
                        probability=p, implied=p-edge, edge=edge, estimates=[dict(method=method, probability=p)])
        runs = [dict(run, matches=[m]) for m in (match(.8,.05), match(.83,.01000000000000001),
                match(.93,.06,'EPA'), match(.85,.03), match(.88,.04))]
        settings = dict(day=date(2026,12,18), methods={'PPP'}, probability=.8, edge=.01)
        self.assertTrue(score(runs, teams, {}, before=final, **settings)[0].empty)
        rows, counts = score(runs, teams, {}, before=final+pd.Timedelta(seconds=1), **settings)
        self.assertEqual(rows.probability.tolist(), [.85])
        self.assertAlmostEqual(rows.implied_brier.iloc[0], .18**2)
        self.assertEqual(counts['repeat'], 1)

    def test_player_box_must_also_be_known(self):
        start = pd.Timestamp('2026-12-19T00:00Z')
        late = start + pd.Timedelta(hours=12)
        teams = {'7': pd.DataFrame(dict(entity_name=['A','B'], pts=[100,102], event_date=[start]*2,
                                        available_at=[start+pd.Timedelta(hours=6)]*2))}
        players = {'7': pd.DataFrame([dict(entity_name='A Player', pts=9, min=20, available_at=late)])}
        match = dict(market='Alt Points', category='Player Props', selection='A Player 10+ Points',
                     probability=.81, implied=.72, edge=.09)
        run = dict(game_id='7', matchup='A at B', start=start.isoformat(), weighting_policy=POLICY_VERSION,
                   quote_time='2026-12-18T20:00Z', saved_at='2026-12-18T21:00Z', matches=[match])
        self.assertTrue(score([run], teams, players, before=late)[0].empty)
        rows, _ = score([run], teams, players, before=late+pd.Timedelta(hours=1))
        self.assertEqual(rows.won.tolist(), [0])


if __name__ == '__main__':
    main()

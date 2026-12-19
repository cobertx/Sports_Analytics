"""Offline settlement and report selection checks for the accuracy audit."""
from pathlib import Path
from datetime import date
import sys
from unittest import TestCase, main

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from sports_analytics.nba_quick_audit import POLICY_VERSION, score, settle


class AuditChecks(TestCase):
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

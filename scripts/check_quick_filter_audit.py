"""Offline settlement and report selection checks for the accuracy audit."""
from pathlib import Path
import sys
from unittest import TestCase, main

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts.audit_quick_filter import POLICY_VERSION, score, settle


class AuditChecks(TestCase):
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


if __name__ == '__main__':
    main()

"""NBA and NFL injury cards use the same club, games, and as-of window on both sides."""
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest import TestCase, main
from unittest.mock import Mock, patch

import pandas as pd

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from app.sections.information.availability_view import injury_cards, panel
from sports_analytics.history_freshness import saved_nba_history, ScanInputs
from sports_analytics.injury_report import contributions, with_report, for_game, latest, annotate, build_report
from sports_analytics.information import timestamp
from sports_analytics.injury_history import comparisons, nba_participation
from app.sections.information.availability_view import history_text


NOW=timestamp('2026-12-20T15:00:00Z')
SNAPSHOT=dict(sport='NBA',commence_time='2026-12-21T22:00:00Z',pulled_at=NOW.isoformat())
INJURY=dict(team='BOS',player='Test Player Jr.',status='Questionable')


def box(game, team='BOS', **changes):
    return {**dict(game_id=str(game),team=team,entity_name='Test Player',entity_id='11',
                   event_date=f'2026-12-{game:02d}T00:00:00Z',min=25,pts=20,reb=8,ast=4),**changes}


class InjuryHistory(TestCase):
    def setUp(self):
        dates=pd.date_range('2026-12-01',periods=7,tz='UTC')
        games=pd.DataFrame(dict(game_id=list('1234567'),team='BOS',event_date=dates,
            ready=[*dates[:6],NOW],points=[180,100,102,110,120,130,180],points_allowed=105))
        games['won']=games.points.gt(games.points_allowed).astype(float)
        ledger=[]
        for player,ids in [('ada','234'),('bea','235'),('cee','1234567')]:
            for game in ids:
                ledger.append(dict(game_id=game,team='BOS',_name=player,entity_id=player,
                                   event_date=dates[int(game)-1],played=not (player=='cee' and game=='6')))
        players=pd.DataFrame([dict(game_id=str(i),team='BOS',_name='cee',entity_id='cee',
                                    pts=2*i,reb=i) for i in range(1,8)])
        self.history=games,pd.DataFrame(ledger),players

    def split(self,market,subject):
        return comparisons(self.history,'NBA',['NYK','BOS'],market,subject,
                           [('BOS','Ada'),('BOS','Bea'),('NYK','Cee')],NOW)

    def test_joint_absences_exclude_pre_tenure_mixed_and_late_boxes(self):
        joint,*single=self.split('alternate_totals','Over')
        self.assertEqual(joint['names'],['Ada','Bea'])
        self.assertEqual(joint['playing'],dict(n=2,win=0,points=101,margin=-4,total=206))
        self.assertEqual(joint['missing'],dict(n=1,win=1,points=130,margin=25,total=235))
        self.assertEqual(len(single),2)
        self.assertIn('+100.0 pp',history_text(joint))
        self.assertIn('small sample',history_text(joint))

    def test_partial_boxes_only_prove_positive_minutes_in_team_splits(self):
        games, ledger, _ = self.history
        games = games.assign(verified=~games.game_id.isin(['3','4']))
        rows = games.loc[games.game_id.isin(['2','3','7'])].copy()
        rows = rows.assign(_name='ada', entity_id='10', entity_name='Ada', pts=15,
                           available_at=rows.ready)
        rows['min'] = 30
        history = games,ledger,rows
        with patch('sports_analytics.injury_history._season',return_value=history):
            roster = nba_participation(Path(__file__),2026,'BOS',NOW)
        self.assertEqual(roster['ada']['played'],{'2':30,'3':30})
        self.assertEqual(roster['ada']['missed'],{'5','6'})
        split, = comparisons(history,'NBA',['NYK','BOS'],'alternate_spreads','BOS',[('BOS','Ada')],NOW)
        self.assertEqual(split['playing']['margin'],-4)
        self.assertEqual(split['missing']['margin'],20)

    def test_prop_counts_only_appearances_never_zero_fills_dnp_or_missing_components(self):
        splits=self.split('player_points_rebounds_alternate','Cee')
        self.assertEqual(len(splits),2)
        ada=next(row for row in splits if row['names']==['Ada'])
        self.assertEqual(ada['playing'],dict(n=3,stat=9))
        self.assertEqual(ada['missing'],dict(n=1,stat=15))
        self.history[2].loc[4,'reb']=float('nan')
        self.assertEqual([r['names'] for r in self.split('player_points_rebounds','Cee')],[['Bea']])
        self.assertEqual(self.split('player_points','Unknown'),[])

    def test_traded_and_ambiguous_players_are_excluded(self):
        ledger=self.history[1]
        ledger.loc[2,'team']='NYK'
        ledger.loc[3,'entity_id']='duplicate'
        self.assertFalse(self.split('alternate_spreads','BOS'))


class InjuryCards(TestCase):
    def test_injuries_stay_in_their_own_team_section(self):
        players=[dict(INJURY,player='One'),dict(INJURY,team='NYK',player='Two'),dict(INJURY,player='Three')]
        report=dict(players=players,teams=['NYK','BOS'],season=2026,cutoff=NOW.isoformat())
        panel=injury_cards(report,matches=[])
        ny,bos=panel.children[-1].children[1].children
        self.assertIn('Two',str(ny))
        self.assertNotIn('Three',str(ny))
        self.assertIn('Three',str(bos))
        self.assertIn('One',str(bos))
        self.assertNotIn('Two',str(bos))

    def setUp(self):
        self.players=pd.DataFrame([box(1),box(2,pts=10),box(3,min=0),box(4,'ATL'),box(5,available_at=NOW.isoformat()),box(21)])
        self.teams=pd.DataFrame([box(n,entity_name='Celtics',entity_id='1',pts=120 if n==2 else 80,reb=40,ast=25)
                                 for n in (1,2,3,5,21)])
        self.data=Mock()
        self.data.cached.side_effect=[SimpleNamespace(frame=frame) for frame in (self.players,self.teams)]

    def test_team_share_uses_only_prior_appearances_for_this_club(self):
        item=contributions(self.players,self.teams,[INJURY],NOW)['BOS','test player']
        self.assertEqual(item['games'],2)
        self.assertEqual(item['stats']['pts'],dict(average=15,share=.15))
        self.assertEqual(item['stats']['reb']['share'],.2)
        self.assertEqual(item['stats']['ast']['share'],.16)

    def test_missing_totals_zero_denominator_and_ambiguous_players(self):
        no_team=contributions(self.players,None,[INJURY],NOW)['BOS','test player']
        self.assertEqual(no_team['stats']['pts'],dict(average=15,share=None))
        self.teams['ast']=0
        self.players['ast']=0
        self.teams.loc[0,'reb']=float('nan')
        item=contributions(self.players,self.teams,[INJURY],NOW)['BOS','test player']
        self.assertIsNone(item['stats']['reb']['share'])
        self.assertIsNone(item['stats']['ast']['share'])
        self.assertEqual(item['stats']['ast']['average'],0)
        self.players.loc[0,'entity_id']='12'
        self.assertEqual(contributions(self.players,self.teams,[INJURY],NOW),{})

    def test_shared_scan_keeps_model_unchanged_and_displays_unmatched_status(self):
        info=dict(injuries=[INJURY,dict(INJURY,player='Missing Player',status='Out')],fetched_at=NOW.isoformat())
        base=SimpleNamespace(diagnostics=dict(availability=info))
        with saved_nba_history(ScanInputs()):
            for _ in range(2):
                shown,error=with_report(self.data,SNAPSHOT,(base,None))
                self.assertIsNone(error)
                self.assertFalse(hasattr(base,'injury_report'))
                markup=str(panel(shown))
                for value in ['Test Player Jr.','Questionable','15.0%','Missing Player','No matching appearances']:
                    self.assertIn(value,markup)
        self.assertEqual(self.data.cached.call_count,2)

    def test_football_workload_uses_matching_teams_and_regulars_are_featured(self):
        injury=dict(team='ATL',player='Test Player',status='Out')
        players=pd.DataFrame([box(i,'ATL',position='WR',targets=5,receptions=4,receiving_yards=50) for i in (1,2,3)])
        teams=pd.DataFrame([box(i,'ATL',targets=25,receptions=16,receiving_yards=200) for i in (1,2,3)])
        result=contributions(players,teams,[injury],NOW,'NFL')['ATL','test player']
        self.assertEqual(result['stats']['targets']['share'],.2)
        self.assertEqual(result['stats']['receiving_yards']['share'],.25)
        report=dict(players=[dict(injury,player='One Game Backup',games=1),dict(injury,**result)],
                    season=2026,sport='NFL',cutoff=NOW.isoformat(),teams=['ATL','BUF'])
        rendered=str(injury_cards(report))
        self.assertIn('Small sample',rendered)
        self.assertLess(rendered.index('Test Player'),rendered.index('One Game Backup'))
        self.assertIn('Targets',rendered)
        self.assertIn('25.0%',rendered)
        self.assertIn('unavailable for college football',str(injury_cards(None,sport='NCAAF')))

    def test_both_teams_combined_only_once_and_selection_method_respected(self):
        report=dict(teams=['NYK','BOS'],players=[INJURY],fetched_at=NOW.isoformat(),
            effects={'PPP':[dict(team='BOS',own=-4,opponent=2,absences=['A']),
                            dict(team='NYK',own=-3,opponent=1,absences=['B'])]})
        def line(market,subject,method='PPP'):
            return dict(target=dict(market_key=market,subject=subject),estimates=[dict(method=method)],probability=.73)
        matches=[line('alternate_spreads','BOS'),line('alternate_spreads','NYK'),line('alternate_totals',''),
                 line('team_totals','BOS'),line('team_totals','NYK'),line('team_totals','NYK','EPA')]
        annotate(dict(matches=matches,injury_report=report))
        self.assertEqual([m['injury_impact']['changes'][0]['delta'] for m in matches[:-1]],[-2,2,-4,-3,-1])
        self.assertNotIn('injury_impact',matches[-1])
        self.assertTrue(all(m['probability']==.73 for m in matches))
        newer=dict(report,fetched_at='2026-12-20T16:00:00Z',effects={})
        self.assertFalse(latest(newer,report)['effects'])

    def test_return_dates_use_local_nba_slate_and_direct_prop_gets_its_stat_share(self):
        info=dict(injuries=[dict(INJURY,status='Out',return_date='2026-12-21')])
        report=build_report(self.data,dict(SNAPSHOT,commence_time='2026-12-22T00:00:00Z'),info)
        self.assertTrue(report['players'][0]['return_by_game'])
        match=dict(row=dict(market_key='player_assists_alternate',subject='Test Player'),method='WHP')
        annotate(dict(matches=[match],injury_report=report))
        self.assertEqual(match['injury_impact']['share'],'16.0% of BOS assists')
        self.assertNotIn('changes',match['injury_impact'])
        self.assertIn('Return listed by game day',str(injury_cards(report,matches=[match])))
        self.data.cached.side_effect=None
        self.data.cached.return_value=None
        earlier=build_report(self.data,dict(SNAPSHOT,commence_time='2026-12-21T00:00:00Z'),info)
        self.assertFalse(earlier['players'][0]['return_by_game'])

    def test_rotation_exclusions_are_named_without_fabricating_a_change(self):
        info=dict(fetched_at=NOW.isoformat(),rotation=True,excluded=[['BOS','test player']],
                  injuries=[dict(INJURY,status='Out')])
        base=SimpleNamespace(availability=info)
        self.data.cached.side_effect=None
        self.data.cached.return_value=None
        reports=[with_report(self.data,SNAPSHOT,(base,None),method=method)[0].injury_report for method in ('PTR','ILA')]
        other=dict(reports[0],exclusions={},players=[dict(INJURY,status='Out',return_date='2026-12-25')])
        report=latest(*reports,other)
        cards=str(injury_cards(report,matches=[]))
        self.assertIn('Excluded from rotation by PTR, ILA',cards)
        self.assertIn('Reported return 2026-12-25',cards)
        self.assertFalse(report['effects'])
        self.assertNotIn('Projected score changes',cards)

    def test_injury_only_view_preserves_scan_order_and_pages_independently(self):
        from app.sections.markets.mispricing import ranking_sections, lazy_markets
        matches=[dict(index=i,injury_impact={'status':'Out'} if i%2 else None) for i in range(28)]
        def table(items,start):
            return ','.join(str(m['index']) for m in items)
        focused,top,rest=ranking_sections(dict(matches=matches),table)
        self.assertIn('Show only injury-related lines (14 of 28)',str(focused))
        self.assertEqual(top.children[1],'0,1,2')
        identity=focused.children[2].children[0].id
        self.assertEqual(lazy_markets.read(identity,1)[0],','.join(map(str,range(1,28,2))))
        self.assertEqual(len(list(ranking_sections(dict(matches=matches[:1]),table))),2)

    def test_additional_information_limits_report_to_matchup(self):
        store=Mock()
        packet=dict(fetched_at=NOW.isoformat(),reports=[dict(INJURY,reported_at=NOW.isoformat()),
                    dict(INJURY,team='LAL',player='Other Player',reported_at=NOW.isoformat())])
        store.load.return_value=(packet,None)
        game=dict(home=dict(name='Boston Celtics'),away=dict(name='Brooklyn Nets'),start=SNAPSHOT['commence_time'])
        report=for_game(self.data,store,game,NOW)
        self.assertEqual(len(report['players']),1)
        self.assertIn('Test Player Jr.',str(injury_cards(report)))
        self.assertNotIn('Other Player',str(injury_cards(report)))


if __name__=='__main__':
    main()

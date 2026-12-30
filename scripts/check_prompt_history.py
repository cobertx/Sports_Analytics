"""Market prompt links, exact threshold outcomes and historical chart integration."""
from copy import deepcopy
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import sys
from unittest import TestCase,main
from unittest.mock import patch

import pandas as pd

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from dash._utils import to_json
from dash.exceptions import PreventUpdate
from scripts.callback_fixtures import historical_choices,wire_value
from sports_analytics.historical_links import history_target,target_metric,market_metrics
from sports_analytics.prop_availability import game_reports
from sports_analytics.availability import AvailabilityStore
from app.sections.historical.matchup import sample
from app.sections.markets.prompt_history import button,fanduel_target,exchange_target,outcomes,prior_history
from app.sections.markets.market_view import market_sections
from app.sections.exchanges import kalshi_view
from app.sections.exchanges.exchange_render import render
from app.sections.historical.callbacks import ALL_TEAMS
import check_market_history as history_fixtures
import check_kalshi as kalshi_fixtures
import check_polymarket as poly_fixtures
from check_exchange_updates import apply_patch,normalized,expand_sections


def snapshot():
    return dict(sport='NFL',game_id='123',home_team='Cleveland Browns',away_team='Baltimore Ravens',
                commence_time='2026-10-25T17:00:00Z',pulled_at='2026-10-24T12:00:00Z',rows=[])


def row(**changes):
    return dict(market_key='player_reception_yds_alternate',group='Receiving',market='Receiving yards',
                subject='Jerry Jeudy',selection='Over',line=52,odds=-110,**changes)


class PromptHistoryChecks(TestCase):
    def test_fanduel_links_preserve_prompt_entity_stat_line_cutoff_and_origin(self):
        s=snapshot();r=row()
        target=history_target(button(s,r).href)
        self.assertEqual((target['sport'],target['kind'],target['name'],target['market']),
                         ('NFL','player','Jerry Jeudy','player_reception_yds_alternate'))
        self.assertEqual((target['line'],target['compare'],target['push']),(52,'gt',True))
        self.assertEqual((target['matchup_away'],target['matchup_home']),('Baltimore Ravens','Cleveland Browns'))
        self.assertEqual(target['origin'],'#nfl-game-123');self.assertEqual(target['as_of'],s['commence_time'])
        for sport in ['NBA','NFL','NCAAF']:
            spread=dict(r,market_key='alternate_spreads',subject='Home Team',selection='Home Team',line=-3.5)
            mapped=fanduel_target(dict(s,sport=sport),spread)
            self.assertEqual((mapped['name'],mapped['line'],mapped['compare']),('Home Team',3.5,'gt'))
        total=dict(r,market_key='alternate_totals',subject='Under',selection='Under',line=45)
        self.assertEqual(fanduel_target(s,total)['name'],'Cleveland Browns')
        self.assertEqual(fanduel_target(s,total)['compare'],'lt')

    def test_every_fanduel_selection_has_button_including_more_lines_and_scorer_reference(self):
        s=snapshot();s['rows']=[dict(row(),line=i+.5) for i in range(8)]
        shown=expand_sections(market_sections(s,'Receiving'))
        buttons=[c for c in history_fixtures.components(shown) if 'market-history-button' in (getattr(c,'className','') or '').split()]
        self.assertEqual(len(buttons),8)
        self.assertEqual(sorted(history_target(b.href)['line'] for b in buttons),[i+.5 for i in range(8)])
        scorer=dict(row(),market_key='player_1st_td',selection='Yes',line=None)
        target=history_target(button(s,scorer).href)
        self.assertNotIn('line',target);self.assertIn('Scorer-order history',target['note'])
        self.assertTrue(button(s,dict(row(),market_key='unmapped')).disabled)

    def test_game_quote_actions_share_a_row_below_the_selection(self):
        sportsbook=snapshot()
        sportsbook['rows']=[dict(row(),market_key='alternate_totals',group='Game',market='Total points',
                                 subject='Over',line=45.5)]
        kalshi=kalshi_fixtures.KalshiChecks()
        kalshi.setUp();self.addCleanup(kalshi.doCleanups)
        game=kalshi.service.games('NFL')['games'][0]
        exchange=dict(kalshi.service.quotes(game),game=game)
        polymarket=poly_fixtures.PolymarketChecks()
        polymarket.setUp();self.addCleanup(polymarket.doCleanups)
        poly_game=polymarket.game()
        poly_quotes=dict(polymarket.service.quotes(poly_game),game=poly_game)
        for provider,rendered in [
            ('FanDuel',market_sections(sportsbook,'Game',lazy=False)),
            ('Kalshi',kalshi_view.market_sections(exchange,'Kalshi',lazy=False)),
            ('Polymarket',kalshi_view.market_sections(poly_quotes,'Polymarket',lazy=False)),
        ]:
            with self.subTest(provider=provider):
                rows=[node for node in history_fixtures.components(rendered)
                      if 'market-outcome' in (getattr(node,'className','') or '').split()]
                self.assertTrue(rows)
                for outcome in rows:
                    description=next(child for child in outcome.children if isinstance(getattr(child,'children',None),list))
                    self.assertTrue(description.children[0])
                    tools=description.children[-1]
                    self.assertEqual(tools.className,'market-line-actions')
                    self.assertEqual([control.children for control in tools.children],['Historical Data','Market Structure'])

    def test_exact_binary_complements_and_sportsbook_pushes(self):
        history=pd.DataFrame({'value':[0,1,2,3,None]})
        for compare,expected in [('gt',['Miss','Miss','Miss','Hit',None]),('ge',['Miss','Miss','Hit','Hit',None]),
                                 ('lt',['Hit','Hit','Miss','Miss',None]),('le',['Hit','Hit','Hit','Miss',None])]:
            with self.subTest(compare=compare):
                target=dict(sport='NBA',kind='player',market='player_points',line=2,compare=compare,push=False)
                values=history.rename(columns={'value':'pts'})
                self.assertEqual(outcomes(values,'pts',target).tolist(),expected)
        target.update(compare='gt',push=True)
        self.assertEqual(outcomes(values,'pts',target).tolist(),['Miss','Miss','Push','Hit',None])
        self.assertIsNone(outcomes(values,'other',target))
        # A missing margin or total cannot silently fall back to points/fouls.
        self.assertIsNone(target_metric(dict(kind='team',sport='NBA',market='alternate_totals',line=200),['pts','pf']))
        self.assertIsNone(target_metric(dict(kind='team',sport='NBA',market='team_total',line=100),['pf']))

    def test_linked_game_and_future_dates_are_excluded_even_with_date_only_boxes(self):
        frame=pd.DataFrame(dict(event_date=pd.to_datetime(['2026-10-23T00:00:00Z','2026-10-24T00:00:00Z','2026-10-25T00:00:00Z'])))
        selected=prior_history(frame,{'as_of':'2026-10-25T00:30:00Z'}) # October 24 Eastern.
        self.assertEqual(selected.index.tolist(),[0])
        frame=pd.DataFrame(dict(event_date=pd.to_datetime(['2026-10-24T00:30:00Z','2026-10-24T18:00:00Z']),
                                available_at=pd.to_datetime(['2026-10-24T04:00:00Z','2026-10-24T21:00:00Z'])))
        self.assertEqual(prior_history(frame,{'as_of':'2026-10-24T20:00:00Z'}).index.tolist(),[0])
        self.assertTrue(prior_history(pd.DataFrame({'event_date':[pd.NaT]}), {'as_of':'2026-10-24T20:00Z'}).empty)

    def test_kalshi_sides_select_correct_raw_threshold_and_team_total_stat(self):
        f=kalshi_fixtures.KalshiChecks();f.setUp();self.addCleanup(f.doCleanups)
        g=f.service.games('NFL')['games'][0]
        s=dict(f.service.quotes(g),game=g)
        r=dict(s['rows'][0],event_ticker='KXNFLTOTAL-TEST',title='Over 40 points',line=40,strike_type='greater',market_type='binary')
        yes=history_target(button(s,r,'Kalshi','yes').href);no=history_target(button(s,r,'Kalshi','no').href)
        self.assertEqual((yes['line'],yes['compare'],yes['push']),(40,'gt',False))
        self.assertEqual(no['compare'],'le');self.assertEqual(no['market'],'alternate_totals')
        self.assertEqual({yes['name'],yes['opponent']}, {team['name'] for team in kalshi_view.matchup(g)[0]})
        self.assertEqual(no['opponent'],yes['opponent'])
        prop = dict(r,event_ticker='KXNFLPASSYDS-TEST',title='Player One: 200+ passing yards',line=199.5)
        for side in ['yes','no']:
            linked = history_target(button(s,prop,'Kalshi',side).href)
            self.assertEqual(linked['kind'],'player')
            self.assertEqual({linked['matchup_away'],linked['matchup_home']},{yes['name'],yes['opponent']})
        r.update(event_ticker='KXNFLTEAMTOTAL-TEST',yes_label='Pittsburgh over 20.5 points',line=20.5)
        target=exchange_target(s,r,'Kalshi')
        self.assertEqual((target['name'],target['market']),('Pittsburgh Steelers','team_total'))
        self.assertEqual(target_metric(target,['pf','pa']),'pf')
        for compare,inverse in [('greater_or_equal','lt'),('less','ge'),('less_or_equal','gt')]:
            r['strike_type']=compare
            self.assertEqual(exchange_target(s,r,'Kalshi','no')['compare'],inverse)

    def test_polymarket_winner_spreads_and_player_sides_use_actual_labels(self):
        f=poly_fixtures.PolymarketChecks();f.setUp();self.addCleanup(f.doCleanups)
        g=f.game();s=dict(f.service.quotes(g),game=g)
        winner=s['rows'][0];spread=s['rows'][1]
        yes,no = (history_target(button(s,spread,'Polymarket',side).href) for side in ('yes','no'))
        self.assertEqual((yes['name'],yes['opponent']), (no['opponent'],no['name']))
        self.assertEqual(yes['line'], -no['line'])
        self.assertEqual(exchange_target(s,winner,'Polymarket','yes')['name'],'Boston Celtics')
        self.assertEqual(exchange_target(s,winner,'Polymarket','no')['name'],'Detroit Pistons')
        self.assertEqual(exchange_target(s,spread,'Polymarket','yes')['line'],3.5)
        self.assertEqual(exchange_target(s,spread,'Polymarket','no')['line'],-3.5)
        player=dict(f.service.quotes(g,'Player Props'),game=g)
        r=player['rows'][0]
        over=history_target(button(player,r,'Polymarket','yes').href)
        under=history_target(button(player,r,'Polymarket','no').href)
        self.assertEqual((over['name'],over['market'],over['line'],over['compare']),('Player One','player_points',20.5,'gt'))
        self.assertEqual(under['compare'],'lt')
        self.assertEqual({under['matchup_away'],under['matchup_home']},{yes['name'],yes['opponent']})
        rendered=kalshi_view.market_sections(player,'Polymarket')
        buttons=[c for c in history_fixtures.components(rendered) if 'market-history-button' in (getattr(c,'className','') or '').split()]
        self.assertEqual(len(buttons),2)

    def test_live_patches_retain_history_links_and_only_rule_changes_rebuild(self):
        f=kalshi_fixtures.KalshiChecks();f.setUp();self.addCleanup(f.doCleanups)
        game=f.service.games('NFL')['games'][0]
        s=dict(f.service.quotes(game),game=game)
        before=render(s);updated=deepcopy(s);updated['rows'][0]['yes_ask']=.6
        after=render(updated,before[-1])
        self.assertEqual(apply_patch(before[3],after[3]),normalized(kalshi_view.market_sections(updated)))
        self.assertIn('Historical Data',to_json(after[3]));self.assertNotIn("'open'",str(normalized(after[3])))

    def test_prompt_url_validation_rejects_nonfinite_lines_bad_dates_and_external_return(self):
        href=button(snapshot(),row()).href
        for bad in [href.replace('line=52','line=nan'),href.replace('compare=gt','compare=bad'),
                    href.replace('origin=%23nfl-game-123','origin=https%3A%2F%2Fevil.example'),
                    href.replace('as_of=2026-10-25T17%3A00%3A00Z','as_of=bad')]:
            self.assertIsNone(history_target(bad))


class PromptChartChecks(TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.reports = Path(directory.name)
        self.fixture = history_fixtures.MarketHistoryChecks()
        with patch('sports_analytics.availability.ROOT', self.reports):
            self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.cb=self.fixture.callbacks
        self.dataset=dict(key='fixture',sport='NFL',season=2026,kind='player',phase='regular')
        self.href=button(snapshot(),row()).href

    def matchup(self):
        self.fixture.frame = pd.DataFrame([
            dict(sport='NBA', season=2026, season_type='regular', week=None, entity_id=team, entity_name=team,
                 team=team, opponent=other, game_id=game, pts=points, plus_minus=margin,
                 event_date=pd.Timestamp(f'2026-11-{day:02}T01:00Z'))
            for team, other, game, day, points, margin in [
                ('BOS','CHA','shared',2,120,-5), ('CHA','BOS','shared',2,125,5),
                ('BOS','NYK','b2',4,110,-30), ('CHA','TOR','c2',5,134,6),
                ('BOS','ATL','b3',6,130,2), ('CHA','PHX','c3',7,99,-32),
                ('CHA','DEN','missing',8,110,None), ('CHA','BOS','future',16,155,40)]])
        return dict(snapshot(), sport='NBA', home_team='Charlotte Hornets', away_team='Boston Celtics',
                    commence_time='2026-11-14T01:00:00Z')

    def test_both_team_logs_score_the_same_total_and_preserve_pushes(self):
        game = self.matchup()
        quote = dict(row(), market_key='alternate_totals', subject='Over', selection='Over', line=250)
        for provider in ['FanDuel','DraftKings','BetMGM']:
            href = button(game, quote, provider).href
            target = history_target(href)
            self.assertEqual((target['name'],target['opponent']), ('Charlotte Hornets','Boston Celtics'))
        data = dict(self.dataset, sport='NBA', kind='team')
        chart, cards, records, columns = self.cb['analyze'].__wrapped__(data,'CHA','game_total',3,None,href,view='opposing')
        self.assertEqual([r['game_total'] for r in records], [258,250,245])
        self.assertEqual([r['prompt_result'] for r in records], ['Hit','Push','Miss'])
        self.assertEqual(list(chart.data[0].y), [245,250,258])
        self.assertEqual(str(cards[0]).count('1/3 hits'), 2)
        self.assertIn('Head-to-head · 0/1 hits', str(cards[0]))
        self.assertIn('1 push', str(cards[0]))
        self.assertIsNone(history_target(href + '&opponent=Chicago'))
        self.assertIsNone(history_target(href.replace('Boston+Celtics','Charlotte+Hornets')))
        changed = self.cb['analyze'](data,'CHA','pts',3,None,href)
        self.assertIsNone(changed[0].layout.meta['views'])
        self.assertNotIn('matchup-history', str(changed[1]))

    def test_spread_uses_opponents_margin_and_shared_game_once(self):
        from app.sections.historical.matchup import preview
        game = self.matchup()
        quote = dict(row(), market_key='alternate_spreads', subject='Boston Celtics', selection='Boston Celtics', line=5.5)
        href = button(game,quote).href
        target = history_target(href)
        self.assertEqual((target['name'],target['opponent'],target['line']),('Boston Celtics','Charlotte Hornets',-5.5))
        data = dict(self.dataset,sport='NBA',kind='team')
        for view, margins, outcomes_ in [('opposing',[-5,-6,32],['Hit','Miss','Hit']),
                                         ('meetings',[-5],['Hit'])]:
            chart,cards,records,columns = self.cb['analyze'].__wrapped__(data,'BOS','scoring_margin',3,None,href,view=view)
            self.assertEqual(list(chart.data[0].y),margins)
            self.assertEqual([r['prompt_result'] for r in records[::-1]], outcomes_)
            self.assertIn('Head-to-head · 1/1 hits', str(cards[0]))
            self.assertEqual(chart.layout.shapes[0].y0,-5.5)
            details = chart.layout.meta['game_details']
            self.assertEqual(details['spread'], '+5.5')
            self.assertEqual(details['opposing'], view=='opposing')
            self.assertEqual([g['value'] for g in details['rows']], margins)
            self.assertEqual(details['rows'][0]['score'],[125,120] if view=='opposing' else [120,125])
        frame = market_metrics(self.fixture.frame,'NBA','team')
        first = preview(frame, target, 'scoring_margin')
        self.assertEqual([r[:3] for r in first['rows']], [
            ['Boston Celtics','Selected team +5.5','2/3'], ['Charlotte Hornets','Opponents +5.5','2/3']])
        self.assertIsNone(preview(frame[frame.team.eq('BOS')],target,'scoring_margin'))
        for line, compare, push, expected in [(-5,'gt',True,['Push','Miss','Hit']),
                (5.5,'gt',True,['Miss','Miss','Hit']), (-5,'le',False,['Hit','Hit','Miss'])]:
            prompt = dict(target,line=line,compare=compare,push=push)
            self.assertEqual(sample(frame,prompt,'scoring_margin',opposing=True).result.tolist(),expected)
        team_total = dict(target,market='team_total',line=128)
        allowed = sample(frame,team_total,'pts',opposing=True)
        self.assertEqual(allowed.pts.tolist(),[120,128,131])
        self.assertEqual(allowed.result.tolist(),['Miss','Push','Hit'])

    def test_team_spread_marks_absences_and_recomputes_each_group_over_http(self):
        from check_dashboard_efficiency import post
        game = self.matchup()
        quote = dict(row(),market_key='alternate_spreads',subject='Boston Celtics',
                     selection='Boston Celtics',line=11.5)
        values = {'dataset':dict(self.dataset,sport='NBA',kind='team'),'entity':'BOS','metric':'scoring_margin',
                  'window':3,'market-url':button(game,quote).href,'sport':'NBA',
                  'workspace-page':'historical','historical-view':'primary'}
        roster = {'guard':dict(name='Guard',points=15,played={'shared':35},missed={'b2'}),
                  'center':dict(name='Center',points=23,played={'b2':30},missed={'b3'})}
        stamp = '2026-11-04T00:30:00Z'
        packet = dict(sport='NBA',fetched_at=stamp,reports=[
            dict(team='Boston Celtics',player='Guard',status='Out',reported_at=stamp),
            dict(team='NY',player='Opposing Guard',status='Out',reported_at=stamp),
            dict(team='NY',player='Uncertain',status='Questionable',reported_at=stamp),
            dict(team='NY',player='Late Report',status='Out',reported_at='2026-11-04T01:30:00Z')])
        (self.reports/'nba.json').write_text(json.dumps(packet))
        with patch('app.sections.historical.team_availability.nba_participation',return_value=roster), \
                patch('sports_analytics.availability.AvailabilityStore.at_cutoff',return_value=(packet,None)):
            response = post(self.fixture.app,'analyze',values,'market-url.hash')['response']
            figure = response['trend']['figure']
            info = figure['layout']['meta']['teammates']
            self.assertEqual(info['player'],'Guard')
            self.assertIn('Did not play · 0/1 hits',info['summary'])
            self.assertIn('Played · 1/1 hits',info['baseline'])
            self.assertIn('1 unknown',info['note'])
            played,missed,unknown = figure['layout']['meta']['game_details']['rows']
            self.assertEqual(played['focus'],['Guard','Played · 35 min'])
            self.assertIsNone(played['report'])
            self.assertEqual(missed['focus'],['Guard','Did not play · listed out'])
            self.assertEqual(missed['report']['groups'],[['BOS',['Guard']],['NYK',['Opposing Guard']]])
            self.assertEqual(unknown['focus'],['Guard','Unknown'])
            self.assertEqual(figure['data'][0]['marker']['pattern']['shape'],['','/',''])
            self.assertIn('missed-game',str(response))
            self.assertEqual([r['participation'] for r in response['game-log']['data']],
                             ['Unknown','Did not play · listed out','Played · 35 min'])
            for mode,margin,outcome in [('played',-5,'Hit'),('missed',-30,'Miss'),('out',-30,'Miss')]:
                values['historical-absence']='BOS|guard|'+mode
                filtered = post(self.fixture.app,'analyze',values,'historical-absence.value')['response']
                records = filtered['game-log']['data']
                self.assertEqual([(r['scoring_margin'],r['prompt_result']) for r in records],[(margin,outcome)])
                self.assertIsNone(records[0]['baseline'])
                if mode=='out':
                    self.assertIn('listed out · 0/1 hits',filtered['trend']['figure']['layout']['meta']['teammates']['summary'])

    def test_same_position_out_highlights_and_filters_combo_and_minutes_over_http(self):
        from check_dashboard_efficiency import post
        dates = pd.date_range('2026-11-01T00:00Z', periods=6, freq='2D')
        players = []
        for i, day in enumerate(dates):
            for identity, name, position in [('tre','Tre Jones','G'),('josh','Josh Giddey','G'),('big','Other Center','C')]:
                if identity != 'tre' and i not in (0,4):
                    continue
                players.append(dict(sport='NBA', season=2026, season_type='regular', week=None,
                    game_id='espn:'+str(i), entity_id=identity, entity_name=name, team='CHI',
                    opponent='BRK' if i in (1,4,5) else 'DET',
                    event_date=day, position=position, pts=[4,12,3,8,4,25][i], reb=2, min=20+i))
        self.fixture.frame = pd.DataFrame(players)
        for i, status, offset in [(1,'Out',-10),(2,'Questionable',-20),(2,'Out',10),(3,'Out',-60),(4,'Out',-10)]:
            stamp = dates[i]+pd.Timedelta(minutes=offset)
            folder = self.reports / 'archive' / 'nba' / stamp.strftime('%Y-%m-%d')
            folder.mkdir(parents=True,exist_ok=True)
            packet = dict(sport='NBA',fetched_at=stamp.isoformat(),reports=[
                dict(team='Chicago Bulls', player=name, status=state, reported_at=stamp.isoformat())
                for name, state in [('Josh Giddey',status),('Other Center','Out'),('Tre Jones','Out')]])
            (folder / stamp.strftime('%H%M%S%f_123456789abc.json')).write_text(json.dumps(packet))
        game = dict(snapshot(),sport='NBA',away_team='Brooklyn Nets',home_team='Chicago Bulls',
                    commence_time='2026-11-10T23:00:00Z')
        quote = dict(row(),market_key='player_points_rebounds',subject='Tre Jones',line=10)
        values = {'dataset':dict(self.dataset,sport='NBA'),'entity':'tre','metric':'points_rebounds',
                  'window':3,'player-team':ALL_TEAMS,'market-url':button(game,quote).href,
                  'sport':'NBA','workspace-page':'historical','historical-view':'primary'}
        response = post(self.fixture.app,'analyze',values,'nav-historical.data')['response']
        figure = response['trend']['figure']
        self.assertEqual(figure['data'][-1]['x'], [2,4])
        self.assertEqual(figure['data'][-1]['y'], [14,10])
        self.assertEqual(figure['data'][-1]['text'], ['Josh Giddey']*2)
        detail = figure['layout']['meta']['game_details']
        self.assertEqual((detail['player'],detail['metric'],detail['rule']),('Tre Jones','Points + Rebounds','Over 10'))
        self.assertEqual(len(detail['rows']),6)
        row_detail = detail['rows'][1]
        self.assertEqual((row_detail['value'],row_detail['result'],row_detail['h2h']), (14,'Hit',True))
        self.assertEqual(dict(row_detail['facts']),dict(MIN=21,PTS=12,REB=2))
        self.assertEqual(row_detail['report']['groups'],[['Same position',['Josh Giddey']]])
        self.assertIsNone(detail['rows'][0]['report'])
        self.assertTrue(detail['rows'][-1]['outside'])
        self.assertNotIn('report',detail['rows'][-1])
        self.assertIn('BKN vs CHI · 1/2 hits · 10.0 average',figure['layout']['meta']['range_status'])
        bands = [shape for shape in figure['layout']['shapes'] if shape['type']=='rect']
        self.assertEqual([round(s['x0']+.47) for s in bands],[2,5])
        for bar in figure['data'][:2]:
            self.assertIn('Head-to-head',bar['customdata'][1][1])
            self.assertNotIn('Head-to-head',bar['customdata'][5][1])
            self.assertEqual(bar['customdata'][1][2:],[14,'Hit'])
        self.assertEqual(len(response['game-log']['data']),5)
        self.assertIn('4/5',figure['layout']['meta']['teammates']['note'])
        self.assertEqual(response['game-log']['data'][-1]['teammates_out'],'Unknown')
        values['historical-absence']='Josh Giddey'
        filtered = post(self.fixture.app,'analyze',values,'historical-absence.value')['response']
        records = filtered['game-log']['data']
        self.assertEqual([r['points_rebounds'] for r in records],[10,14])
        self.assertEqual([r['prompt_result'] for r in records],['Push','Hit'])
        self.assertEqual([r['same_matchup'] for r in records],['','H2H'])
        shown = filtered['trend']['figure']['layout']['meta']['game_details']['rows']
        self.assertEqual([(g['value'],g['result']) for g in shown],[(14,'Hit'),(10,'Push')])
        self.assertNotIn('h2h',shown[-1])
        self.assertIn('BKN vs CHI · 1/1 hits',filtered['trend']['figure']['layout']['meta']['range_status'])
        self.assertEqual([r['min'] for r in records],[23,21])
        self.assertEqual(records[0]['event_date'],'2026-11-06')
        self.assertIn('1/2 hits · 12.0 average · 22.0 min',filtered['trend']['figure']['layout']['meta']['teammates']['summary'])
        self.assertIn('Josh Giddey also played · 0/2 hits',filtered['trend']['figure']['layout']['meta']['teammates']['baseline'])
        self.assertTrue(all(r['baseline'] is None for r in records))
        self.assertNotEqual(figure['layout']['uirevision'],filtered['trend']['figure']['layout']['uirevision'])
        # A different prop cannot keep the previous player's sample.
        values['historical-absence']='Unrelated Player'
        cleared = post(self.fixture.app,'analyze',values,'historical-absence.value')['response']
        self.assertEqual(cleared['game-log']['data'],response['game-log']['data'])
        self.assertIsNone(cleared['trend']['figure']['layout']['meta']['teammates']['active'])

    def test_nfl_requires_same_club_position_and_pregame_evidence(self):
        frame = self.fixture.frame
        first = frame[frame.entity_id.eq('j')].iloc[:1]
        roster = pd.concat([frame,first.assign(entity_name='Receiver',entity_id='one'),
                            first.assign(entity_name='Back',entity_id='two',position='RB'),
                            first.assign(entity_name='Traded',entity_id='three',team='BAL')])
        history = frame[frame.entity_id.eq('j')]
        before = '2026-09-07T22:00:00Z'
        packet = dict(sport='NFL',fetched_at=before,reports=[
            dict(team='Cleveland Browns',player=name,status='Out',reported_at=before)
            for name in ('Receiver','Back','Traded')])
        (self.reports/'nfl.json').write_text(json.dumps(packet))
        reports,_ = game_reports(roster,history,'NFL',AvailabilityStore(self.reports))
        self.assertEqual(reports['1'].out, ('Receiver',))
        self.assertFalse(reports['2'].retrieved)

    def test_pregame_status_matches_the_linked_report_without_future_news(self):
        from app.sections.historical.teammates import teammate_history
        history = self.fixture.frame[self.fixture.frame.entity_id.eq('j')]
        roster = pd.concat([history,history.iloc[:1].assign(entity_name='Slot Receiver',entity_id='slot')])
        for day, hour, status in [(7,23,'Out'), (8,5,'Active'), (24,23,'Out'), (25,18,'Active')]:
            stamp = f'2026-09-{day:02}T{hour:02}:00:00Z'
            folder = self.reports / 'archive' / 'nfl' / stamp[:10]
            folder.mkdir(parents=True, exist_ok=True)
            (folder / f'{hour:02}0000000000_123456789abc.json').write_text(json.dumps(dict(
                sport='NFL', fetched_at=stamp, reports=[dict(team='Cleveland Browns', player='Slot Receiver',
                                                            reported_at=stamp, status=status)])))
        target = dict(history_target(self.href),as_of='2026-09-25T17:00:00Z')
        eligible = prior_history(history,target)
        store = AvailabilityStore(self.reports, now=lambda:pd.Timestamp('2026-09-26T12:00:00Z'))
        reports, meta, subset = teammate_history(roster,eligible,'receiving_yards',target,store,'Slot Receiver')
        self.assertEqual(reports['1'].out, ('Slot Receiver',))
        self.assertEqual(subset.game_id.tolist(),['1'])
        self.assertIn('Latest report for this matchup lists Slot Receiver out',meta['note'])

    def test_college_team_filter_retains_final_opponent_points(self):
        from sports_analytics.data import Query,load_ncaaf
        from unittest.mock import Mock
        client = Mock()
        client.json.side_effect = [
            [dict(id=123,completed=True,homeTeam='Michigan',awayTeam='Iowa',week=6,
                  startDate='2026-10-05T19:00Z',homePoints=35,awayPoints=14)],
            [dict(id=123,teams=[dict(team='Michigan',teamId=1,points=35,stats=[]),
                                dict(team='Iowa',teamId=2,points=14,stats=[])])]]
        with patch.dict('os.environ',CFBD_API_KEY='offline'):
            frame = load_ncaaf(Query('NCAAF',2026,'team',team='Michigan'),client)
        self.assertEqual(frame.entity_name.tolist(),['Michigan'])
        stats = market_metrics(frame,'NCAAF','team')
        self.assertEqual((stats.game_total.iloc[0],stats.scoring_margin.iloc[0]),(49,21))

    def test_head_to_head_requires_both_clubs_and_preserves_unlinked_history(self):
        frame=self.fixture.frame
        frame.loc[frame.game_id.eq('1'),'team']='DEN'
        frame.loc[frame.game_id.eq('2'),'opponent']='PIT'
        frame.loc[frame.game_id.eq('3'),'matchup']='BAL @ CLE'
        def analyze(href):
            return self.cb['analyze'](self.dataset,'j','receiving_yards',3,ALL_TEAMS,href)
        figure,_,rows,_=analyze(self.href)
        self.assertEqual([r['same_matchup'] for r in reversed(rows)],['H2H','','','H2H','H2H','H2H','H2H'])
        self.assertIn('BAL vs CLE · 4/5 hits',figure.layout.meta['range_status'])
        previous=button(dict(snapshot(),away_team=None),row()).href
        legacy,_,original,_=analyze(previous)
        self.assertNotIn('same_matchup',original[0])
        self.assertEqual(original,[{k:v for k,v in r.items() if k!='same_matchup'} for r in rows])
        self.assertEqual(len(legacy.layout.shapes),1)
        no_games=button(dict(snapshot(),away_team='Buffalo Bills'),row()).href
        other,_,records,_=analyze(no_games)
        self.assertIn('No prior meetings',other.layout.meta['range_status'])
        self.assertFalse(any(r['same_matchup'] for r in records))

    def test_button_to_chart_hit_rate_line_colors_table_and_return_route(self):
        dataset=self.dataset;cb=self.cb
        _,entity,_,metric=historical_choices(cb,dataset,ALL_TEAMS,route=self.href)
        figure,cards,records,columns=cb['analyze'](dataset,entity,metric,3,ALL_TEAMS,self.href)
        self.assertEqual(metric,'receiving_yards')
        self.assertEqual(len(records),7)
        self.assertEqual({result:sum(r['prompt_result']==result for r in records) for result in ['Hit','Miss','Push']},dict(Hit=4,Miss=2,Push=1))
        self.assertEqual(figure.layout.shapes[0].y0,52)
        self.assertLess(figure.layout.yaxis.range[0],52);self.assertGreater(figure.layout.yaxis.range[1],52)
        self.assertIn('4/7 historical hits',str(figure.layout.annotations))
        self.assertEqual(list(figure.data[0].marker.color),['#e77c85','#e77c85','#a6b2c5',*['#57dbc4']*4])
        self.assertIn('PROMPT HIT RATE',str(cards));self.assertNotIn('Back to market',str(cards))
        self.assertEqual(columns[-1]['id'],'prompt_result')
        details = figure.layout.meta['game_details']
        self.assertEqual(details['metric'],'Receiving yards')
        self.assertEqual(details['rows'][0]['date'],'Sep 01, 2026 · Week 1')
        self.assertEqual(details['rows'][0]['facts'],[('Catches',4),('Rec TD',0)])
        self.assertEqual(details['rows'][2]['result'],'Push')
        self.assertEqual(details['rows'][2]['averages'],[('3',51.0)])
        normal=cb['analyze'](dataset,entity,metric,3,ALL_TEAMS)
        self.assertNotIn('game_details',normal[0].layout.meta)
        self.assertFalse(normal[0].layout.shapes);self.assertEqual(len(normal[1]),3)
        self.assertNotIn('prompt_result',normal[2][0])

    def test_market_return_link_is_above_selection_fields_and_works_without_a_dataset(self):
        from check_dashboard_efficiency import post
        layout=list(history_fixtures.components(self.fixture.app.layout))
        ids=[getattr(node,'id',None) for node in layout]
        for field in ('player-team','entity','metric-group','metric','window'):
            self.assertLess(ids.index('historical-market-return'),ids.index(field))
        def route(location):
            values={'market-url':location,'workspace-page':'historical','sport':'NFL'}
            return post(self.fixture.app,'historical_market_return',values,'nav-historical.data')['response']
        link=route(self.href)['historical-market-return']['children']['props']
        self.assertEqual((link['children'],link['href']),('Back to market','#nfl-game-123'))
        self.assertIsNone(route('#historical-player')['historical-market-return']['children'])

    def test_same_entity_new_line_updates_via_actual_dash_http_callback(self):
        meta_key,meta=next((key,m) for key,m in self.fixture.app.callback_map.items() if m.get('callback') and m['callback'].__wrapped__.__name__=='analyze')
        for line,expected in [(52,4),(54.5,2)]:
            r=dict(row(),line=line);href=button(snapshot(),r).href
            values={'dataset':self.dataset,'entity':'j','metric':'receiving_yards','window':3,'player-team':ALL_TEAMS,'market-url':href,'workspace-page':'historical'}
            with self.fixture.app.server.test_client() as client:
                response=client.post('/_dash-update-component',json=dict(output=meta_key,
                    outputs=[dict(id=o.component_id,property=o.component_property) for o in meta['output']],
                    inputs=[dict(**item,value=wire_value(item,values)) for item in meta['inputs']],
                    state=[dict(**item,value=wire_value(item,values)) for item in meta['state']],changedPropIds=['market-url.hash']))
            self.assertEqual(response.status_code,200,response.get_data(as_text=True))
            figure=response.get_json()['response']['trend']['figure']
            self.assertEqual(figure['layout']['shapes'][0]['y0'],line)
            self.assertIn(f'{expected}/7 historical hits',str(figure['layout']['annotations']))

    def test_future_and_current_game_not_counted_wrong_entity_or_stat_clear_overlay(self):
        self.fixture.frame=pd.concat([self.fixture.frame,self.fixture.frame.assign(event_date=pd.Timestamp('2026-10-25T00:00:00Z'))],ignore_index=True)
        chart=self.cb['analyze'](self.dataset,'j','receiving_yards',3,ALL_TEAMS,self.href)
        self.assertEqual(len(chart[2]),7)
        traces=chart[0].data
        self.assertEqual(len(traces[0].y),14)
        self.assertEqual([trace.name for trace in traces[1:]],['3-game average','5-game average','7-game average'])
        for trace,span in zip(traces[1:],(3,5,7)):
            self.assertTrue(pd.isna(trace.y[:span-1]).all())
            self.assertEqual(trace.y[span-1],sum(traces[0].y[:span])/span)
            self.assertEqual(trace.y[-1],sum(traces[0].y[-span:])/span)
        self.assertIn('8/14 historical hits',str(chart[0].layout.annotations))
        self.assertIn('4 hits / 7 pre-game appearances',str(chart[1]))
        changed=self.cb['analyze'](self.dataset,'a','receiving_yards',3,ALL_TEAMS,self.href)
        self.assertFalse(changed[0].layout.shapes)
        changed=self.cb['analyze'](self.dataset,'j','receptions',3,ALL_TEAMS,self.href)
        self.assertFalse(changed[0].layout.shapes)

    def test_game_spread_and_total_buttons_chart_actual_margins_and_combined_scores(self):
        self.fixture.frame=pd.DataFrame(dict(sport='NFL',entity_id='CLE',entity_name='Cleveland Browns',team='CLE',opponent='BAL',
            season=2026,season_type='regular',week=[1,2,3,4],game_id=['1','2','3','4'],
            event_date=pd.date_range('2026-09-01',periods=4,freq='7D',tz='UTC'),pf=[20,27,24,10],pa=[17,20,24,13]))
        dataset=dict(self.dataset,kind='team')
        for key,selection,line,metric,hits in [('alternate_spreads','Cleveland Browns',-3,'scoring_margin',1),
                                               ('alternate_totals','Under',44,'game_total',2)]:
            r=dict(row(),market_key=key,subject='Cleveland Browns',selection=selection,line=line)
            href=button(snapshot(),r).href
            _,entity,_,selected=historical_choices(self.cb,dataset,ALL_TEAMS,route=href)
            self.assertEqual(selected,metric)
            figure,_,records,_=self.cb['analyze'](dataset,entity,selected,3,ALL_TEAMS,href)
            self.assertEqual(sum(r['prompt_result']=='Hit' for r in records),hits)
            self.assertEqual(figure.layout.shapes[0].y0,3 if key=='alternate_spreads' else 44)

    def test_nba_combination_counts_exclude_missing_components(self):
        self.fixture.frame=pd.DataFrame(dict(sport='NBA',entity_id='p',entity_name='Player One',team='BOS',opponent='DET',
            season=2026,season_type='regular',week=None,game_id=['1','2','3'],
            event_date=pd.date_range('2026-10-01',periods=3,freq='2D',tz='UTC'),pts=[30,20,None],reb=[5,8,9],ast=[4,6,7]))
        dataset=dict(self.dataset,sport='NBA')
        s=dict(snapshot(),sport='NBA',home_team='Boston Celtics',away_team='Detroit Pistons')
        r=dict(row(),subject='Player One',market_key='player_points_rebounds_assists_alternate',line=35.5)
        href=button(s,r).href
        figure,_,records,_=self.cb['analyze'](dataset,'p','points_rebounds_assists',3,ALL_TEAMS,href)
        self.assertEqual(len(records),2);self.assertEqual(sum(r['prompt_result']=='Hit' for r in records),1)
        self.assertIn('1/2 historical hits',str(figure.layout.annotations))

    def test_player_card_uses_only_a_matched_team_box_for_the_final_score(self):
        from app.sections.historical.game_details import saved_scores
        from sports_analytics.service import DataService
        players = pd.DataFrame(dict(game_id=['1','2','3','4'],team='GSW',opponent='PHX',
                                    pts=[10,0,30,25],plus_minus=[10,-7,19,3]))
        teams = pd.DataFrame(dict(game_id=['1','2','3','4','4'],team='GSW',
                                  opponent=['PHX','BOS','PHX','PHX','PHX'],
                                  pts=[101,108,120,99,90],plus_minus=[-5,8,None,2,-7]))
        data = dict(sport='NBA',kind='player',season=2026,phase='regular')
        def cached(dataset):
            self.assertEqual(dataset['kind'],'team')
            return market_metrics(teams,'NBA','team')
        scores = saved_scores(DataService(self.reports/'empty.sqlite3'),data,players,cached)
        self.assertEqual(scores[('1','GSW','PHX')],[101,106])
        for game in ('2','3','4'):
            self.assertIsNone(scores.get((game,'GSW','PHX')))

    def test_kalshi_card_preserves_equality_and_a_recorded_zero(self):
        frame = self.fixture.frame
        frame.loc[frame.game_id.eq('0'),'receiving_yards'] = 0
        for compare, outcome in [('ge','Hit'), ('gt','Miss'), ('le','Hit'), ('lt','Miss')]:
            route = self.href.replace('compare=gt','compare='+compare).replace('push=1','push=0')
            chart,_,_,_=self.cb['analyze'](self.dataset,'j','receiving_yards',3,ALL_TEAMS,route)
            detail = chart.layout.meta['game_details']
            self.assertEqual(detail['rows'][0]['value'],0)
            self.assertEqual(detail['rows'][2]['result'],outcome)
            self.assertEqual(detail['rule'],dict(ge='≥ 52',gt='Over 52',le='≤ 52',lt='Under 52')[compare])

    def test_all_combo_charts_stack_components_keep_colors_and_score_the_total(self):
        self.fixture.frame=pd.DataFrame(dict(sport='NBA',entity_id='p',entity_name='Player One',team='BOS',opponent='DET',
            season=2026,season_type='regular',week=None,game_id=['1','2','3'],
            event_date=pd.date_range('2026-10-01',periods=3,freq='2D',tz='UTC'),pts=[30,20,None],reb=[5,8,None],ast=[4,6,7]))
        dataset=dict(self.dataset,sport='NBA')
        for metric,fields,total,line in [
            ('points_assists',['pts','ast'],[34,26],30),
            ('points_rebounds',['pts','reb'],[35,28],30),
            ('rebounds_assists',['reb','ast'],[9,14],10),
            ('points_rebounds_assists',['pts','reb','ast'],[39,34],35.5),
        ]:
            s=dict(snapshot(),sport='NBA',home_team='Boston Celtics',away_team='Detroit Pistons')
            r=dict(row(),subject='Player One',market_key='player_'+metric+'_alternate',line=line)
            href=button(s,r).href
            figure,cards,records,columns=self.cb['analyze'](dataset,'p',metric,3,ALL_TEAMS,href)
            bars=[trace for trace in figure.data if trace.type=='bar']
            self.assertEqual(figure.layout.barmode,'stack')
            self.assertEqual(len(bars),len(fields))
            self.assertEqual([sum(trace.y[i] for trace in bars) for i in range(2)],total)
            self.assertEqual(len({trace.marker.color for trace in bars}),len(fields))
            self.assertEqual(sum(record['prompt_result']=='Hit' for record in records),1)
            self.assertIn('1/2 historical hits (50.0%)',str(figure.layout.annotations))
            self.assertIn('PROMPT HIT RATE',str(cards))
            self.assertTrue(set(fields)<={column['id'] for column in columns})
            self.assertTrue(all('Combined total' in trace.hovertemplate for trace in bars))
            self.assertEqual(figure.layout.shapes[0].y0,line)
            self.assertIn('/',bars[0].marker.pattern.shape)

    def test_url_renders_linked_chart_without_waiting_for_stale_dropdowns(self):
        with patch('app.sections.historical.callbacks.ctx',SimpleNamespace(triggered_id='market-url')):
            figure,cards,records,_=self.cb['analyze'](self.dataset,'a','receptions',3,'DEN',self.href,'historical')
        self.assertEqual(len(records),7)
        self.assertTrue(all(record['receiving_yards']<100 for record in records))
        self.assertEqual(figure.layout.shapes[0].y0,52)
        self.assertIn('4/7 historical hits',str(figure.layout.annotations))
        self.assertIn('PROMPT HIT RATE',str(cards))
        self.assertEqual(historical_choices(self.cb,self.dataset,'DEN','a',route=self.href)[1],'j')

    def test_college_team_alias_and_paired_game_history_are_selected(self):
        self.fixture.frame=pd.DataFrame([dict(sport='NCAAF',entity_id=name,entity_name=name,team=name,opponent=opponent,
            season=2026,season_type='regular',week=i+1,game_id=str(i),event_date=pd.Timestamp(f'2026-09-{i+1:02}',tz='UTC'),points=score)
            for i,(home,away) in enumerate([(21,17),(31,29)])
            for name,opponent,score in [('Michigan','Alabama',home),('Alabama','Michigan',away)]])
        s=dict(snapshot(),sport='NCAAF',home_team='Michigan Wolverines',away_team='Alabama Crimson Tide')
        r=dict(row(),market_key='alternate_totals',subject='Over',selection='Over',line=50)
        href=button(s,r).href;dataset=dict(self.dataset,sport='NCAAF',kind='team')
        entity=historical_choices(self.cb,dataset,ALL_TEAMS,route=href)[1]
        self.assertEqual(entity,'Michigan')
        figure,_,records,_=self.cb['analyze'](dataset,entity,'game_total',3,ALL_TEAMS,href)
        self.assertEqual(len(records),2);self.assertIn('1/2 historical hits',str(figure.layout.annotations))

    def test_market_navigation_does_not_rebuild_hidden_history_charts(self):
        self.fixture.service.read.reset_mock()
        for href,page in [(self.href,'market'),('#nfl-kalshi-market','historical'),('#nfl-game-123','market')]:
            with self.assertRaises(PreventUpdate):self.cb['analyze'](self.dataset,'j','receiving_yards',3,ALL_TEAMS,href,page)
        self.fixture.service.read.assert_not_called()


if __name__=='__main__':main()

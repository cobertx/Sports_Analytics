"""Player charts reuse fitted probabilities, with no model fitting or HTTP."""
from pathlib import Path
from statistics import NormalDist
from types import SimpleNamespace
import sys
import json
from unittest import TestCase,main
from unittest.mock import patch

import numpy as np

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from dash import dcc
from app.components.presentation import PALETTE, PROBABILITY_FILLS, SPORTSBOOK_PROBABILITY_COLOR
from models.Player_Stats.Weighted_Historical_Performance.core import WHPForecast
from models.Player_Stats.Usage_Opportunity.distributions import UsageOpportunityForecast
from models.Player_Stats.Opponent_Adjusted_Matchup.distributions import MatchupForecast
from models.Player_Stats.Pace_Game_Environment.distributions import PaceForecast
from app.sections.markets.player_distribution import distribution
from app.sections.markets.market_view import market_sections
from scripts.check_mispricing import components
from scripts import check_mispricing as mispricing_fixtures


class PlayerDistributionChecks(TestCase):
    def test_simulated_methods_preserve_each_integer_mass_gaps_and_cdf(self):
        for kind in [UsageOpportunityForecast,MatchupForecast,PaceForecast]:
            fitted=kind.from_samples([5,7,7,8])
            result=distribution(fitted)
            self.assertEqual(result['x'],list(range(9)))
            self.assertEqual(result['mass'],[0,0,0,0,0,.25,0,.5,.25])
            self.assertEqual(result['cumulative'],[0,0,0,0,0,.25,.25,.75,1])
            self.assertAlmostEqual(sum(result['mass']),1)
            for value,mass,cumulative in zip(result['x'],result['mass'],result['cumulative']):
                under=fitted.market(value,'Under')
                self.assertAlmostEqual(mass,under.push)
                self.assertAlmostEqual(cumulative,under.win+under.push)

    def test_normal_distribution_is_predictive_not_a_histogram_of_training_samples(self):
        for nonnegative in [True,False]:
            fitted=WHPForecast(6,4,'normal',nonnegative,[100,200],[.5,.5])
            result=distribution(fitted)
            normal=NormalDist(6,2)
            for x,p,cdf in zip(result['x'],result['mass'],result['cumulative']):
                expected=normal.cdf(x+.5)
                before=0 if nonnegative and x==0 else normal.cdf(x-.5)
                self.assertAlmostEqual(cdf,expected,places=13)
                self.assertAlmostEqual(p,expected-before,places=13)
            self.assertAlmostEqual(sum(result['mass'])+result['below']+result['above'],1)
            self.assertTrue(np.all(np.diff(result['cumulative'])>=-1e-15))
            self.assertEqual(result['x'][0]>=0,nonnegative)

    def test_count_and_weighted_empirical_forecasts_match_actual_settlement(self):
        for fitted in [WHPForecast(4,4,'count',True,[],[]),WHPForecast(4,10,'count',True,[],[]),
                       WHPForecast(4,4,'empirical',True,[2,5,2],[.2,.3,.5])]:
            result=distribution(fitted)
            for x,p,cdf in zip(result['x'],result['mass'],result['cumulative']):
                under=fitted.market(x,'Under')
                self.assertAlmostEqual(p,under.push,places=12)
                self.assertAlmostEqual(cdf,under.win+under.push,places=12)
            self.assertAlmostEqual(sum(result['mass'])+result['below']+result['above'],1)

    def test_signed_yards_deterministic_outcomes_and_far_quotes_keep_real_mass(self):
        signed=distribution(UsageOpportunityForecast.from_samples([-3,0,0,2]),[7.5])
        self.assertEqual(signed['x'],list(range(-3,9)))
        self.assertEqual(signed['mass'][0],.25)
        self.assertEqual(signed['cumulative'][-1],1)
        point=distribution(PaceForecast.from_samples([0,0,0]))
        self.assertEqual(point['x'],[0]);self.assertEqual(point['mass'],[1])
        bounded=distribution(PaceForecast.from_samples([5,5]),[1e15])
        self.assertEqual(bounded['x'][-1],5)

    def test_each_header_selects_its_ladder_without_mounting_eager_charts(self):
        rows=[dict(market_key='player_points_alternate',subject=player,group='Points',market='Alt Points',
            selection='Over',line=6.5,odds=-110) for player in ['Player A','Player B']]
        snapshot=dict(sport='NBA',game_id='123',pulled_at='2026-10-29T12:00:00Z',rows=rows)
        for method,kind in [('WHP',None),('UO',UsageOpportunityForecast),('OAM',MatchupForecast),('PGE',PaceForecast)]:
            fitted=kind.from_samples([5,7,7,8]) if kind else WHPForecast(6,4,'normal',True,[],[])
            forecast=SimpleNamespace(forecasts={(row['subject'],'player_points'):fitted for row in rows},
                                     selection=lambda row:fitted.market(row['line'],row['selection']))
            with patch('requests.sessions.Session.request',side_effect=AssertionError('No HTTP')):
                content=market_sections(snapshot,'Points',forecast,method=method)
            nodes=list(components(content))
            self.assertFalse(any(isinstance(node,dcc.Store) for node in nodes))
            self.assertFalse(any(isinstance(node,dcc.Graph) for node in nodes))
            headers=[json.loads(getattr(node,'data-prop-chart')) for node in nodes
                     if node.__class__.__name__=='Summary' and getattr(node,'data-prop-chart',None)]
            self.assertEqual({action['key'][2] for action in headers},{'player a','player b'})
            from app.sections.markets.prop_probability import _views
            for action in headers:
                result=_views[action['view']](action['key'],action)
                graph=next(node.figure for node in components(result) if isinstance(node,dcc.Graph))
                self.assertTrue(any(trace.name==method+' calculated distribution' for trace in graph.data))
                self.assertTrue(any(trace.name=='FanDuel implied' for trace in graph.data))
        unavailable=market_sections(snapshot,'Points',None,method='WHP',loading=True)
        self.assertFalse(any(isinstance(node,dcc.Store) for node in components(unavailable)))

    def test_selected_mispricing_method_reaches_market_header_charts(self):
        fixture=mispricing_fixtures.MispricingChecks();fixture.setUp();self.addCleanup(fixture.doCleanups)
        for method,kind in [('WHP',None),('UO',UsageOpportunityForecast),('OAM',MatchupForecast),('PGE',PaceForecast)]:
            fitted=kind.from_samples([5,7,7,8]) if kind else WHPForecast(6,4,'normal',True,[],[])
            fitted.diagnostics['last_game_date']='2026-10-20'
            fitted_rows={(row['subject'],row['market_key'].removesuffix('_alternate')):fitted
                         for row in fixture.saved['rows'] if row['market_key'].startswith('player_')}
            fixture.player_services[method].forecast.return_value=SimpleNamespace(
                forecasts=fitted_rows,selection=lambda row:fitted.market(row['line'],row['selection']))
            shown,_=fixture.cb['show_saved_markets']('Passing',fixture.saved['pulled_at'],'#nfl-game-123',None,'PPP',method,None)
            headers=[json.loads(getattr(node,'data-prop-chart')) for node in components(shown)
                     if node.__class__.__name__=='Summary' and getattr(node,'data-prop-chart',None)]
            self.assertTrue(headers)
            self.assertFalse(any(isinstance(node,dcc.Graph) for node in components(shown)))
            from app.sections.markets.prop_probability import _views
            for action in headers:
                result=_views[action['view']](action['key'],action)
                graph=next(node.figure for node in components(result) if isinstance(node,dcc.Graph))
                trace=next(trace for trace in graph.data if trace.name==method+' calculated distribution')
                value=trace.y[list(trace.x).index(6.5)]
                self.assertAlmostEqual(value,fitted.market(6.5,'Over' if action['key'][4]=='gt' else 'Under').win)
            fixture.player_services[method].forecast.assert_called_once()

    def test_nba_combo_markets_and_fanduel_edge_chart(self):
        from check_dashboard_efficiency import post

        fixture=mispricing_fixtures.MispricingChecks();fixture.setUp();self.addCleanup(fixture.doCleanups)
        combo_keys=['player_points_rebounds_assists','player_rebounds_assists','player_points_assists','player_points_rebounds']
        rows=[dict(market_key=market+'_alternate',subject=player,group='Combos',market='Alt combo',
                   selection='Over',line=29.5,odds=-150) for player in ['Zoe Player','Alex Player'] for market in combo_keys]
        sample=next(row for row in rows if row['subject']=='Alex Player' and row['market_key']=='player_points_rebounds_alternate')
        rows.extend(dict(sample,line=line,odds=odds) for line,odds in [(28.5,100),(31,-400),(31.5,None),(32.5,400)])
        rows.append(dict(sample,selection='Under',line=34.5,odds=100))
        fixture.saved.update(sport='NBA',rows=rows)
        fitted=UsageOpportunityForecast.from_samples([29,31,31,33])
        fitted.diagnostics['last_game_date']='2026-10-20'
        fixture.player_services['WHP'].forecast.return_value=SimpleNamespace(
            forecasts={(row['subject'],row['market_key'].removesuffix('_alternate')):fitted for row in rows},
            selection=lambda row:fitted.market(row['line'],row['selection']))

        client=fixture.app.server.test_client()
        selected=fixture.saved['pulled_at'];location='#nba-game-123'
        values={'market-category':'Combos','market-url':location,'market-snapshot':selected,'sport':'NBA',
                'market-forecast-method':'PPP','player-forecast-method':'WHP','workspace-page':'market'}
        reply=post(fixture.app,'show_saved_markets',values,'market-category.value',client=client)['response']
        history=reply['market-forecast-history']['data']
        if history['pending']:
            fixture.app._page_tasks.queue.tasks.join()
            values['market-forecast-history']=history
            reply=post(fixture.app,'show_saved_markets',values,'market-model-poll.n_intervals',client=client)['response']
        groups=[node['props']['children'] for node in reply['saved-market-sections']['children']
                if node and node['props'].get('className')=='market-combo-group']
        self.assertEqual([group[0]['props']['children'] for group in groups],
                         ['Points + Rebounds','Points + Assists','Rebounds + Assists','Points + Rebounds + Assists'])
        actions=[]
        for group in groups:
            headers=[json.loads(section['props']['children'][0]['props']['data-prop-chart']) for section in group[1:]]
            self.assertEqual([header['key'][2] for header in headers],['alex player','zoe player'])
            actions.append(headers[0])
        self.assertEqual([header['key'][1] for header in actions],list(reversed(combo_keys)))
        self.assertNotIn('"type": "Graph"',json.dumps(reply))

        values['market-forecast-history']=reply['market-forecast-history']['data']
        values['market-prop-request.data-selection']=dict(actions[0],click=1)
        result=post(fixture.app,'market_prop_probabilities',values,'market-prop-request.data-model-revision',client=client)
        chart=result['response']['market-prop-result']['children']['props']['children']
        figure=next(node['props']['figure'] for node in chart if node and node['type']=='Graph')
        traces=figure['data']
        self.assertEqual(figure['layout']['hovermode'],'x unified')
        self.assertEqual(figure['layout']['yaxis']['range'],[0,1])
        curve=next(trace for trace in traces if trace['name']=='WHP calculated distribution')
        self.assertEqual(curve['line']['color'],PALETTE['accent'])
        self.assertEqual((curve['fill'],curve['fillcolor']),('tozeroy',PROBABILITY_FILLS['forecast']))
        price=next(trace for trace in traces if trace['name']=='FanDuel implied')
        self.assertEqual(price['mode'],'lines+markers')
        self.assertEqual((price['line']['color'],price['fillcolor']),
                         (SPORTSBOOK_PROBABILITY_COLOR,PROBABILITY_FILLS['sportsbook']))
        self.assertEqual(price['x'],[28.5,29.5,31,31.5,32.5])
        self.assertEqual(price['y'],[.5,.6,.8,None,.2])
        self.assertEqual(price['customdata'][1],'Odds -150')
        band=next(trace for trace in traces if trace.get('fill')=='toself')
        self.assertEqual(band['fillcolor'],PROBABILITY_FILLS['edge'])
        crossing=29.5+(31-29.5)*.15/(.15+.3)
        self.assertEqual(band['x'],[28.5,29.5,29.5,28.5,None,29.5,crossing,crossing,29.5,None])
        markers=next(trace for trace in traces if trace['name']=='WHP positive edge' and trace['mode']=='markers')
        self.assertEqual(markers['x'],[28.5,29.5,32.5])
        self.assertEqual(markers['y'],[1,.75,.25])
        self.assertEqual(markers['marker']['color'],PALETTE['warning'])
        self.assertEqual([round(edge,2) for edge in markers['customdata']],[50,15,5])
        self.assertIn('WHP edge vs FanDuel +50.00 pp',json.dumps(chart))
        model=next(trace for trace in traces if trace['name']=='WHP forecast')
        self.assertEqual(model['y'][model['x'].index(31)],.5)
        fixture.player_services['WHP'].forecast.assert_called_once()

    def test_selected_player_chart_uses_new_model_when_the_quote_view_finishes(self):
        from app.sections.markets.prop_probability import sportsbook_line
        fixture=mispricing_fixtures.MispricingChecks();fixture.setUp();self.addCleanup(fixture.doCleanups)
        category='Passing';location='#nfl-game-123';selected=fixture.saved['pulled_at']
        row=next(row for row in fixture.saved['rows'] if row['group']==category and sportsbook_line(row))
        key=sportsbook_line(row)
        fitted=UsageOpportunityForecast.from_samples([55,66,78])
        fixture.player_services['WHP'].forecast.return_value=SimpleNamespace(
            forecasts={(row['subject'],key[1]):fitted},
            selection=lambda row:fitted.market(row['line'],row['selection']))
        click=dict(key=key,click=1,context=[location,selected,category])
        callback=fixture.cb['market_prop_probabilities']
        pending=callback(click,None,location,selected,category,'WHP','market')
        self.assertIn('Calculating the selected forecast',str(pending))
        self.assertIn('FanDuel implied',str(pending))
        _,history=fixture.cb['show_saved_markets'](category,selected,location,None,'PPP','WHP',None)
        completed=callback(click,history,location,selected,category,'WHP','market')
        self.assertIn('WHP calculated distribution',str(completed))
        self.assertIn('FanDuel implied',str(completed))
        self.assertIsNone(callback(click,history,location,selected,'Game','WHP','market'))


if __name__=='__main__':main()

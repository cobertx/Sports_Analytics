"""Offline provider matching, activity accounting, cache and dialog regressions."""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sys
import tempfile
from threading import Barrier, Event
from types import SimpleNamespace
from unittest import TestCase, main
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts.check_market_summary import bundle, binary, exchange, game
from scripts.callback_fixtures import callback_functions
from sports_analytics.data import DataSourceError
from sports_analytics.kalshi import KalshiService
from app.dashboard import create_app
from sports_analytics.market_structure import MarketStructure, trade_summary, flow_summary, validate, BASE, DATA, CLOB, MAX_PAGES, TRADE_PAGE_SIZE, TRADE_CHART_POINTS
from app.sections.market_structure.market_structure_link import button, context
from app.sections.market_structure.market_structure_view import render
from plotly.utils import PlotlyJSONEncoder
from dash.exceptions import PreventUpdate

NOW = datetime(2026,10,25,12,tzinfo=timezone.utc)
CONDITION = '0x'+'a'*64


def fixture():
    source = bundle()
    source['providers']['FanDuel']['snapshot']['rows'] = [dict(group='Game',market='Total',market_key='alternate_totals',
        subject=side,selection=side,line=47.5,odds=100) for side in ('Over','Under')]
    source['providers']['Kalshi']['snapshot']['rows'] = [{**binary(), 'ticker':'KXNFLTOTAL-TEST-T47'}]
    source['providers']['Polymarket']['snapshot']['rows'] = [{**binary(provider='Polymarket'),
        'condition_id':CONDITION,'yes_token':'11','no_token':'22','ticker':'100'}]
    return source


def target(source=None, provider='FanDuel'):
    source = source or fixture();record = source['providers'][provider]
    return context({**record['snapshot'], 'game':record['game']}, record['snapshot']['rows'][0], provider)


def kalshi_trade(side='yes', identity='1', quantity='10.50', price='.6'):
    return dict(ticker='KXNFLTOTAL-TEST-T47', trade_id=identity, count_fp=quantity,
        yes_price_dollars=price, taker_outcome_side=side, created_time=NOW.isoformat())


def poly_trade(token='11', action='BUY', price=.6, size=10):
    return dict(condition_id=CONDITION, token_id=token, side=action, price=price, size=size,
                timestamp=int(NOW.timestamp()), transaction_hash='same-transaction')


class StructureChecks(TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.service = MarketStructure(directory=self.temp.name, client=Mock(), now=lambda:NOW)
        self.addCleanup(self.service.queue.shutdown)
        self.service._trade_cutoff = (NOW,NOW-timedelta(days=90))
        self.source = fixture()
        for name, service in [('Kalshi',self.service.kalshi), ('Polymarket',self.service.polymarket)]:
            record = self.source['providers'][name]
            service.games = Mock(return_value=dict(games=[record['game']]))
            service.quotes = Mock(return_value=record['snapshot'])

    def test_equivalent_entry_points_have_one_shared_cache_and_all_providers(self):
        requests = [validate(target(self.source, name)) for name in ('FanDuel','Kalshi','Polymarket')]
        self.assertTrue(all(request['focus'] == requests[0]['focus'] for request in requests))
        self.assertEqual(len({self.service.key(request,'Kalshi') for request in requests}),1)
        with patch.object(self.service,'load',return_value=dict(markets=[],fetched_at=NOW.isoformat())):
            result = self.service.read(requests[0]);self.service.queue.tasks.join()
            result = self.service.read(requests[1])
        self.assertEqual(set(result['providers']), {'FanDuel','Kalshi','Polymarket'})
        self.assertIn('unavailable',result['providers']['FanDuel']['data']['notice'])
        self.assertEqual(len(render(result).children),3)
        self.assertNotIn('taker_only',str(render(result)))

    def test_fractional_kalshi_volume_direction_and_yes_price_basis(self):
        market = self.source['providers']['Kalshi']['snapshot']['rows'][0]
        rows = [kalshi_trade(),kalshi_trade(),kalshi_trade('no','2',quantity='2.25',price='.4'),
                {**kalshi_trade(identity='3'),'taker_outcome_side':None,'taker_book_side':'ask'},
                {**kalshi_trade(identity='4'),'yes_price_dollars':'NaN'},
                {**kalshi_trade(identity='5'),'created_time':(NOW-timedelta(days=2)).isoformat()}]
        result = trade_summary(rows,'Kalshi',market,NOW-timedelta(days=1),NOW)
        self.assertEqual(result['sides']['yes']['prints'],1)
        self.assertEqual(result['sides']['yes']['contracts'],10.5)
        self.assertEqual(result['sides']['yes']['dollars'],6.3)
        self.assertEqual(result['sides']['no']['prints'],2)
        self.assertEqual(result['sides']['no']['dollars'],7.2)
        self.assertEqual(result['sides']['no']['buy_dollars'],5.55)
        self.assertEqual(result['sides']['yes']['buys'],1)
        self.assertEqual(result['sides']['no']['buys'],2)
        self.assertEqual(result['sides']['no']['buy_contracts'],12.75)
        self.assertEqual((result['invalid'],result['outside']),(1,1))
        with self.assertRaises(DataSourceError):
            trade_summary([{**kalshi_trade(),'ticker':'ANOTHER-MARKET'}],'Kalshi',market,NOW,NOW)

    def test_legacy_kalshi_zero_purchase_fields_recover_actual_direction_counts_and_values(self):
        market=self.source['providers']['Kalshi']['snapshot']['rows'][0]
        trades=trade_summary([kalshi_trade(),kalshi_trade('no','2',quantity='2.25',price='.4')],'Kalshi',market,NOW,NOW)
        trades.pop('accounting_version')
        for side in trades['sides'].values():
            side.update(buys=0,buy_dollars=0);side.pop('buy_contracts')
        original=deepcopy(trades);actual=flow_summary(trades,'Kalshi')
        self.assertEqual(actual['sides']['yes']['buys'],1);self.assertEqual(actual['sides']['no']['buys'],1)
        self.assertEqual(actual['sides']['yes']['buy_dollars'],6.3);self.assertEqual(actual['sides']['no']['buy_dollars'],1.35)
        self.assertEqual(actual['sides']['no']['buy_contracts'],2.25)
        self.assertEqual(trades,original)

    def test_flow_pies_keep_absolute_counts_money_and_sample_scope_separate(self):
        import plotly.graph_objects as go
        from app.sections.market_structure.market_structure_view import activity,amount,flow_pies
        from check_kalshi import components
        market=self.source['providers']['Kalshi']['snapshot']['rows'][0]
        trades=dict(trade_summary([kalshi_trade(),kalshi_trade('no','2',quantity='2.25',price='.4')],'Kalshi',market,NOW,NOW),
                    complete=False,start=NOW.isoformat(),end=NOW.isoformat(),error='Page limit')
        record=dict(ticker='TEST',title='Test',labels=dict(yes='Over 47.5',no='Under 47.5'),trades=trades)
        rendered=activity(record,'Kalshi')
        charts=[c for c in components(rendered) if getattr(c,'className',None)=='structure-flow-chart']
        self.assertEqual(len(charts),2)
        counts,money=[go.Figure(chart.children[2].figure).data[0] for chart in charts]
        self.assertEqual((counts.type,money.type),('pie','pie'))
        self.assertEqual(list(counts.labels),['Over 47.5','Under 47.5'])
        self.assertEqual(list(counts.values),[1,1])
        self.assertEqual(list(money.values),[6.3,1.35])
        self.assertEqual(list(money.customdata),['$6.30','$1.35'])
        self.assertEqual((counts.textinfo,money.textinfo),('none','none'))
        self.assertIn('Returned sample only',str(charts));self.assertNotIn('Share of taker executions',str(rendered))
        self.assertIn('lower bounds',str(rendered));self.assertEqual(amount(.0001,True),'<$0.01')

        completed=flow_pies(record['labels'],dict(yes=dict(buys=0,buy_dollars=0),
                            no=dict(buys=1,buy_dollars=.25)),kalshi=True,complete=True)
        counts=go.Figure(completed.children[0].children[2].figure).data[0]
        self.assertEqual(list(counts.values),[0,1])
        self.assertEqual(counts.textinfo,'percent')
        empty=flow_pies(record['labels'],dict(yes=dict(buys=0,buy_dollars=None),
                        no=dict(buys=0,buy_dollars=1)),kalshi=False,complete=True)
        self.assertIn('Zero recorded',str(empty.children[0]))
        self.assertIn('No usable trade data',str(empty.children[1]))

    def test_empty_failed_or_unclassified_trade_samples_are_unavailable_not_zero(self):
        from app.sections.market_structure.market_structure_view import activity
        market=self.source['providers']['Kalshi']['snapshot']['rows'][0]
        empty=dict(trade_summary([],'Kalshi',market,NOW,NOW),complete=False,start=NOW.isoformat(),end=NOW.isoformat(),error='Archive offline')
        for provider in ('Kalshi','Polymarket'):
            normalized=flow_summary(empty,provider)
            self.assertIsNone(normalized['sides']['yes']['buys']);self.assertIsNone(normalized['sides']['no']['buy_dollars'])
            shown=str(activity(dict(ticker='TEST',title='Test',labels=dict(yes='Yes',no='No'),trades=empty),provider))
            self.assertIn('Unavailable',shown);self.assertNotIn('$0.00',shown)
        empty.update(complete=True,unclassified=1)
        self.assertIsNone(flow_summary(empty,'Kalshi')['sides']['yes']['buys'])
        empty.update(unclassified=0)
        self.assertEqual(flow_summary(empty,'Kalshi')['sides']['yes']['buys'],0)

    def test_empty_trade_feed_with_positive_volume_does_not_claim_a_zero_distribution(self):
        market={**self.source['providers']['Kalshi']['snapshot']['rows'][0],'volume':100}
        self.service.client.json.side_effect=[dict(trades=[],cursor='')]*2
        result=self.service.pages('Kalshi',market,datetime(1970,1,1,tzinfo=timezone.utc),NOW)
        self.assertFalse(result['complete']);self.assertIn('positive reported volume',result['error'])
        self.assertIsNone(flow_summary(result,'Kalshi')['sides']['no']['buy_dollars'])

    def test_polymarket_fills_keep_buys_sells_and_same_transaction_separate(self):
        market = self.source['providers']['Polymarket']['snapshot']['rows'][0]
        rows = [poly_trade(),poly_trade(),poly_trade('22','SELL',.4,5),poly_trade('22','BUY',.3,2)]
        result = trade_summary(rows,'Polymarket',market,NOW-timedelta(days=1),NOW)
        self.assertEqual(result['sides']['yes']['prints'],2)
        self.assertEqual(result['sides']['yes']['buy_dollars'],12)
        self.assertEqual(result['sides']['no']['sell_dollars'],2)
        self.assertEqual(result['sides']['no']['buy_dollars'],.6)
        self.assertEqual(result['sides']['no']['buys'],1)
        self.assertEqual(result['sides']['no']['buy_contracts'],2)
        with self.assertRaises(DataSourceError):
            trade_summary([{**rows[0],'condition_id':'another'}],'Polymarket',market,NOW,NOW)

    def test_real_polymarket_spread_prefix_matches_both_sides_without_reversing_the_line(self):
        fd = self.source['providers']['FanDuel']['snapshot']
        fd['rows'] = [dict(group='Game',market='Spread',market_key='alternate_spreads',
            subject='New Orleans Saints',selection='New Orleans Saints',line=-7.5,odds=-110)]
        row = self.source['providers']['Polymarket']['snapshot']['rows'][0]
        row.update(sports_market_type='spreads',title='Spread: New Orleans Saints (-7.5)',line=-7.5,
                   yes_label='New Orleans Saints',no_label='Pittsburgh Steelers')
        request = validate(target(self.source))
        with patch.object(self.service,'pages',return_value={}),patch.object(self.service,'orderbook',return_value={}), \
                patch.object(self.service,'holders',return_value={}),patch.object(self.service,'interest',return_value={}):
            record = self.service.load(request,'Polymarket')
            self.assertEqual(len(record['markets']),1)
            self.assertEqual(record['markets'][0]['match'],'equivalent')
            self.assertEqual(record['markets'][0]['labels'],
                dict(yes='New Orleans Saints -7.5',no='Pittsburgh Steelers +7.5'))
            fd['rows'][0].update(subject='Pittsburgh Steelers',selection='Pittsburgh Steelers',line=7.5)
            self.assertEqual(len(self.service.load(validate(target(self.source)),'Polymarket')['markets']),1)
            fd['rows'][0]['line'] = 6.5
            self.assertEqual(self.service.load(validate(target(self.source)),'Polymarket')['markets'],[])

    def test_windows_use_distinct_caches_and_do_not_silently_discard_older_purchases(self):
        request = validate(target(self.source))
        self.assertEqual(request['window'],'all')
        recent = validate({**request,'window':'24h'})
        weekly = validate({**request,'window':'7d'})
        self.assertNotEqual(self.service.key(request,'Kalshi'),self.service.key(recent,'Kalshi'))
        self.assertNotEqual(self.service.key(weekly,'Kalshi'),self.service.key(recent,'Kalshi'))
        with self.assertRaises(ValueError):validate({**request,'window':'forever-and-future'})
        market = self.source['providers']['Kalshi']['snapshot']['rows'][0]
        self.service.client.json.return_value = dict(trades=[
            {**kalshi_trade(),'created_time':(NOW-timedelta(days=3)).isoformat()}],cursor='')
        all_trades = self.service.pages('Kalshi',market,datetime(1970,1,1,tzinfo=timezone.utc),NOW)
        recent_trades = self.service.pages('Kalshi',market,NOW-timedelta(days=1),NOW)
        self.assertEqual(all_trades['sides']['yes']['buys'],1)
        self.assertEqual(recent_trades['sides']['yes']['buys'],0)
        self.assertTrue(all_trades['complete'])

    def test_missing_trade_data_is_not_zero_and_partial_counts_are_not_total_splits(self):
        from app.sections.market_structure.market_structure_view import activity
        market = dict(ticker='TEST',title='Test',labels=dict(yes='Over 47.5',no='Under 47.5'),errors=[])
        rendered = json.dumps(activity(market,'Kalshi'),cls=PlotlyJSONEncoder)
        self.assertIn('Direction-priced traded value',rendered)
        self.assertIn('Unavailable',rendered)
        source = self.source['providers']['Kalshi']['snapshot']['rows'][0]
        market['trades'] = dict(trade_summary([kalshi_trade('no',quantity='10',price='.7')],
            'Kalshi',source,NOW-timedelta(days=1),NOW),complete=False,error=None,start=NOW.isoformat(),end=NOW.isoformat())
        rendered = json.dumps(activity(market,'Kalshi'),cls=PlotlyJSONEncoder)
        self.assertIn('$3.00',rendered)
        self.assertIn('lower bounds',rendered)
        self.assertNotIn('Share of amount paid',rendered)
        self.assertNotIn('structure-share-bar',rendered)
        self.assertNotIn('Share of direction-priced value',rendered)

    def test_archive_history_is_combined_deduplicated_and_bounded(self):
        market = self.source['providers']['Kalshi']['snapshot']['rows'][0]
        cutoff = NOW-timedelta(days=90)
        old = {**kalshi_trade('no','old',quantity='5',price='.7'),'created_time':(cutoff-timedelta(seconds=1)).isoformat()}
        boundary = {**kalshi_trade(identity='boundary'),'created_time':cutoff.isoformat()}
        self.service.client.json.side_effect = [dict(trades=[kalshi_trade(),boundary],cursor=''),dict(trades=[boundary,old],cursor='')]
        result = self.service.pages('Kalshi',market,NOW-timedelta(days=120),NOW)
        self.assertTrue(result['complete']);self.assertEqual(result['scanned'],4)
        self.assertEqual(result['sides']['yes']['prints'],2)
        self.assertEqual(result['sides']['no']['buy_dollars'],1.5)
        self.assertEqual([r['time'] for r in result['price_history']],sorted(r['time'] for r in result['price_history']))
        calls=self.service.client.json.call_args_list
        self.assertEqual([c.args[0] for c in calls],[BASE+'/markets/trades',BASE+'/historical/trades'])
        self.assertEqual(calls[0].kwargs['params'],calls[1].kwargs['params'])
        self.service.client.json.side_effect=[dict(trades=[kalshi_trade()],cursor=''),DataSourceError('Archive offline')]
        result=self.service.pages('Kalshi',market,NOW-timedelta(days=120),NOW)
        self.assertFalse(result['complete']);self.assertIn('Archive offline',result['error'])
        self.assertEqual(result['sides']['yes']['prints'],1)
        self.service.client.json.side_effect=[dict(trades=[],cursor='')]*2
        # An empty cursor ends each route immediately.
        result=self.service.pages('Kalshi',market,NOW-timedelta(days=120),NOW)
        self.assertTrue(result['complete']);self.assertEqual(result['scanned'],0)
        self.service.client.json.reset_mock()
        self.service.client.json.side_effect=[dict(trades=[kalshi_trade(identity=str(i))],cursor=str(i))
            for i in range(MAX_PAGES)]+[dict(trades=[old],cursor='')]
        result=self.service.pages('Kalshi',market,NOW-timedelta(days=120),NOW)
        self.assertFalse(result['complete']);self.assertIn(f'{MAX_PAGES}-page',result['error'])
        self.assertEqual(result['sides']['no']['prints'],1)
        self.assertEqual(result['scanned'],MAX_PAGES+1)
        self.assertEqual(self.service.client.json.call_args.args[0],BASE+'/historical/trades')

    def test_unknown_archive_cutoff_never_claims_complete_history(self):
        market=self.source['providers']['Kalshi']['snapshot']['rows'][0]
        self.service._trade_cutoff=None
        self.service.client.json.side_effect=[DataSourceError('Cutoff offline'),dict(trades=[kalshi_trade()],cursor='')]
        result=self.service.pages('Kalshi',market,NOW-timedelta(days=1),NOW)
        self.assertFalse(result['complete']);self.assertIn('Archive coverage unverified',result['error'])
        self.service.client.json.side_effect=[dict(trades_created_ts=(NOW-timedelta(days=90)).isoformat()),dict(trades=[],cursor='')]
        result=self.service.pages('Kalshi',market,NOW-timedelta(days=1),NOW)
        self.assertTrue(result['complete'])
        calls_before=self.service.client.json.call_count
        self.assertEqual(self.service.trade_cutoff(),NOW-timedelta(days=90))
        self.assertEqual(self.service.client.json.call_count,calls_before)

    def test_direction_conflicts_are_excluded_and_zero_shares_are_not_invented(self):
        from app.sections.market_structure.market_structure_view import activity
        market=self.source['providers']['Kalshi']['snapshot']['rows'][0]
        rows=[{**kalshi_trade(),'taker_book_side':'ask'},
              {**kalshi_trade(identity='2'),'taker_outcome_side':'invalid'},
              {**kalshi_trade(identity='3'),'taker_outcome_side':None,'taker_side':'no'}]
        result=trade_summary(rows,'Kalshi',market,NOW,NOW)
        self.assertEqual(result['invalid'],2)
        self.assertEqual(result['sides']['no']['prints'],1)
        self.assertEqual(len(result['price_history']),1)
        empty=dict(trade_summary([],'Kalshi',market,NOW,NOW),complete=True,start=NOW.isoformat(),end=NOW.isoformat())
        record=dict(ticker='TEST',title='Test',labels=dict(yes='Yes',no='No'),trades=empty)
        rendered=json.dumps(activity(record,'Kalshi'),cls=PlotlyJSONEncoder)
        self.assertNotIn('structure-share-bar',rendered)
        self.assertIn('Trade-price history unavailable',rendered)

    def test_quotes_use_best_levels_complementary_asks_and_explicit_missing_prices(self):
        from app.sections.market_structure.market_structure_view import quotes,price
        book=dict(sides=dict(yes=dict(levels=[dict(price=.5),dict(price=.6005)]),no=dict(levels=[dict(price=.3)])))
        bid,ask=quotes(book,'Kalshi')
        self.assertEqual(bid,dict(yes=.6005,no=.3));self.assertEqual(ask,dict(yes=.7,no=.3995))
        self.assertEqual(price(ask['no']),'39.95¢')
        bid,ask=quotes(dict(sides=dict(yes=dict(levels=[]),no=dict(levels=[dict(price=.3)]))),'Kalshi')
        self.assertIsNone(bid['yes']);self.assertIsNone(ask['no']);self.assertEqual(ask['yes'],.7)
        self.assertEqual(price(None),'Unavailable')
        self.assertEqual(quotes(None,'Kalshi'),(dict(yes=None,no=None),dict(yes=None,no=None)))
        # Polymarket asks come from the actual outcome book, not an opposite token.
        book['sides']['yes']['asks']=[dict(price=.72),dict(price=.71)]
        self.assertEqual(quotes(book,'Polymarket')[1]['yes'],.71)

    def test_selected_source_has_primary_placement_and_explicit_loading_state(self):
        data=dict(request=dict(provider='Kalshi'),providers={p:dict(pending=p=='Kalshi',data=None) for p in ('FanDuel','Kalshi','Polymarket')})
        result=render(data)
        self.assertIn('structure-source--primary',result.children[0].className)
        serialized=json.dumps(result.children[0],cls=PlotlyJSONEncoder)
        self.assertIn('Kalshi',serialized);self.assertIn('Loading activity',serialized)

    def test_trade_chart_uses_actual_yes_prices_and_keeps_explicit_units(self):
        import plotly.graph_objects as go
        from app.sections.market_structure.market_structure_view import price_history
        market=self.source['providers']['Kalshi']['snapshot']['rows'][0]
        rows=[kalshi_trade('no','later',quantity='2.5',price='.7'),
              {**kalshi_trade(identity='earlier'),'created_time':(NOW-timedelta(minutes=1)).isoformat()}]
        trades=trade_summary(rows,'Kalshi',market,NOW-timedelta(days=1),NOW)
        view=price_history(trades,dict(yes='Over 47.5',no='Under 47.5'))
        graph=view.children[2];figure=go.Figure(graph.figure)
        self.assertEqual(list(figure.data[0].y),[60,70])
        self.assertEqual(list(figure.data[0].x),[(NOW-timedelta(minutes=1)).isoformat(),NOW.isoformat()])
        self.assertEqual(figure.data[0].mode,'markers')
        self.assertEqual(figure.layout.xaxis.title.text,'Trade time (UTC)')
        self.assertEqual(figure.layout.yaxis.title.text,'YES price (¢)')
        self.assertEqual(list(figure.layout.yaxis.range),[0,100])
        self.assertTrue(graph.responsive)

    def test_dense_trade_history_keeps_all_counts_and_exact_latest_table_rows(self):
        market=self.source['providers']['Kalshi']['snapshot']['rows'][0]
        count=TRADE_CHART_POINTS+100
        rows=[{**kalshi_trade(identity=str(i)), 'created_time':(NOW-timedelta(seconds=count-i)).isoformat()}
              for i in range(count)]
        trades=trade_summary(rows,'Kalshi',market,NOW-timedelta(days=1),NOW)
        self.assertEqual(trades['sides']['yes']['prints'],count)
        self.assertEqual(trades['chart_executions'],count)
        history=trades['price_history']
        self.assertEqual(len(history),TRADE_CHART_POINTS)
        self.assertEqual(history[0]['time'],trades['first_trade'])
        self.assertEqual([row['time'] for row in history[-20:]],[row['created_time'] for row in rows[-20:]])

    def test_depth_chart_mirrors_per_price_sizes_and_uses_provider_asks(self):
        import plotly.graph_objects as go
        from app.sections.market_structure.market_structure_view import depth_chart
        book=dict(sides=dict(yes=dict(depth=[dict(price=.6,size=2),dict(price=.5,size=4)],
                                      ask_depth=[dict(price=.65,size=11)]),
                             no=dict(depth=[dict(price=.3,size=3),dict(price=.2,size=5)])))
        result=depth_chart(book,'Kalshi','yes','Over')
        figure=go.Figure(result.children[1].figure)
        bids,asks=figure.data
        self.assertEqual((bids.type,bids.orientation,asks.type,asks.orientation),('bar','h','bar','h'))
        self.assertEqual(list(bids.x),[-4,-2])
        self.assertEqual(list(asks.x),[3,5])
        self.assertEqual([list(row) for row in bids.customdata],[['+100','50¢','4'],['-150','60¢','2']])
        self.assertEqual([list(row) for row in asks.customdata],[['-233','70¢','3'],['-400','80¢','5']])
        self.assertLess(bids.base,0)
        self.assertEqual(bids.base,-asks.base)
        self.assertEqual(figure.layout.yaxis.position,.5)
        self.assertEqual(figure.layout.xaxis.range[0],-figure.layout.xaxis.range[1])
        self.assertEqual(figure.layout.xaxis.title.text,'Resting size (contracts)')
        self.assertEqual(figure.layout.annotations[1].text,'Odds')
        self.assertEqual([(label.x,label.text) for label in figure.layout.annotations[3:]],
                         [(0,'+100'),(0,'-150'),(0,'-233'),(0,'-400'),(0,'-186')])
        highlight=figure.layout.shapes[1]
        self.assertEqual((highlight.xref,highlight.yref,highlight.y0,highlight.y1),('paper','y',1.5,1.5))
        self.assertIn('Midpoint -186',str(result.children[0]))
        poly=go.Figure(depth_chart(book,'Polymarket','yes','Over').children[1].figure)
        self.assertEqual(list(poly.data[1].x),[11])
        self.assertEqual(list(poly.data[1].customdata[0]),['-186','65¢','11'])
        self.assertEqual(poly.layout.xaxis.title.text,'Resting size (shares)')
        self.assertEqual(poly.layout.annotations[-1].text,'-167')
        self.assertIn('No resting orders',str(depth_chart({},'Kalshi','no','Under')))

    def test_depth_highlight_handles_one_sided_and_crossed_books(self):
        import plotly.graph_objects as go
        from app.sections.market_structure.market_structure_view import depth_chart
        bids=[dict(price=.25,size=2),dict(price=.2,size=4)]
        one_sided=depth_chart(dict(sides=dict(yes=dict(depth=bids))),'Polymarket','yes','Over')
        figure=go.Figure(one_sided.children[1].figure)
        self.assertIn('Best bid +300',str(one_sided.children[0]))
        self.assertEqual(figure.layout.shapes[1].y0,1)
        self.assertEqual(figure.layout.annotations[-1].text,'+300')

        crossed=dict(sides=dict(yes=dict(depth=bids,ask_depth=[dict(price=.23,size=8)])))
        figure=go.Figure(depth_chart(crossed,'Polymarket','yes','Over').children[1].figure)
        self.assertEqual(len(figure.layout.shapes),1)

    def test_window_control_callback_loads_new_scope_and_paused_polling_stops(self):
        app = create_app(structure_service=self.service)
        callback = next(m['callback'].__wrapped__ for m in app.callback_map.values()
                        if m.get('callback') and m['callback'].__wrapped__.__name__ == 'structure_load')
        request = validate(target(self.source))
        recent = {**request,'window':'24h'}
        data = dict(request=recent,providers={p:dict(pending=False,data=dict(markets=[]))
                                             for p in ('FanDuel','Kalshi','Polymarket')})
        with patch.object(self.service,'read',return_value=data) as read, \
                patch('app.sections.market_structure.market_structure_view.ctx',SimpleNamespace(triggered_id='structure-window')):
            result,_ = callback(request,0,0,'24h',None,[])
            self.assertEqual(result['request']['window'],'24h')
            read.assert_called_once_with(recent,refresh=False)
        with patch.object(self.service,'read') as read, \
                patch('app.sections.market_structure.market_structure_view.ctx',SimpleNamespace(triggered_id='structure-poll')):
            with self.assertRaises(PreventUpdate):callback(request,0,1,'24h',data,[])
            read.assert_not_called()

    def test_paginated_trades_report_caps_and_partial_failure_honestly(self):
        market = self.source['providers']['Kalshi']['snapshot']['rows'][0]
        self.service.client.json.side_effect = [dict(trades=[kalshi_trade(identity=str(i))],cursor=str(i)) for i in range(MAX_PAGES)]
        result = self.service.pages('Kalshi',market,NOW-timedelta(days=1),NOW)
        self.assertFalse(result['complete']);self.assertEqual(result['scanned'],MAX_PAGES)
        self.assertEqual(self.service.client.json.call_args.kwargs['params']['cursor'],str(MAX_PAGES-2))
        self.assertEqual(self.service.client.json.call_args.kwargs['params']['limit'],TRADE_PAGE_SIZE)
        self.service.client.json.side_effect = [dict(trades=[kalshi_trade()],cursor='next'), DataSourceError('Offline')]
        partial = self.service.pages('Kalshi',market,NOW-timedelta(days=1),NOW)
        self.assertEqual(partial['sides']['yes']['prints'],1)
        self.assertFalse(partial['complete']);self.assertEqual(partial['error'],'Offline')
        self.service.client.json.side_effect = None
        self.service.client.json.return_value = dict(data=[poly_trade()], pagination=dict(next_cursor=None))
        poly = self.source['providers']['Polymarket']['snapshot']['rows'][0]
        result = self.service.pages('Polymarket',poly,NOW-timedelta(days=1),NOW)
        self.assertTrue(result['complete'])
        self.assertEqual(self.service.client.json.call_args.kwargs['params']['taker_only'],'true')

    def test_books_use_correct_price_units_and_do_not_invent_zero_depth(self):
        market = self.source['providers']['Kalshi']['snapshot']['rows'][0]
        self.service.client.json.return_value = dict(orderbook_fp=dict(yes_dollars=[['.6','10.5']],no_dollars=[['.3','20']]),
            orderbook=dict(yes=[[90,999]],no=[[90,999]]))
        result = self.service.orderbook('Kalshi',market)
        self.assertEqual(result['sides']['yes']['dollars'],6.3)
        self.assertEqual(result['sides']['no']['dollars'],6)
        self.service.client.json.return_value = dict(orderbook=dict(yes=[[60,10]],no=[]))
        self.assertEqual(self.service.orderbook('Kalshi',market)['sides']['yes']['dollars'],6)
        self.service.client.json.return_value = dict(orderbook_fp={})
        with self.assertRaises(DataSourceError):self.service.orderbook('Kalshi',market)

    def test_holders_are_gross_returned_wallets_and_interest_is_separate(self):
        market = self.source['providers']['Polymarket']['snapshot']['rows'][0]
        self.service.client.json.return_value = dict(data=[dict(token_id=token,holders=[dict(proxy_wallet='wallet',
            amount=10,entry_cost_usdc=cost,current_value=7)]) for token,cost in [('11',6),('22',4)]],
            pagination=dict(next_cursor='more',has_more=True))
        result = self.service.holders(market)
        self.assertFalse(result['complete'])
        self.assertEqual([result['sides'][s]['wallets'] for s in ('yes','no')],[1,1])
        self.assertEqual(result['sides']['no']['entry_cost'],4)
        self.assertEqual(self.service.client.json.call_args.kwargs['params']['include_pnl'],'true')
        self.service.client.json.return_value = dict(data=[dict(condition_id=CONDITION,value=42)])
        self.assertEqual(self.service.interest(market)['dollars'],42)

    def test_load_matches_exact_line_rejects_push_rules_and_checks_game(self):
        for provider in ('Kalshi','Polymarket'):
            with patch.object(self.service,'pages',return_value={}),patch.object(self.service,'orderbook',return_value={}), \
                    patch.object(self.service,'holders',return_value={}),patch.object(self.service,'interest',return_value={}):
                record = self.service.load(validate(target(self.source)),provider)
                self.assertEqual(len(record['markets']),1)
                changed = validate(target(self.source));changed['focus'][3] = 47;changed['focus'][5] = True;changed['reference'] = None
                self.assertEqual(self.service.load(changed,provider)['markets'],[])
            record = self.source['providers'][provider]
            original = record['snapshot']['game_id'];record['snapshot']['game_id'] = 'wrong-game'
            with self.assertRaises(DataSourceError):self.service.load(validate(target()),provider)
            record['snapshot']['game_id'] = original
        self.service.kalshi.games.return_value['games'].append(deepcopy(exchange()))
        self.assertEqual(self.service.load(validate(target()),'Kalshi')['markets'],[])

    def test_fanduel_durant_uses_current_kalshi_discovery_and_quotes(self):
        from scripts.check_dashboard_efficiency import post

        game_id='KXNBAGAME-26NOV28PHIHOU';event='KXNBAPTS-26NOV28PHIHOU'
        start='2026-11-29T01:30:00Z'
        clock=datetime(2026,11,28,18,tzinfo=timezone.utc)
        provider=KalshiService(Path(self.temp.name)/'kalshi',client=Mock(),now=lambda:clock,background=True)
        self.addCleanup(provider._refresh.shutdown)
        self.service.kalshi=provider
        self.service.now=lambda:clock
        near=dict(ticker=event+'-HOUKDURANT7-20',event_ticker=event,title='Kevin Durant: 20+ points',
                  market_type='binary',floor_strike=19.5,strike_type='greater')
        exact=dict(near,ticker=event+'-HOUKDURANT7-15',title='Kevin Durant to score at least 15 points',
                   floor_strike=15,strike_type='greater_or_equal',yes_sub_title='15+')
        game_row=dict(event_ticker=game_id,title='PHI 76ers at HOU Rockets')
        milestone=dict(id='game',start_date=start,title=game_row['title'],primary_event_tickers=[game_id],
                       related_event_tickers=[event])
        stale=clock
        def feed(url,params):
            if 'series_ticker' in params:
                return dict(events=[] if clock==stale else [game_row],milestones=[] if clock==stale else [milestone])
            markets=[near] if clock==stale else [near,exact]
            return dict(events=[dict(event_ticker=event,title='Philadelphia at Houston',markets=markets)])
        provider.client.json.side_effect=feed
        provider.games('NBA',14)
        provider.quotes(dict(sport='NBA',id=game_id,events=[event]),'Player Props')
        clock+=timedelta(minutes=2)

        snapshot=dict(sport='NBA',game_id='401910050',commence_time='2026-11-29T01:40:00Z',
                      away_team='Philadelphia 76ers',home_team='Houston Rockets')
        row=dict(market_key='player_points_alternate',group='Points',market='Alternate points',
                 subject='Kevin Durant',selection='Over',line=14.5,odds=-500)
        request=validate(context(snapshot,row))
        app=create_app(structure_service=self.service)
        inputs={'structure-request':request,'structure-window':'all','structure-live':['live'],
                'structure-refresh':0,'structure-poll':0,'structure-data':None}
        with patch.object(self.service,'pages',return_value={}),patch.object(self.service,'orderbook',return_value={}):
            post(app,'structure_load',inputs,'structure-request.data')
            self.service.queue.tasks.join()
            inputs['structure-poll']=1
            response=post(app,'structure_load',inputs,'structure-poll.n_intervals')['response']
        result=response['structure-data']['data']['providers']['Kalshi']['data']
        market,=result['markets']
        self.assertEqual((market['ticker'],market['match']),(exact['ticker'],'equivalent'))
        self.assertEqual(market['labels']['yes'],'Over 14.5')
        self.assertEqual(result['notice'],'')
        self.assertEqual(provider.client.json.call_count,4)
        cards=response['structure-content']['children']['props']['children']
        self.assertIn('structure-source--primary',cards[0]['props']['className'])
        self.assertIn(exact['title'],str(cards[0]))
        self.assertIn(market['url'],str(cards[0]))
        self.assertNotIn('Number of sportsbook tickets',str(cards))

    def test_protected_match_precedes_the_closest_line_without_trades(self):
        game_id='KXNBAGAME-26OCT25BOSHOU';event='KXNBAPTS-26OCT25BOSHOU';protected='KXNBAPTSPROT-26OCT25BOSHOU'
        game=dict(sport='NBA',id=game_id,title='Boston at Houston',start=NOW.isoformat(),events=[event,protected])
        self.service.kalshi.games.return_value=dict(games=[game])
        twenty=dict(binary(player=True),event_ticker=event,ticker=event+'-KD-20',title='Kevin Durant: 20+ points',
                    event_title='Boston at Houston',line=19.5,volume=500)
        sixteen=dict(twenty,ticker=event+'-KD-16',title='Kevin Durant: 16+ points',line=15.5,volume=0)
        wrong_stat=dict(sixteen,event_ticker='KXNBAREB-26OCT25BOSHOU',ticker='KXNBAREB-26OCT25BOSHOU-KD-15',
                        title='Kevin Durant: 15+ rebounds',line=14.5)
        wrong_player=dict(sixteen,ticker=event+'-AS-15',title='Alperen Sengun: 15+ points',line=14.5)
        closest=dict(sixteen,event_ticker=protected,ticker=protected+'-KD-15',title='Kevin Durant: 15+ points (Protected)',
                     line=14.5,rules_secondary='Protected. If the player only enters the game in the first half, the market settles at fair price.')
        base=dict(game_id=game_id,sport='NBA',fetched_at=NOW.isoformat())
        protected_rows=[closest]
        def quotes(game,category,**options):
            if category=='Other Markets':
                self.assertEqual(game['events'],[protected])
                return dict(base,rows=protected_rows)
            return dict(base,rows=[twenty,sixteen,wrong_stat,wrong_player])
        self.service.kalshi.quotes.side_effect=quotes
        snapshot=dict(sport='NBA',game_id='1',home_team='Houston Rockets',away_team='Boston Celtics',commence_time=NOW.isoformat())
        row=dict(market_key='player_points_alternate',group='Points',market='Alternate points',
                 subject='Kevin Durant',selection='Over',line=14.5,odds=-500)
        request=validate(context(snapshot,row))
        with patch.object(self.service,'pages',return_value={}),patch.object(self.service,'orderbook',return_value={}):
            related,=self.service.load(request,'Kalshi')['markets']
            self.assertEqual((related['ticker'],related['match']),(closest['ticker'],'related'))
            self.assertEqual(related['labels']['yes'],'Kevin Durant Over 14.5 Points')
            protected_rows.clear()
            result=self.service.load(request,'Kalshi')
            nearby,=result['markets']
            self.assertEqual((nearby['ticker'],nearby['match']),(sixteen['ticker'],'closest'))
            self.assertIn('closest listed Kalshi threshold',result['notice'])

    def test_touchdown_prompts_match_scorer_contracts_without_crossing_scoring_order(self):
        sportsbook=self.source['providers']['FanDuel']['snapshot']
        anytime=dict(binary(player=True),ticker='KXNFLTD-TEST-RUNNER',event_ticker='KXNFLTD-TEST',
                     title='Test Runner: 1+ touchdowns',line=.5)
        first=dict(anytime,ticker='KXNFLFIRSTTD-TEST-RUNNER',event_ticker='KXNFLFIRSTTD-TEST',
                   title='Test Runner: 1st Touchdown',line=None,strike_type='structured')
        self.service.kalshi.quotes.return_value={**self.source['providers']['Kalshi']['snapshot'],'rows':[first,anytime]}
        row=dict(group='Touchdowns',market='Scorer',subject='Test Runner Jr.',selection='Yes',line=None,odds=100)
        with patch.object(self.service,'pages',return_value={}),patch.object(self.service,'orderbook',return_value={}):
            for key, expected in [('player_anytime_td',anytime),('player_1st_td',first)]:
                request=validate(context(sportsbook,dict(row,market_key=key)))
                match,=self.service.load(request,'Kalshi')['markets']
                self.assertEqual(match['ticker'],expected['ticker'])
            request=validate(context(sportsbook,dict(row,market_key='player_last_td')))
            self.assertEqual(self.service.load(request,'Kalshi')['markets'],[])

    def test_book_refresh_reuses_recent_trades_and_manual_refresh_reads_the_week(self):
        request=validate({**target(self.source),'window':'7d'})
        market=self.source['providers']['Kalshi']['snapshot']['rows'][0]
        refreshed=dict(trade_summary([kalshi_trade()],'Kalshi',market,NOW-timedelta(days=7),NOW),scanned=1)
        old=dict(refreshed,fetched_at=(NOW-timedelta(seconds=60)).isoformat(),page_size=TRADE_PAGE_SIZE)
        previous={market['ticker']:dict(trades=old)}
        with patch.object(self.service,'pages',return_value=refreshed) as pages, \
                patch.object(self.service,'orderbook',return_value={}) as book:
            automatic=self.service.load(request,'Kalshi',previous=previous)
            self.assertEqual(automatic['markets'][0]['trades'],old)
            pages.assert_not_called()
            book.assert_called_once()
            manual=self.service.load(request,'Kalshi',previous=previous,refresh_trades=True)
            self.assertEqual(manual['markets'][0]['trades']['scanned'],1)
            pages.assert_called_once_with('Kalshi',market,NOW-timedelta(days=7),NOW)

    def test_empty_exact_prop_shows_verified_trades_from_the_same_player_and_stat(self):
        from scripts.check_dashboard_efficiency import post
        exchange_record=self.source['providers']['Kalshi']
        exact={**binary(player=True),'ticker':'KXNFLPASSYDS-TEST-200','volume':0}
        nearby={**exact,'ticker':'KXNFLPASSYDS-TEST-210','line':210,'volume':20,
                'title':'Test Quarterback: Passing Yards Over 210.5'}
        wrong_player={**exact,'ticker':'KXNFLPASSYDS-TEST-OTHER','line':205,'volume':90,
                      'event_title':'Another Quarterback: Passing Yards','title':'Another Quarterback: Passing Yards Over 205.5'}
        exchange_record['snapshot']['rows']=[exact,wrong_player,nearby]
        request=validate(target(self.source,'Kalshi'))
        self.assertEqual(request['focus'][1:4],['player_pass_yds','test quarterback',200.5])
        archived={**kalshi_trade(), 'ticker':nearby['ticker'],
                  'created_time':(NOW-timedelta(days=100)).isoformat()}
        def feed(url,params):
            rows=[archived] if url.endswith('/historical/trades') and params['ticker']==nearby['ticker'] else []
            return dict(trades=rows,cursor='')
        self.service._trade_cutoff=None
        self.service.client.json.side_effect=feed
        app=create_app(structure_service=self.service)
        inputs={'structure-request':request,'structure-window':'all','structure-live':['live'],
                'structure-refresh':0,'structure-poll':0,'structure-data':None}
        with patch.object(self.service,'orderbook',return_value={}):
            post(app,'structure_load',inputs,'structure-request.data')
            self.service.queue.tasks.join()
            inputs['structure-poll']=1
            response=post(app,'structure_load',inputs,'structure-poll.n_intervals')['response']
        selected,related=response['structure-data']['data']['providers']['Kalshi']['data']['markets']
        self.assertEqual((selected['match'],selected['trades']['scanned']),('equivalent',0))
        self.assertEqual((related['ticker'],related['match']), (nearby['ticker'],'nearby'))
        self.assertEqual(related['trades']['sides']['yes']['prints'],1)
        self.assertTrue(related['trades']['complete'])
        self.assertIn('Nearby traded line',str(response['structure-content']['children']))
        calls=self.service.client.json.call_args_list
        self.assertEqual([call.kwargs['params']['ticker'] for call in calls],
                         [exact['ticker']]*2+[nearby['ticker']]*2)

    def test_missing_polymarket_match_can_show_a_traded_nearby_line(self):
        row=self.source['providers']['Polymarket']['snapshot']['rows'][0]
        row.update(line=48.5,title='Over 48.5 points',volume=10)
        self.service.client.json.return_value=dict(data=[poly_trade()],pagination=dict(next_cursor=None))
        with patch.object(self.service,'orderbook',return_value={}),patch.object(self.service,'holders',return_value={}), \
                patch.object(self.service,'interest',return_value={}):
            result=self.service.load(validate(target(self.source)),'Polymarket')
        self.assertIn('No equivalent contract',result['notice'])
        record,=result['markets']
        self.assertEqual(record['match'],'nearby')
        self.assertEqual(record['labels']['yes'],'Over 48.5')
        self.assertEqual(record['trades']['sides']['yes']['prints'],1)

    def test_empty_daily_window_shows_older_executions_with_their_own_scope(self):
        from app.sections.market_structure.market_structure_view import activity
        old={**kalshi_trade(),'created_time':(NOW-timedelta(days=3)).isoformat()}
        self.service.client.json.side_effect=[dict(trades=[],cursor=''),dict(trades=[old],cursor=''),dict(trades=[],cursor='')]
        request=validate({**target(self.source),'window':'24h'})
        with patch.object(self.service,'orderbook',return_value={}):
            result=self.service.load(request,'Kalshi')
        record,=result['markets']
        self.assertEqual(record['window'],'24h')
        self.assertEqual(record['trades']['scanned'],0)
        self.assertEqual(record['history_trades']['first_trade'],old['created_time'])
        self.assertIn('No usable executions in the last 24 hours. Showing all available API history',str(activity(record,'Kalshi')))
        self.assertIn('1 returned executions',str(activity(record,'Kalshi')))

    def test_empty_full_history_refresh_preserves_known_executions_as_partial(self):
        start=datetime(1970,1,1,tzinfo=timezone.utc)
        market=self.source['providers']['Kalshi']['snapshot']['rows'][0]
        saved=dict(trade_summary([kalshi_trade()],'Kalshi',market,start,NOW),fetched_at=NOW.isoformat(),complete=True)
        self.service.client.json.return_value=dict(trades=[],cursor='')
        trades=self.service.contract_trades('Kalshi',market,start,NOW,saved,True)
        self.assertEqual(trades['sides']['yes']['prints'],1)
        self.assertFalse(trades['complete'])
        self.assertIn('Showing previously fetched executions',trades['error'])
        self.assertTrue(saved['complete'])

    def test_related_winner_contract_retains_its_distinct_refund_rules(self):
        fd = self.source['providers']['FanDuel']['snapshot']
        fd['rows'] = [dict(group='Game',market='Winner',market_key='alternate_spreads',
            subject='Pittsburgh Steelers',selection='Pittsburgh Steelers',line=0,odds=100)]
        market = self.source['providers']['Kalshi']['snapshot']['rows'][0]
        market.update(event_ticker=exchange()['id'],title='Pittsburgh wins',yes_label='Pittsburgh',no_label='New Orleans',
            line=None,rules_primary='Ties settle at $0.50.')
        request = validate(target(self.source))
        with patch.object(self.service,'pages',return_value={}),patch.object(self.service,'orderbook',return_value={}):
            result = self.service.load(request,'Kalshi')
        self.assertEqual(len(result['markets']),1)
        self.assertEqual(result['markets'][0]['match'],'related')
        self.assertIn('$0.50',result['markets'][0]['rules'])

    def test_background_reads_overlap_and_failure_keeps_timestamped_disk_cache(self):
        entered = Barrier(3);release = Event();request = target()
        def load(request,provider,**kwargs):
            entered.wait(5)
            if not release.wait(5):raise RuntimeError('Timed out')
            return dict(markets=[],notice=provider,fetched_at=NOW.isoformat())
        with patch.object(self.service,'load',side_effect=load):
            try:
                first = self.service.read(request)
                entered.wait(5)
                self.assertTrue(all(first['providers'][p]['pending'] for p in ('Kalshi','Polymarket')))
                cards=render(first).children
                self.assertEqual(len(cards),2)
                self.assertIn('structure-source--primary',cards[0].className)
            finally:
                release.set();self.service.queue.tasks.join()
        with patch.object(self.service,'load',side_effect=DataSourceError('Source unreachable')):
            self.service.read(request,refresh=True);self.service.queue.tasks.join()
            failed = self.service.read(request)
        self.assertEqual(failed['providers']['Kalshi']['data']['fetched_at'],NOW.isoformat())
        self.assertEqual(failed['providers']['Kalshi']['error'],'Source unreachable')
        restored = MarketStructure(directory=self.temp.name, client=Mock(), now=lambda:NOW)
        self.addCleanup(restored.queue.shutdown)
        with patch.object(restored,'load',side_effect=AssertionError('Should use local data')):
            saved = restored.read(target(provider='Polymarket'))
        self.assertEqual(saved['providers']['Kalshi']['data']['notice'],'Kalshi')
        restored.client.json.assert_not_called()

    def test_buttons_and_dialog_callbacks_preserve_origin_and_render_all_sources(self):
        snapshot = self.source['providers']['FanDuel']['snapshot'];row = snapshot['rows'][0]
        regular = button(snapshot,row);summary = button(snapshot,row,surface='summary')
        self.assertFalse(hasattr(summary,'id'))
        self.assertEqual(regular.id['context'],getattr(summary,'data-structure-context'))
        self.assertEqual(regular.children,'Market Structure')
        app = create_app(structure_service=self.service)
        callbacks = callback_functions(app)
        with patch('app.sections.market_structure.market_structure_view.ctx',SimpleNamespace(triggered_id=regular.id)):
            request,style,label = callbacks['structure_open']([1],0,0,'#nfl-game-123','NFL','market',[regular.id])
        self.assertEqual(style,{})
        self.assertIn('New Orleans',label)
        with patch('app.sections.market_structure.market_structure_view.ctx',SimpleNamespace(triggered_id='structure-click')):
            opened=callbacks['structure_open']([],0,0,'#nfl-market-summary','NFL','market-summary',[],
                dict(context=getattr(summary,'data-structure-context'),nonce=1))
            self.assertEqual(opened,(request,style,label))
            invalid=callbacks['structure_open']([],0,0,'#nfl-market-summary','NFL','market-summary',[],dict(context='invalid',nonce=2))
            self.assertIsNone(invalid[0]);self.assertEqual(invalid[1],{'display':'none'})
        with patch('app.sections.market_structure.market_structure_view.ctx',SimpleNamespace(triggered_id='structure-close')):
            self.assertEqual(callbacks['structure_open']([1],1,0,'#nfl-game-123','NFL','market',[regular.id])[:2],(None,{'display':'none'}))
        with patch('app.sections.market_structure.market_structure_view.ctx',SimpleNamespace(triggered_id=None)):
            with self.assertRaises(PreventUpdate):
                callbacks['structure_open']([0],0,0,'#nfl-game-123','NFL','market',[regular.id])
        metadata = next(m for m in app.callback_map.values() if m.get('callback') and m['callback'].__wrapped__.__name__ == 'structure_open')
        self.assertEqual([out.component_id for out in metadata['output']],['structure-request','structure-modal','structure-prompt'])
        with self.assertRaises(ValueError):validate({**request,'game':{**request['game'],'start':None}})

    def test_http_dialog_open_and_full_activity_tables(self):
        app = create_app(structure_service=self.service)
        source = self.source['providers']['FanDuel']['snapshot']
        clicked = button(source,source['rows'][0]).id
        output, metadata = next((key,m) for key,m in app.callback_map.items()
            if m.get('callback') and m['callback'].__wrapped__.__name__ == 'structure_open')
        inputs = [dict(item,value=value) for item,value in zip(metadata['inputs'],
            [[1],0,0,'#nfl-game-123','NFL','market',None])]
        response = app.server.test_client().post('/_dash-update-component', json=dict(output=output,
            outputs=[dict(id=o.component_id,property=o.component_property) for o in metadata['output']],
            inputs=inputs,state=[dict(metadata['state'][0],value=[clicked])],
            changedPropIds=[json.dumps(clicked,sort_keys=True,separators=(',',':'))+'.n_clicks']))
        self.assertEqual(response.status_code,200,response.get_data(as_text=True))
        payload = response.get_json()['response']
        self.assertEqual(payload['structure-modal']['style'],{})
        self.assertNotIn('market-url',payload)
        request = payload['structure-request']['data']
        providers = {'FanDuel':dict(pending=False,data=dict(markets=[],notice='No licensed FanDuel splits feed.'))}
        for provider, rows in [('Kalshi',[kalshi_trade()]), ('Polymarket',[poly_trade(),poly_trade('22','SELL',.4,4)])]:
            market = self.source['providers'][provider]['snapshot']['rows'][0]
            record = dict(ticker=market['ticker'],title=market['title'],labels=dict(yes='Over',no='Under'),
                trades=dict(trade_summary(rows,provider,market,NOW-timedelta(days=1),NOW),complete=False,
                    start=(NOW-timedelta(days=1)).isoformat(),end=NOW.isoformat(),error=None),
                book=dict(fetched_at=NOW.isoformat(),sides={s:dict(contracts=10,dollars=6,
                    levels=[dict(price=.6005,size=10)]) for s in ('yes','no')}),
                holders=dict(complete=False,fetched_at=NOW.isoformat(),sides={s:dict(wallets=100,
                    shares=1000,entry_cost=600,current_value=650) for s in ('yes','no')}) if provider=='Polymarket' else None,
                errors=[])
            providers[provider] = dict(pending=False,data=dict(fetched_at=NOW.isoformat(),markets=[record]))
        serialized = json.dumps(render(dict(request=request,providers=providers)),cls=PlotlyJSONEncoder)
        for text in ('FanDuel','Kalshi','Polymarket','Partial sample','Amount paid for this outcome','Reported entry cost',
                     'Resting buy liquidity','$0.6005','Unavailable'):
            self.assertIn(text,serialized)


if __name__ == '__main__':
    main()

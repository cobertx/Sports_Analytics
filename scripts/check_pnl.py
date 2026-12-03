"""Exact USD accounting, Kalshi backfill, durable records and tab isolation."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from copy import deepcopy
import base64
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
from unittest import TestCase,main
from unittest.mock import patch
from uuid import uuid4

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from dash import no_update
from dash.exceptions import PreventUpdate
from sports_analytics import pnl
from sports_analytics.kalshi_pnl import KalshiPnlSync, KalshiSyncError, replay_activity
from scripts.callback_fixtures import callback_functions,wire_value
from app.dashboard import create_app
from check_kalshi import components


def bet(**changes):
    return dict(record_type='bet',account='FanDuel',sport='NBA',description='Team A -3.5',market='Spread',
                stake='100',american_odds='-110',placed_at='2025-10-01T12:00:00-04:00',status='open',**changes)


class PnlChecks(TestCase):
    def setUp(self):
        temporary=tempfile.TemporaryDirectory();self.addCleanup(temporary.cleanup)
        self.ledger=pnl.Ledger(Path(temporary.name)/'history.sqlite3')
        network=patch('requests.sessions.Session.request',side_effect=AssertionError('Personal history must not fetch an API or place bets'))
        network.start();self.addCleanup(network.stop)

    def write(self,values,key=None):return self.ledger.write('add',values,key or uuid4().hex)

    def sample(self):
        for kind,amount in [('opening',1000),('deposit',200),('withdrawal',50)]:
            self.write(dict(record_type=kind,account='FanDuel',amount=amount,placed_at='2025-09-01'))
        won=bet();won.update(status='won',settled_at='2025-10-02',fees='.91');self.write(won)
        lost=bet();lost.update(stake=50,status='lost',settled_at='2025-10-02',fees='1');self.write(lost)
        open_bet=bet();open_bet['stake']=25;self.write(open_bet)

    def app(self):
        app=create_app(ledger=self.ledger)
        cb=callback_functions(app)
        return app,cb

    def test_balance_equity_realized_profit_and_transfers_reconcile_in_integer_cents(self):
        self.sample();result=pnl.history(self.ledger.records())
        self.assertEqual((result['cash'],result['open_stake'],result['bankroll'],result['pnl']),(116400,2500,118900,3900))
        self.assertEqual(result['roi'],.26);self.assertEqual(result['win_rate'],.5)
        self.assertEqual(sum(e['pnl'] for e in result['timeline'] if e['type'] in {'opening','deposit','withdrawal'}),0)
        self.assertTrue(all(isinstance(e['cash_balance'],int) for e in result['timeline']))
        self.assertEqual(pnl.Ledger(self.ledger.path).records(),self.ledger.records())

    def test_standard_odds_and_push_void_cashout_custom_exchange_payouts(self):
        self.assertEqual(pnl.settlement(10000,'-110','won'),(19091,0))
        self.assertEqual(pnl.settlement(10000,'150','won'),(25000,0))
        for status in ['push','void']:self.assertEqual(pnl.settlement(10000,None,status),(10000,0))
        self.assertEqual(pnl.settlement(4000,None,'settled',100,2),(10000,200))
        self.assertEqual(pnl.settlement(10000,None,'cashed_out',70,1),(7000,100))
        self.assertEqual(pnl.settlement(10000,None,'lost',None,1),(0,100))
        with self.assertRaises(ValueError):pnl.settlement(10000,None,'open',0)
        with self.assertRaises(ValueError):pnl.settlement(10000,'0','won')

    def test_settlement_correction_replaces_the_payout_and_preserves_audit_history(self):
        self.sample();won=next(r for r in self.ledger.records() if r.get('status')=='won')
        self.ledger.write('settle',dict(id=won['id'],status='lost',settled_at='2025-10-02',fees=0),uuid4().hex)
        result=pnl.history(self.ledger.records())
        self.assertEqual((result['cash'],result['pnl']),(97400,-15100))
        self.assertEqual(len(result['bets']),3)
        with self.ledger.connect() as db:
            before=db.execute('SELECT before_json FROM revisions WHERE record_id=? AND before_json IS NOT NULL',(won['id'],)).fetchone()
        self.assertIn('"status": "won"',before[0])

    def test_duplicate_parallel_requests_do_not_double_count(self):
        token=uuid4().hex
        with ThreadPoolExecutor(max_workers=2) as pool:
            requests=[pool.submit(self.write,bet(),token) for _ in range(2)]
            self.assertEqual(requests[0].result(),requests[1].result())
        self.assertEqual(len(self.ledger.records()),1)
        self.assertEqual(pnl.history(self.ledger.records())['open_stake'],10000)
        different=bet();different['stake']=200
        with self.assertRaises(ValueError):self.write(different,token)

    def test_export_reimports_idempotently_and_can_restore_another_ledger(self):
        self.sample();records=self.ledger.records();csv=pnl.csv_text(records);rows=pnl.parse_csv(csv)
        result=self.ledger.write('import',rows,uuid4().hex)
        self.assertEqual((result['added'],result['skipped']),(0,len(records)))
        restored=pnl.Ledger(self.ledger.path.with_name('restored.sqlite3'))
        restored.write('import',rows,uuid4().hex)
        for key in ['cash','bankroll','pnl','open_stake']:
            self.assertEqual(pnl.history(restored.records())[key],pnl.history(records)[key])

    def test_invalid_rows_and_conflicting_external_ids_roll_back_the_whole_import(self):
        row=bet();row['external_id']='bet-1'
        self.ledger.write('import',[row],uuid4().hex)
        other=deepcopy(row);other.update(external_id='bet-2')
        conflict=deepcopy(row);conflict['stake']=200
        with self.assertRaises(ValueError):self.ledger.write('import',[other,conflict],uuid4().hex)
        self.assertEqual(len(self.ledger.records()),1)
        bad=deepcopy(other);bad['stake']='1.001'
        with self.assertRaises(ValueError):self.ledger.write('import',[other,bad],uuid4().hex)
        self.assertEqual(len(self.ledger.records()),1)
        self.write(dict(record_type='opening',account='FanDuel',amount=100))
        with self.assertRaises(ValueError):self.write(dict(record_type='opening',account='FanDuel',amount=100))

    def test_statement_columns_negative_debits_and_net_profit_are_explicitly_normalized(self):
        source='Bet ID,Date Placed,Date Settled,Selection,Bet Amount,Odds,Result,Net Profit,Commission\nb1,10/01/2025 12:00,10/02/2025 12:00,Team A,"($100.00)",-110,Win,$89.00,($1.00)\n'
        columns,rows=pnl.statement_rows(source);mapping=pnl.column_mapping(columns)
        normalized=pnl.mapped_statement(rows,mapping,'FanDuel',basis='net',date_format='us-minute',debits=True)
        self.assertEqual(normalized[0]['stake'],'100.00');self.assertEqual(normalized[0]['gross_return'],'190.00')
        self.ledger.write('import',normalized,uuid4().hex)
        self.assertEqual(pnl.history(self.ledger.records())['pnl'],8900)
        with self.assertRaises(ValueError):pnl.mapped_statement(rows,mapping,'FanDuel',basis=None)
        with self.assertRaises(ValueError):pnl.mapped_statement(rows,mapping,'FanDuel',basis='gross',date_format='us-minute',debits=False)

    def test_pending_exchange_fees_debit_cash_immediately_and_zero_profit_is_not_a_payout(self):
        self.write(dict(record_type='opening',account='Kalshi',amount=100,placed_at='2025-01-01'))
        columns,rows=pnl.statement_rows('ID,Date,Description,Cost,Fees,Status,Profit\nx1,2025-10-01,Team A wins,-40,-1.25,Pending,0\n')
        mapped=pnl.mapped_statement(rows,pnl.column_mapping(columns),'Kalshi',basis='net',debits=True,fees_at='placement')
        self.ledger.write('import',mapped,uuid4().hex)
        result=pnl.history(self.ledger.records())
        self.assertEqual((result['cash'],result['bankroll'],result['pnl']),(5875,9875,-125));self.assertIsNone(result['roi'])
        recorded=result['bets'][0]
        self.ledger.write('settle',dict(id=recorded['id'],status='won',settled_at='2025-10-02',gross_return=100,fees=2),uuid4().hex)
        result=pnl.history(self.ledger.records())
        self.assertEqual((result['cash'],result['pnl']),(15675,5675));self.assertEqual(result['roi'],5675/4000)

    def test_validation_rejects_invalid_money_dates_currencies_and_outcomes(self):
        for change in [dict(stake='NaN'),dict(stake='-1'),dict(stake='1.001'),dict(currency='EUR'),dict(american_odds=0),dict(description='')]:
            values=bet();values.update(change)
            with self.assertRaises(ValueError):self.write(values)
        invalid=bet();invalid.update(status='won',settled_at='2025-01-01')
        with self.assertRaises(ValueError):self.write(invalid)
        with self.assertRaises(ValueError):pnl.stamp('2026-11-01T01:30:00')
        self.assertEqual(pnl.stamp('2026-11-01T01:30:00-05:00'),'2026-11-01T06:30:00.000000+00:00')
        self.assertEqual(self.ledger.records(),[])

    def test_tab_order_empty_state_visibility_and_account_scopes(self):
        app,cb=self.app()
        tabs=next(c for c in components(app.layout) if getattr(c,'id',None)=='sport')
        self.assertEqual([c.label for c in tabs.children][-2:],['Strategy & Research','P&L History'])
        self.assertEqual(cb['restore_game_route']('#pnl-history'),('PNL','pnl'))
        self.assertEqual(cb['in_game_supported_page']('NBA','pnl'),'historical')
        for page in ['historical','market','backtesting','information']:
            navigation=cb['navigate'](page,'PNL')
            self.assertEqual(navigation[0],{'display':'none'});self.assertEqual(navigation[1],{'display':'none'});self.assertTrue(navigation[3]);self.assertEqual(navigation[-1],{'display':'none'})
        empty=cb['pnl_history']('PNL',None,'__all__',0)
        self.assertEqual(empty[2],[]);self.assertIn('No history',empty[3])
        self.assertNotIn('$0.00',str(empty[0]))
        with self.assertRaises(PreventUpdate):cb['pnl_history']('NBA',None,'__all__',0)
        self.write(bet());other=bet();other.update(account='Kalshi',stake=40);self.write(other)
        self.assertEqual(pnl.history(self.ledger.records(),'fanduel')['open_stake'],10000)
        self.assertEqual(pnl.history(self.ledger.records(),'kalshi')['open_stake'],4000)

    def test_csv_import_and_separate_profit_chart_are_removed_from_the_page(self):
        app, cb = self.app()
        ids = {c.id for c in components(app.layout) if isinstance(getattr(c, 'id', None), str)}
        self.assertNotIn('pnl-upload', ids)
        self.assertNotIn('pnl-profit-chart', ids)
        self.assertNotIn('pnl-events', ids)
        self.assertIn('pnl-bets', ids)
        self.assertIn('pnl-export', ids)
        self.assertNotIn('pnl_preview', cb)

    def test_http_save_and_history_callbacks_serialize_and_do_not_touch_real_accounts(self):
        app,cb=self.app()
        fields={c.id:c for c in components(app.layout) if isinstance(getattr(c,'id',None),str)}
        values={key:getattr(component,'value',None) for key,component in fields.items()}
        values.update({'sport':'PNL','pnl-token':uuid4().hex,'pnl-cash-save':1,'pnl-cash-account':'FanDuel','pnl-cash-kind':'opening',
            'pnl-cash-amount':1000,'pnl-cash-at':'2025-01-01','pnl-cash-notes':'Starting recorded balance','pnl-add':0,'pnl-settle':0,
            'pnl-revision':None,'pnl-refresh':0,'pnl-account':'__all__'})
        with app.server.test_client() as client:
            for name,changed in [('pnl_save','pnl-cash-save.n_clicks'),('pnl_save','pnl-add.n_clicks'),('pnl_history','pnl-revision.data')]:
                if changed=='pnl-add.n_clicks':
                    values.update({'pnl-add':1,'pnl-cash-save':0,'pnl-bet-account':'FanDuel',
                        'pnl-selection':'Boston Celtics','pnl-market':'Point Spread',
                        'pnl-description':'-3.5','pnl-stake':100,'pnl-odds':150,'pnl-add-status':'won',
                        'pnl-execution-date':'2025-10-01','pnl-execution-time':'14:25',
                        'pnl-settlement-date':'2025-10-02','pnl-settlement-time':'16:15'})
                key,meta=next((key,m) for key,m in app.callback_map.items() if m.get('callback') and m['callback'].__wrapped__.__name__==name)
                response=client.post('/_dash-update-component',json=dict(output=key,outputs=[dict(id=o.component_id,property=o.component_property) for o in meta['output']],
                    inputs=[dict(**i,value=wire_value(i,values)) for i in meta['inputs']],state=[dict(**i,value=wire_value(i,values)) for i in meta['state']],changedPropIds=[changed]))
                self.assertEqual(response.status_code,200,response.get_data(as_text=True))
                result=response.get_json()['response']
                if name=='pnl_save':
                    values['pnl-revision']=result['pnl-revision']['data'];values['pnl-token']=result['pnl-token']['data']
                    self.assertIn('1 records saved',result['pnl-status']['children'])
                else:
                    self.assertNotIn('pnl-events', result)
                    self.assertIn('$1,150.00',str(result['pnl-kpis']))
                    self.assertIn('+$150.00',str(result['pnl-kpis']))
                    [displayed] = result['pnl-bet-data']['data']
                    self.assertEqual((displayed['gross_return'], displayed['pnl']), (250.0, 150.0))
                    self.assertEqual(displayed['settlement_time'], '2025-10-02 16:15:00 EDT')
                    saved = self.ledger.records()[-1]
                    self.assertEqual(saved['placed_at'], pnl.stamp('2025-10-01T14:25'))
                    self.assertEqual((saved['settled_at'], saved['gross_return']),
                                     (pnl.stamp('2025-10-02T16:15'), 25000))
                    self.assertEqual((saved['market_type'], saved['selection'], saved['market']),
                                     ('Game Outcome', 'Boston Celtics', 'Point Spread'))

    def test_manual_bet_choices_and_gross_return_use_local_data_and_ledger_rounding(self):
        from app.sections.pnl.manual_entry import timestamp
        _, cb = self.app()
        teams, selection, _, markets, market = cb['pnl_entry_options'](
            'NBA','Game Outcome','PNL','Boston Celtics','Point Spread')
        self.assertEqual((selection, market), ('Boston Celtics', 'Point Spread'))
        self.assertIn('Indiana Pacers',{item['value'] for item in teams})
        self.assertIn('Total Points',{item['value'] for item in markets})
        _, selection, _, markets, market = cb['pnl_entry_options'](
            'NBA','Player Props','PNL','Boston Celtics','Point Spread')
        self.assertEqual((selection, market), (None, None))
        self.assertTrue({'Player Points','Rebounds','Assists'} <= {item['value'] for item in markets})
        self.assertEqual(cb['pnl_default_return'](10,-110,'won')[0],'19.09')
        self.assertEqual(cb['pnl_default_return'](10,150,'lost')[0],'0.00')
        self.assertEqual(timestamp('Settlement Timestamp','2026-11-01','01:30-05:00'),
                         pnl.stamp('2026-11-01T01:30-05:00'))
        with self.assertRaises(ValueError):
            timestamp('Execution Timestamp','2026-11-01','01:30')

    def test_kalshi_sync_signs_read_requests_and_reconciles_live_and_archived_positions(self):
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import ed25519, padding, rsa
        from urllib.parse import urlsplit

        def position(ticker, realized, fees, exposure, day=1):
            return dict(ticker=ticker, exchange_index=0, last_updated_ts=f'2026-12-{day:02d}T10:00:00Z',
                        realized_pnl_dollars=realized, fees_paid_dollars=fees, market_exposure_dollars=exposure)

        live = [position('ACTIVE', '6.0125', '0.4625', '21.3456'), position('ARCHIVED', '100', '20', '1')]
        more_live = [position('EXITED', '-4.0024', '0.1976', '0')]
        archive = [position('ARCHIVED', '12.5002', '0.7502', '0', day=2)]
        responses = {
            ('/portfolio/positions', None): dict(market_positions=live, cursor='next'),
            ('/portfolio/positions', 'next'): dict(market_positions=more_live, cursor=''),
            ('/historical/positions', None): dict(market_positions=archive, cursor=''),
            ('/portfolio/fills', None): dict(fills=[], cursor='next'),
            ('/portfolio/fills', 'next'): dict(fills=[]),
            ('/historical/fills', None): dict(fills=[]),
            ('/portfolio/settlements', None): dict(settlements=[]),
            ('/historical/markets', None): dict(markets=[dict(ticker='ARCHIVED', settlement_ts='2026-12-02T09:00:00Z')]),
            ('/portfolio/deposits', None): dict(deposits=[]),
            ('/portfolio/withdrawals', None): dict(withdrawals=[]),
            ('/portfolio/credit_history', None): dict(credits=[]),
            ('/portfolio/balance', None): dict(balance_dollars='120.3100'),
        }
        rsa_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        rsa_hash = hashes.SHA256()
        rsa_padding = padding.PSS(mgf=padding.MGF1(rsa_hash), salt_length=padding.PSS.DIGEST_LENGTH)
        for private_key, verification_args in ((rsa_key, (rsa_padding, rsa_hash)), (ed25519.Ed25519PrivateKey.generate(), ())):
            with self.subTest(key_type=type(private_key).__name__):
                pem = self.ledger.path.with_suffix('.pem')
                pem.write_bytes(private_key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                                          serialization.NoEncryption()))
                calls = []

                @contextmanager
                def get(url, *, headers, params, timeout, allow_redirects):
                    parsed = urlsplit(url)
                    self.assertEqual(parsed.netloc, 'external-api.kalshi.com')
                    self.assertFalse(allow_redirects)
                    self.assertEqual(headers['KALSHI-ACCESS-KEY'], 'test-key-id')
                    signature = base64.b64decode(headers['KALSHI-ACCESS-SIGNATURE'])
                    message = f"{headers['KALSHI-ACCESS-TIMESTAMP']}GET{parsed.path}".encode()
                    private_key.public_key().verify(signature, message, *verification_args)
                    endpoint = parsed.path.removeprefix('/trade-api/v2')
                    if endpoint == '/portfolio/positions':
                        self.assertEqual(params['settlement_status'], 'all')
                    key = (endpoint, (params or {}).get('cursor'))
                    calls.append(key)
                    yield SimpleNamespace(status_code=200, json=lambda: responses[key])

                with patch.dict(os.environ, KALSHI_API_KEY_ID='test-key-id', KALSHI_PRIVATE_KEY_PATH=str(pem)):
                    sync = KalshiPnlSync(self.ledger)
                with patch('requests.Session.get', side_effect=get):
                    sync.sync_once()
                self.assertEqual(calls, list(responses))
                snapshot = self.ledger.kalshi_snapshots(latest_only=True)
                self.assertEqual((snapshot['cash'], snapshot['open_stake'], snapshot['realized']), (12031, 2135, 1310))
        self.assertEqual(len(self.ledger.kalshi_snapshots()), 1)

        @contextmanager
        def unauthorized(*args, **kwargs):
            yield SimpleNamespace(status_code=401)

        with patch('requests.Session.get', side_effect=unauthorized), self.assertRaisesRegex(KalshiSyncError, 'read scope'):
            sync.sync_once()
        self.assertEqual(self.ledger.kalshi_snapshots(latest_only=True), snapshot)

    def test_kalshi_snapshot_updates_are_atomic_and_keep_manual_history_accessible(self):
        manual = bet()
        manual.update(account='Kalshi', status='lost', settled_at='2025-10-02')
        self.write(manual)
        self.sample()
        first, second, third, fourth = (pnl.stamp(f'2026-12-02T12:{i:02d}:00Z') for i in range(4))
        self.ledger.save_kalshi_snapshot(first, 18042, 355, 1390)
        self.ledger.save_kalshi_snapshot(second, 17000, 947, 1455)
        self.ledger.save_kalshi_snapshot(first, 0, 0, 0)
        self.ledger.save_kalshi_snapshot(third, 18042, 355, 1390)
        self.ledger.save_kalshi_snapshot(fourth, 18042, 355, 1390)
        snapshots = self.ledger.kalshi_snapshots()
        self.assertEqual([(s['observed_at'], s['confirmed_at']) for s in snapshots],
                         [(first, first), (second, second), (third, fourth)])
        records = self.ledger.records()
        combined = pnl.history(records, '__all__', snapshots)
        direct = pnl.history(records, pnl.KALSHI_API_ACCOUNT, snapshots)
        self.assertEqual((combined['cash'], combined['open_stake'], combined['pnl']), (134442, 2855, 5290))
        self.assertEqual([e['cumulative_pnl'] for e in direct['timeline']], [1390, 1455, 1390])
        self.assertEqual(pnl.history(records, 'kalshi', snapshots)['pnl'], -10000)

    def test_opening_balances_and_backdated_transactions_feed_all_three_traces(self):
        for account, amount in [('FanDuel', 70), ('Kalshi', 125)]:
            self.write(dict(record_type='opening', account=account, amount=amount, placed_at='2026-01-01'))
        wager = bet()
        wager.update(placed_at='2026-02-01', settled_at='2026-02-03', stake=20, american_odds=150, status='won')
        self.write(wager)
        archived = (0, 'ARCHIVED')
        positions = {archived: dict(realized_pnl_dollars='1.90', last_updated_ts='2026-06-09T11:00:00Z')}
        fills = [
            dict(ticker='ARCHIVED', outcome_side='yes', action='buy', count_fp='4.00', yes_price_dollars='0.40',
                 fee_cost='0.10', created_time='2026-06-04T11:00:00Z'),
            dict(ticker='ARCHIVED', outcome_side='no', action='sell', count_fp='2.00', no_price_dollars='0.25',
                 fee_cost='0.02', created_time='2026-06-05T11:00:00Z'),
        ]
        backfill = replay_activity(fills, {}, positions, {archived}, {'ARCHIVED': pnl.stamp('2026-06-06')}, [])
        self.assertEqual(backfill['first_fill_at'], pnl.stamp('2026-06-04T11:00:00Z'))
        self.assertEqual([(e['cash'], e['open'], e['pnl']) for e in backfill['events']],
                         [(-170, 160, -10), (148, -80, 68), (200, -80, 120)])
        self.assertEqual(backfill['events'][-1]['at'], pnl.stamp('2026-06-06'))
        self.ledger.save_kalshi_snapshot(pnl.stamp('2026-06-07'), 178, 0, 178, backfill=backfill)

        _, cb = self.app()
        kpis, chart, bets, _ = cb['pnl_history']('PNL', None, '__all__', 0)
        self.assertEqual([trace.name for trace in chart.data], ['FanDuel', 'Kalshi', 'Combined'])
        self.assertEqual([trace.y[0] for trace in chart.data], [70, 125, 195])
        self.assertEqual([trace.y[-1] for trace in chart.data], [100, 1.78, 101.78])
        self.assertEqual(list(chart.data[0].y)[:3], [70, 70, 100])
        self.assertEqual([trace.customdata[-1] for trace in chart.data], [30, 1.78, 31.78])
        self.assertIn('CURRENT PORTFOLIO TOTAL', str(kpis))
        self.assertIn('TOTAL P&L', str(kpis[0]))
        self.assertIn('+$31.78', str(kpis[0]))
        self.assertEqual(bets[0]['pnl'], 30)
        events = pnl.history(self.ledger.records(), '__all__', *self.ledger.kalshi_history())['timeline']
        self.assertEqual(events[-1]['type'], 'API reconciliation')
        self.assertEqual((events[-1]['cash'], events[-1]['pnl']), (-12500, 0))

    def test_exclude_and_restore_selected_bets_recalculates_the_portfolio(self):
        self.write(dict(record_type='opening', account='FanDuel', amount=1000, placed_at='2025-09-01'))
        won = bet()
        won.update(status='won', settled_at='2025-10-02', american_odds=150, fees=1, placement_fees=2)
        self.write(won)
        pending = bet()
        pending.update(stake=40, placement_fees='.50')
        self.write(pending)
        opening, closed, opened = self.ledger.records()
        ids = [closed['id'], opened['id']]
        before = pnl.history(self.ledger.records(), 'fanduel')
        self.assertEqual(before['pnl'], 14650)
        self.assertEqual(before['open_stake'], 4000)
        with self.assertRaisesRegex(ValueError, 'could not be found'):
            self.ledger.write('set_portfolio_exclusion',
                              dict(ids=[closed['id'], opening['id']], excluded=True, account='fanduel'), 'bad-selection')
        self.assertEqual(pnl.history(self.ledger.records())['pnl'], 14650)
        app, _ = self.app()
        values = {'sport':'PNL', 'pnl-account':'fanduel', 'pnl-token':uuid4().hex, 'pnl-bets-action':1,
                  'pnl-bets-view':'included', 'pnl-bets-selection':dict(ids=ids, account='fanduel', view='included')}

        with app.server.test_client() as client:
            def post(name, trigger):
                key, meta = next((k,m) for k,m in app.callback_map.items()
                                 if m.get('callback') and m['callback'].__wrapped__.__name__ == name)
                response = client.post('/_dash-update-component',json=dict(output=key,
                    outputs=[dict(id=o.component_id,property=o.component_property) for o in meta['output']],
                    inputs=[dict(**item,value=wire_value(item,values)) for item in meta['inputs']],
                    state=[dict(**item,value=wire_value(item,values)) for item in meta['state']],changedPropIds=[trigger]))
                self.assertEqual(response.status_code,200,response.get_data(as_text=True))
                return response.get_json()['response']

            reply = post('pnl_update_portfolio', 'pnl-bets-action.n_clicks')
            self.assertIn('2 bets excluded', reply['pnl-bets-action-status']['children'])
            rendered = post('pnl_history','pnl-revision.data')
            self.assertTrue(all(row['portfolio_excluded'] for row in rendered['pnl-bet-data']['data']))
            total_card = rendered['pnl-kpis']['children'][0]
            self.assertEqual(total_card['props']['children'][1]['props']['children'], '$0.00')
            after = pnl.history(self.ledger.records(), 'fanduel')
            self.assertEqual((after['pnl'], after['open_stake'], after['cash'], after['settled']), (0, 0, 100000, 0))
            self.assertEqual([entry['type'] for entry in after['timeline']], ['opening'])
            self.assertEqual({r['id'] for r in after['excluded_bets']}, set(ids))
            csv = pnl.csv_text(self.ledger.records())
            backup = pnl.Ledger(self.ledger.path.with_name('backup.sqlite3'))
            backup.write('import', pnl.parse_csv(csv), 'backup')
            self.assertEqual(len(pnl.history(backup.records())['excluded_bets']), 2)
            self.ledger.write('import', pnl.parse_csv(pnl.csv_text(before['records'])), 'older-copy')
            self.assertEqual(pnl.history(self.ledger.records()), after)

            values.update({'pnl-bets-action':2, 'pnl-bets-view':'excluded',
                           'pnl-bets-selection':dict(ids=ids, account='fanduel', view='excluded')})
            reply = post('pnl_update_portfolio', 'pnl-bets-action.n_clicks')
            self.assertIn('2 bets restored', reply['pnl-bets-action-status']['children'])
            restored = pnl.history(self.ledger.records(), 'fanduel')
            self.assertEqual(restored, before)

    def test_kalshi_status_and_synced_history_through_dash_requests(self):
        with patch.dict(os.environ, KALSHI_API_KEY_ID='test-key-id', KALSHI_PRIVATE_KEY_PATH='configured.pem'):
            app, _ = self.app()
        observed_at = pnl.stamp('2026-12-02T12:00:00Z')
        self.ledger.save_kalshi_snapshot(observed_at, 7892, 351, -923)
        values = {'sport': 'PNL', 'pnl-account': pnl.KALSHI_API_ACCOUNT,
                  'pnl-kalshi-poll': 0, 'pnl-kalshi-sync': 1}

        def post(client, name, trigger):
            key, meta = next((k, m) for k, m in app.callback_map.items()
                             if m.get('callback') and m['callback'].__wrapped__.__name__ == name)
            response = client.post('/_dash-update-component', json=dict(
                output=key, outputs=[dict(id=o.component_id, property=o.component_property) for o in meta['output']],
                inputs=[dict(**i, value=wire_value(i, values)) for i in meta['inputs']],
                state=[dict(**s, value=wire_value(s, values)) for s in meta['state']], changedPropIds=[trigger]))
            self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
            return response.get_json()

        with app.server.test_client() as client, patch.object(app._kalshi_pnl_sync, 'request_sync') as sync:
            status = post(client, 'pnl_kalshi_status', 'pnl-kalshi-sync.n_clicks')
            sync.assert_called_once_with()
            self.assertIn('Last synced', status['response']['pnl-kalshi-status']['children'])
            values['pnl-kalshi-revision'] = status['sideUpdate']['pnl-kalshi-revision']['data']
            self.assertEqual(values['pnl-kalshi-revision'], observed_at)
            options = post(client, 'pnl_options', 'pnl-kalshi-revision.data')['response']
            self.assertIn('Kalshi (API)', str(options))
            result = post(client, 'pnl_history', 'pnl-kalshi-revision.data')['response']
            self.assertIn('-$9.23', str(result['pnl-kpis']))
            self.assertEqual(result['pnl-bet-data']['data'], [])


if __name__=='__main__':main()

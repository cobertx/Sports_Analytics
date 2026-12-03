"""Read-only Kalshi current balances and dated portfolio activity."""

import base64
from collections import defaultdict, deque
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import os
from pathlib import Path
import sqlite3
from threading import Event, Lock, Thread
import time
from urllib.parse import urlsplit

import requests

from sports_analytics import pnl
from sports_analytics.kalshi import BASE


SYNC_INTERVAL = 300


class KalshiSyncError(Exception):
    """A safe message about a failed account refresh."""


class KalshiPortfolio:
    def __init__(self, key_id, key_path, session):
        from cryptography.exceptions import UnsupportedAlgorithm
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.asymmetric import ed25519, padding, rsa
        from cryptography.hazmat.primitives.serialization import load_pem_private_key

        self.key_id = key_id
        self.session = session
        try:
            path = Path(key_path).expanduser()
            if not path.is_absolute():
                path = pnl.ROOT / path
            key = load_pem_private_key(path.read_bytes(), password=None)
        except (OSError, RuntimeError, ValueError, TypeError, UnsupportedAlgorithm):
            raise KalshiSyncError('Check KALSHI_PRIVATE_KEY_PATH and use the downloaded Kalshi PEM key.') from None
        if isinstance(key, rsa.RSAPrivateKey):
            algorithm = hashes.SHA256()
            pss = padding.PSS(mgf=padding.MGF1(algorithm), salt_length=padding.PSS.DIGEST_LENGTH)
            self.sign = lambda message: key.sign(message, pss, algorithm)
        elif isinstance(key, ed25519.Ed25519PrivateKey):
            self.sign = key.sign
        else:
            raise KalshiSyncError('Kalshi requires an RSA or Ed25519 PEM key.')

    def get(self, endpoint, params=None):
        url = BASE + endpoint
        timestamp = str(time.time_ns() // 1_000_000)
        message = f'{timestamp}GET{urlsplit(url).path}'.encode('utf-8')
        headers = {
            'KALSHI-ACCESS-KEY': self.key_id,
            'KALSHI-ACCESS-TIMESTAMP': timestamp,
            'KALSHI-ACCESS-SIGNATURE': base64.b64encode(self.sign(message)).decode('ascii'),
        }
        try:
            with self.session.get(url, headers=headers, params=params, timeout=(5, 20), allow_redirects=False) as response:
                if response.status_code in {401, 403}:
                    raise KalshiSyncError('Kalshi rejected the connection. Check the production key ID, PEM, and read scope.')
                if response.status_code == 429:
                    raise KalshiSyncError('Kalshi rate limited the refresh. Automatic sync will try again.')
                if response.status_code != 200:
                    raise KalshiSyncError(f'Kalshi returned HTTP {response.status_code}.')
                data = response.json()
        except requests.exceptions.JSONDecodeError:
            raise KalshiSyncError('Kalshi returned an invalid portfolio response.') from None
        except requests.RequestException:
            raise KalshiSyncError('Could not reach Kalshi. Automatic sync will try again.') from None
        if not isinstance(data, dict):
            raise KalshiSyncError('Kalshi returned an invalid portfolio response.')
        return data

    def pages(self, endpoint, collection, *, limit=1000, **filters):
        params = dict(limit=limit, **filters)
        seen = set()
        while True:
            page = self.get(endpoint, params)
            rows, cursor = page.get(collection), page.get('cursor') or ''
            if not isinstance(rows, list) or not isinstance(cursor, str) or any(not isinstance(row, dict) for row in rows):
                raise KalshiSyncError(f'Kalshi returned an invalid {collection} page.')
            yield from rows
            if not cursor:
                return
            if cursor in seen:
                raise KalshiSyncError(f'Kalshi returned a repeated {collection} cursor.')
            seen.add(cursor)
            params = dict(params, cursor=cursor)

    def position_history(self):
        positions = {}
        archived = set()
        # Read live before archive to reduce the chance of missing a position in transit.
        for endpoint, filters in (('/portfolio/positions', {'settlement_status': 'all'}),
                                  ('/historical/positions', {})):
            rows = self.pages(endpoint, 'market_positions', **filters)
            for row in rows:
                key = market_key(row)
                updated = timestamp(row.get('last_updated_ts'))
                if endpoint.startswith('/historical/'):
                    archived.add(key)
                if key not in positions or updated >= timestamp(positions[key]['last_updated_ts']):
                    positions[key] = row
        return positions, archived

    def totals(self, positions):
        realized, open_stake = Decimal(0), Decimal(0)
        for row in positions.values():
            realized += amount(row.get('realized_pnl_dollars')) - amount(row.get('fees_paid_dollars'))
            open_stake += amount(row.get('market_exposure_dollars'))
        balance = self.get('/portfolio/balance')
        cash = amount(balance['balance_dollars']) if 'balance_dollars' in balance else amount(balance.get('balance')) / 100
        return tuple(cents(value) for value in (cash, open_stake, realized))

    def activity(self, positions, archived, settlement_times, market_details):
        fills = {}
        for endpoint in ('/portfolio/fills', '/historical/fills'):
            for row in self.pages(endpoint, 'fills', subaccount=0):
                identity = row.get('fill_id') or row.get('trade_id')
                if not identity:
                    raise KalshiSyncError('Kalshi returned a fill without an ID.')
                fills.setdefault((market_key(row), identity), row)
        settlements = {market_key(row): row for row in self.pages('/portfolio/settlements', 'settlements', subaccount=0)}
        # Closed markets can leave live settlement history. Use their published
        # settlement times and the account's archived realized P&L.
        missing = sorted({key[1] for key in archived - settlements.keys()} - settlement_times.keys())
        for start in range(0, len(missing), 25):
            batch = missing[start:start + 25]
            for row in self.pages('/historical/markets', 'markets', limit=100, tickers=','.join(batch)):
                market_details[market_key(row)] = row
                if row.get('settlement_ts'):
                    settlement_times[market_key(row)[1]] = timestamp(row['settlement_ts'])
        # Titles and contract outcomes improve Bet History. A market that can no
        # longer be looked up still has a ticker and authenticated fill data.
        missing = sorted({key[1] for key, _ in fills if key not in market_details})
        for start in range(0, len(missing), 50):
            try:
                batch = missing[start:start + 50]
                for row in self.pages('/markets', 'markets', limit=100, tickers=','.join(batch)):
                    market_details[market_key(row)] = row
            except KalshiSyncError:
                break
        funding = []
        for kind in ('deposit', 'withdrawal'):
            seen = set()
            for row in self.pages(f'/portfolio/{kind}s', f'{kind}s', limit=500):
                if row['status'] != 'applied' or row['id'] in seen:
                    continue
                seen.add(row['id'])
                cash = amount(row['amount_cents']) / 100
                if kind == 'withdrawal':
                    cash = -cash
                cash -= amount(row.get('fee_cents', 0)) / 100
                funding.append((timestamp(row.get('finalized_ts') or row['created_ts']), kind, cash))
        seen_credits = set()
        for row in self.pages('/portfolio/credit_history', 'credits', limit=100):
            if row['status'] == 'applied' and row['credit_id'] not in seen_credits:
                seen_credits.add(row['credit_id'])
                funding.append((timestamp(row['created_time']), 'Credit', amount(row['amount_dollars'])))
        return replay_activity(fills.values(), settlements, positions, archived, settlement_times, funding, market_details)


def amount(value):
    try:
        result = Decimal(str(value))
        if result.is_finite():
            return result
    except InvalidOperation:
        pass
    raise KalshiSyncError('Kalshi returned an invalid dollar amount.')


def cents(value):
    return int((value * 100).quantize(Decimal(1), rounding=ROUND_HALF_UP))


def timestamp(value):
    if type(value) is int:
        value = datetime.fromtimestamp(value, timezone.utc).isoformat()
    try:
        return pnl.stamp(value, required=True)
    except ValueError:
        raise KalshiSyncError('Kalshi returned an activity record without a valid timestamp.') from None


def market_key(row):
    ticker = row.get('ticker') or row.get('market_ticker')
    index = row.get('exchange_index', 0)
    if not isinstance(ticker, str) or not ticker or type(index) is not int or index < 0:
        raise KalshiSyncError('Kalshi returned an invalid market identifier.')
    return index, ticker


@dataclass
class BetLot:
    side: str
    quantity: Decimal
    price: Decimal
    placed_at: str
    placement_fee: Decimal
    remaining: Decimal
    proceeds: Decimal = Decimal(0)
    exit_fees: Decimal = Decimal(0)
    sold: Decimal = Decimal(0)
    settled_at: str | None = None
    status: str = 'open'
    payout_known: bool = True

    def settle(self, at, payout, result):
        if payout is None:
            self.payout_known = False
        else:
            self.proceeds += payout
        self.remaining = Decimal(0)
        self.settled_at = at
        self.status = 'settled' if self.sold else result


def order_history_row(key, side, source, identity, lots, market):
    """Aggregate the order after matching its fills and exits at full precision."""
    quantity = sum(lot.quantity for lot in lots)
    remaining = sum(lot.remaining for lot in lots)
    total_stake = sum(lot.quantity * lot.price for lot in lots)
    closed_cost = sum((lot.quantity - lot.remaining) * lot.price for lot in lots)
    placement_fee = sum(lot.placement_fee for lot in lots)
    exit_fees = sum(lot.exit_fees for lot in lots)
    proceeds = sum(lot.proceeds for lot in lots)
    payout_known = all(lot.payout_known for lot in lots)
    result = {lot.status for lot in lots}
    status = 'open' if remaining else next(iter(result)) if len(result) == 1 else 'settled'
    title = market.get('title') or key[1]
    choice = market.get(f'{side}_sub_title')
    if not payout_known:
        choice = ' · '.join(filter(None, (choice, 'Kalshi reported a market-level settlement without an order-level payout.')))
    market_legs = market.get('mve_selected_legs') or []
    return dict(
        id=f'kalshi:{key[0]}:{key[1]}:{side}:{source}:{identity}',
        placed_at=min(lot.placed_at for lot in lots),
        settled_at=None if remaining else max(lot.settled_at for lot in lots),
        account='Kalshi (API)', account_key=pnl.KALSHI_API_ACCOUNT, synced=True,
        description=f'{side.title()} · {title}', market=key[1], stake=cents(total_stake),
        gross_return=cents(proceeds) if payout_known and remaining < quantity else None,
        pnl=cents(proceeds - closed_cost - placement_fee - exit_fees) if payout_known else None,
        status=status, placement_fees=cents(placement_fee), fees=cents(exit_fees), fill_count=len(lots),
        contracts=format(quantity.normalize(), 'f'), open_contracts=format(remaining.normalize(), 'f'),
        price_cents=format((100 * total_stake / quantity).quantize(Decimal('.0001')).normalize(), 'f'), notes=choice,
        legs='\n'.join(f"{leg['side'].title()} · {leg['market_ticker']}" for leg in market_legs
                       if isinstance(leg, dict) and leg.get('side') in ('yes', 'no') and leg.get('market_ticker')),
    )


def close_lots(lots, quantity, unit_proceeds, fee_per_contract, at):
    remaining, cost = quantity, Decimal(0)
    while remaining and lots:
        lot = lots[0]
        closed = min(remaining, lot.remaining)
        remaining -= closed
        cost += closed * lot.price
        lot.remaining -= closed
        lot.sold += closed
        lot.proceeds += closed * unit_proceeds
        lot.exit_fees += closed * fee_per_contract
        if not lot.remaining:
            lot.status = 'sold'
            lot.settled_at = at
            lots.popleft()
    return quantity - remaining, cost


def settle_lots(lots, at, cash, settlement, market):
    result = settlement.get('market_result') or market.get('result')
    if result in {'yes', 'no'}:
        unit = {'yes': Decimal(result == 'yes'), 'no': Decimal(result == 'no')}
    else:
        value = settlement.get('value_dollars') if result == 'scalar' else None
        try:
            if value in (None, '') and result == 'scalar' and settlement.get('value') is not None:
                value = amount(settlement['value']) / 100
            if value in (None, '') and result not in {'void', 'voided'}:
                value = market.get('settlement_value_dollars')
            yes = amount(value) if value not in (None, '') else None
        except KalshiSyncError:
            yes = None
        unit = {'yes': yes, 'no': 1 - yes} if yes is not None and 0 <= yes <= 1 else {}
    costs = sum((lot.remaining * lot.price for lot in lots), Decimal(0))
    # When the API only gives aggregate proceeds, split them only if the
    # remaining lots all share an outcome and the cash fits those contracts.
    if not unit and lots and result not in {'void', 'voided'} and len({lot.side for lot in lots}) == 1:
        quantity = sum((lot.remaining for lot in lots), Decimal(0))
        reported = settlement.get(f'{lots[0].side}_count_fp')
        if 0 <= cash <= quantity and (reported is None or amount(reported) == quantity):
            unit[lots[0].side] = cash / quantity
    for lot in lots:
        rate = unit.get(lot.side)
        status = 'won' if rate == 1 else 'lost' if rate == 0 else 'settled'
        payout = lot.remaining * rate if rate is not None else None
        if result in {'void', 'voided'} and cents(costs) == cents(cash):
            payout, status = lot.remaining * lot.price, 'void'
        lot.settle(at, payout, status)


def replay_activity(fills, settlements, positions, archived, settlement_times, funding, market_details=None):
    """Build dated changes at cost, keeping sub-cent precision until ledger output."""
    activity = [(timestamp(r.get('created_time') or r.get('ts')), 1, 'Fill', market_key(r), r) for r in fills]
    first_fill_at = min((entry[0] for entry in activity), default=None)
    activity.extend((timestamp(r['settled_time']), 2, 'Settlement', key, r) for key, r in settlements.items())
    for key in sorted(archived - settlements.keys()):
        row = positions[key]
        at = settlement_times.get(key[1]) or timestamp(row['last_updated_ts'])
        activity.append((at, 2, 'Archived settlement', key, row))
    activity.extend((at, 0, kind, None, cash) for at, kind, cash in funding)

    market_details = market_details or {}
    lots = defaultdict(deque)
    orders = defaultdict(list)
    realized = defaultdict(Decimal)
    events = []
    cash_total = exposure_total = profit_total = Decimal(0)
    for sequence, (at, order, kind, key, row) in enumerate(sorted(activity, key=lambda event: event[:2])):
        description = key[1] if key else ''
        profit = exposure = Decimal(0)
        if kind == 'Fill':
            side = row.get('outcome_side')
            if side not in {'yes', 'no'}:
                side = {'bid': 'yes', 'ask': 'no'}.get(row.get('book_side'))
            if side is None:
                side = row['side']
                if row['action'] == 'sell':
                    side = 'no' if side == 'yes' else 'yes'
            other = 'no' if side == 'yes' else 'yes'
            price = amount(row[f'{side}_price_dollars'])
            quantity = amount(row['count_fp'])
            if quantity <= 0 or not 0 <= price <= 1:
                raise KalshiSyncError('Kalshi returned an invalid fill price or quantity.')
            fee = amount(row['fee_cost'])
            fee_per_contract = fee / quantity
            closed, released = Decimal(0), Decimal(0)
            if row.get('action') != 'buy' or positions.get(key, {}).get('netting_enabled'):
                closed, released = close_lots(lots[key, other], quantity, 1 - price, fee_per_contract, at)
            opened = quantity - closed
            if opened:
                order_id = row.get('order_id')
                source = 'order' if order_id else 'fill'
                identity = order_id or row.get('fill_id') or row.get('trade_id') or f'{at}:{sequence}'
                lot = BetLot(side, opened, price, at, fee_per_contract * opened, opened)
                lots[key, side].append(lot)
                orders[key, side, source, identity].append(lot)
            proceeds = closed * (1 - price)
            realized[key] += proceeds - released
            cash = proceeds - opened * price - fee
            exposure = opened * price - released
            profit = proceeds - released - fee
        elif order == 2:
            held = [lot for side in ('yes', 'no') for lot in lots.pop((key, side), ())]
            cost = sum((lot.remaining * lot.price for lot in held), Decimal(0))
            if kind == 'Archived settlement':
                cash = amount(row['realized_pnl_dollars']) - realized[key] + cost
                if key[1] not in settlement_times:
                    description += ' (position update time)'
            else:
                cash = amount(row['revenue_dollars']) if 'revenue_dollars' in row else amount(row['revenue']) / 100
            settle_lots(held, at, cash, row, market_details.get(key, {}))
            exposure = -cost
            profit = cash - cost
        else:
            cash = row
        next_cash, next_exposure, next_profit = cash_total + cash, exposure_total + exposure, profit_total + profit
        deltas = cents(next_cash) - cents(cash_total), cents(next_exposure) - cents(exposure_total), cents(next_profit) - cents(profit_total)
        if any(deltas):
            events.append(dict(at=at, order=order + 3, account='Kalshi', type=kind,
                               description=description, cash=deltas[0], open=deltas[1], pnl=deltas[2]))
        cash_total, exposure_total, profit_total = next_cash, next_exposure, next_profit
    return dict(events=events, first_fill_at=first_fill_at,
                bets=[order_history_row(key, side, source, identity, opened, market_details.get(key, {}))
                      for (key, side, source, identity), opened in orders.items()])


class KalshiPnlSync:
    def __init__(self, ledger):
        self.ledger = ledger
        self.key_id = os.environ.get('KALSHI_API_KEY_ID', '').strip()
        self.key_path = os.environ.get('KALSHI_PRIVATE_KEY_PATH', '').strip()
        self.configured = bool(self.key_id and self.key_path)
        self._running = False
        self._error = ''
        self._worker = None
        self._wake = Event()
        self._lock = Lock()
        self._settlement_times = {}
        self._market_details = {}

    def start(self):
        with self._lock:
            if self.configured and self._worker is None:
                self._running = True
                self._worker = Thread(target=self._run, name='kalshi-pnl-sync', daemon=True)
                self._worker.start()

    def request_sync(self):
        self.start()
        with self._lock:
            if self.configured and not self._running:
                self._running = True
                self._wake.set()

    def status(self):
        with self._lock:
            return self._running, self._error

    def _run(self):
        while True:
            with self._lock:
                self._wake.clear()
                self._running = True
            error = ''
            try:
                self.sync_once()
            except KalshiSyncError as exc:
                error = str(exc)
            except ImportError:
                error = 'Install the dashboard requirements to enable Kalshi signing.'
            except ArithmeticError:
                error = 'Kalshi returned a dollar amount outside the ledger range.'
            except sqlite3.Error:
                error = 'Could not save Kalshi P&L. Automatic sync will try again.'
            with self._lock:
                self._error = error
                self._running = False
            self._wake.wait(SYNC_INTERVAL)

    def sync_once(self):
        backfill = None
        error = None
        with requests.Session() as session:
            portfolio = KalshiPortfolio(self.key_id, self.key_path, session)
            positions, archived = portfolio.position_history()
            try:
                backfill = portfolio.activity(positions, archived, self._settlement_times, self._market_details)
            except KalshiSyncError as exc:
                error = KalshiSyncError(f'Historical activity could not refresh. {exc}')
            except (KeyError, TypeError, ValueError, OverflowError):
                error = KalshiSyncError('Kalshi returned an invalid historical activity record.')
            totals = portfolio.totals(positions)
            observed_at = pnl.stamp()
        self.ledger.save_kalshi_snapshot(observed_at, *totals, backfill=backfill)
        if error:
            raise error

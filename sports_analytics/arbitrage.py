"""Cross-provider completed-game hedges using quoted prices and whole-share sizing."""

from collections import defaultdict
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_CEILING, ROUND_FLOOR
import re

from app.sections.exchanges.kalshi_view import team_identity
from app.sections.markets.prompt_history import exchange_target
from sports_analytics.filter_jobs import request_key
from sports_analytics.kalshi import parse_time
from sports_analytics.nfl_markets import SPORTSBOOKS


CENT = Decimal('.01')
ONE = Decimal(1)
ZERO = Decimal(0)
FEES = {'Kalshi': Decimal('.07'), 'Polymarket': Decimal('.05')}
PERIOD_RULE = re.compile(r'\b(?:protected|regulation[ -]only|first half|second half|quarter|excluding overtime|overtime is not included)\b', re.I)


def number(value):
    try:
        amount = Decimal(str(value))
        return amount if amount.is_finite() else None
    except (TypeError, InvalidOperation, ValueError):
        return None


def cents(value, rounding):
    return value.quantize(CENT, rounding=rounding)


def cutoff(line, compare):
    """Express an integer score as either at least the boundary or below it."""
    if compare in {'gt', 'le'}:
        return int(line.to_integral_value(rounding=ROUND_FLOOR)) + 1, compare == 'gt'
    if compare in {'ge', 'lt'}:
        return int(line.to_integral_value(rounding=ROUND_CEILING)), compare == 'ge'
    return None


def market_side(kind, line, compare, team, teams, sport):
    if kind in {'moneyline', 'spread'} and team not in teams:
        return None
    if kind == 'moneyline':
        # An NFL tie can settle as a refund or a fractional/losing contract.
        if sport == 'NFL':
            return None
        return ('Moneyline', ZERO), (team == teams[0]) == (compare == 'gt')
    result = cutoff(line, compare)
    if result is None:
        return None
    boundary, higher = result
    if kind == 'spread' and team == teams[1]:
        boundary, higher = 1 - boundary, not higher
    return ('Point spread' if kind == 'spread' else 'Game total', Decimal(boundary) - Decimal('.5')), higher


def sportsbook_leg(provider, row, snapshot, teams, sport):
    key, label = row.get('market_key'), row.get('market')
    price = number(row.get('odds'))
    if price is None or abs(price) < 100:
        return None
    line = number(row.get('line'))
    if key in {'alternate_spreads', 'spreads'}:
        kind = 'moneyline' if line == 0 and label == 'Moneyline' else 'spread'
        side = row.get('selection')
        if not isinstance(side, str) or line is None or (kind == 'spread' and abs(line) % ONE != Decimal('.5')):
            return None
        team = team_identity(side, sport)['name']
        market = market_side(kind, -line, 'gt', team, teams, sport)
    elif key in {'alternate_totals', 'totals'}:
        side = row.get('selection')
        if side not in {'Over', 'Under'} or line is None or line % ONE != Decimal('.5'):
            return None
        market = market_side('total', line, 'gt' if side == 'Over' else 'lt', None, teams, sport)
    else:
        return None
    if market is None:
        return None
    multiplier = ONE + (price / 100 if price > 0 else Decimal(100) / -price)
    stamps = [parse_time(snapshot.get('pulled_at')), parse_time(row.get('updated'))]
    stamps = [stamp for stamp in stamps if stamp is not None]
    if not stamps:
        return None
    label = str(label or market[0][0])
    return market, dict(provider=provider, price=str(price), cost=str(ONE / multiplier), fee_rate='0',
                        units=None, min_units=None, timestamp=min(stamps).isoformat(), label=label)


def exchange_market(provider, row, snapshot, side, teams, sport):
    if not all(isinstance(row.get(key), str) for key in ('event_ticker', 'title', 'rules_primary', 'yes_label', 'no_label')):
        return None
    rules = row['rules_primary']
    if not rules.strip() or PERIOD_RULE.search(row['title'] + ' ' + rules):
        return None
    if provider == 'Kalshi':
        if row.get('market_type') not in {None, 'binary'} or row.get('cap_strike') is not None:
            return None
        family = row['event_ticker'].split('-', 1)[0].removeprefix('KX' + sport)
        kind = {'GAME': 'moneyline', 'SPREAD': 'spread', 'TOTAL': 'total', 'TOTALPRECISE': 'total'}.get(family)
        if not kind:
            return None
        if family == 'TOTALPRECISE':
            row = {**row, 'event_ticker': row['event_ticker'].replace('TOTALPRECISE-', 'TOTAL-', 1)}
    else:
        kind = {'moneyline': 'moneyline', 'spreads': 'spread', 'totals': 'total'}.get(row.get('sports_market_type'))
        if not kind:
            return None
        labels = [row[side + '_label'] for side in ('yes', 'no')]
        if kind == 'total' and set(labels) != {'Over', 'Under'}:
            return None
        if kind != 'total' and {team_identity(label, sport)['name'] for label in labels} != set(teams):
            return None
    target = exchange_target(snapshot, row, provider, side)
    if not target or target.get('compare') not in {'gt', 'ge', 'lt', 'le'}:
        return None
    line = number(target.get('line'))
    if line is None or (provider == 'Polymarket' and kind != 'moneyline' and abs(line) % ONE != Decimal('.5')):
        return None
    return market_side(kind, line, target['compare'], target['name'], teams, sport)


def exchange_leg(provider, row, snapshot, side, teams, sport, start):
    status = str(row.get('status') or '').lower()
    if (provider == 'Kalshi' and status not in {'active', 'open'}) or (provider == 'Polymarket' and row.get('tradable') is not True):
        return None
    closed = parse_time(row.get('close_time'))
    stamp = parse_time(snapshot.get('fetched_at'))
    if stamp is None or (closed and closed <= stamp):
        return None
    # The order book timestamp can precede the HTTP retrieval timestamp.
    timestamp = row.get(side + '_book_timestamp')
    if provider == 'Polymarket' and timestamp:
        book_time = parse_time(timestamp)
        if book_time is None and str(timestamp).isdigit():
            try:
                book_time = datetime.fromtimestamp(int(timestamp) / 1000, timezone.utc)
            except (ValueError, OverflowError, OSError):
                return None
        if book_time is not None:
            stamp = min(stamp, book_time)
    if stamp >= start:
        return None
    price = number(row.get(side + '_ask'))
    if number(row.get('notional')) != ONE or price is None or not ZERO < price < ONE:
        return None
    size = number(row.get(side + '_ask_size'))
    if size is None and provider == 'Kalshi':
        opposite = 'no' if side == 'yes' else 'yes'
        bid = number(row.get(opposite + '_bid'))
        if bid is not None and price + bid == ONE:
            size = number(row.get(opposite + '_bid_size'))
    minimum = number(row.get(side + '_min_order_size')) or ONE
    if size is None or size < max(ONE, minimum):
        return None
    units = int(size.to_integral_value(rounding=ROUND_FLOOR))
    min_units = max(1, int(minimum.to_integral_value(rounding=ROUND_CEILING)))
    fee_rate = number(row.get('fee_rate'))
    if fee_rate is None:
        fee_rate = FEES[provider]
    if not ZERO <= fee_rate <= ONE or units < min_units or row.get('fee_exponent') not in {None, 1, 1.0}:
        return None
    market = exchange_market(provider, row, snapshot, side, teams, sport)
    if market is None:
        return None
    label = ('Buy ' + side.title() + ' · ' + row['title'] if provider == 'Kalshi' else 'Buy ' + row[side + '_label'] + ' · ' + row['title'])
    return market, dict(provider=provider, price=str(price), cost=str(price), fee_rate=str(fee_rate), units=units,
                        min_units=min_units, timestamp=stamp.isoformat(), label=label, market_id=str(row.get('ticker') or ''))


def unit_cost(leg):
    price = Decimal(leg['cost'])
    return price + Decimal(leg['fee_rate']) * price * (ONE - price)


def market_label(key, teams):
    kind, line = key
    if kind == 'Game total':
        return f'Game total {line:g}', [f'Over {line:g}', f'Under {line:g}']
    if kind == 'Point spread':
        return f'{teams[0]} {-line:+g}', [f'{teams[0]} {-line:+g}', f'{teams[1]} {line:+g}']
    return kind, list(teams)


def recent(legs, now):
    timestamps = [parse_time(leg['timestamp']) for leg in legs]
    ages = [(now - stamp).total_seconds() for stamp in timestamps]
    return all(0 <= age <= 300 for age in ages) and max(ages) - min(ages) <= 120


def scan(bundle, now=None):
    now = now or datetime.now(timezone.utc)
    game, sport = bundle['game'], bundle['sport']
    start = parse_time(game.get('start'))
    if start is None or now >= start:
        return [], 0
    teams = [team_identity(game[side]['name'], sport)['name'] for side in ('home', 'away')]
    if len(set(teams)) != 2:
        return [], 0
    buckets = defaultdict(dict)
    for provider, source in bundle['providers'].items():
        snapshot = source.get('snapshot')
        if not snapshot or provider not in {*SPORTSBOOKS, *FEES}:
            continue
        context = {**snapshot, 'game': source.get('game')}
        for row in snapshot['rows']:
            candidates = [sportsbook_leg(provider, row, snapshot, teams, sport)] if provider in SPORTSBOOKS else [
                exchange_leg(provider, row, context, side, teams, sport, start) for side in ('yes', 'no')]
            for candidate in candidates:
                if candidate is None:
                    continue
                (key, higher), leg = candidate
                if parse_time(leg['timestamp']) >= start:
                    continue
                slot = buckets[key, higher]
                previous = slot.get(provider)
                quality = (not recent([leg], now), unit_cost(leg), -(leg['units'] or 0))
                if previous is None or quality < (not recent([previous], now), unit_cost(previous), -(previous['units'] or 0)):
                    slot[provider] = leg
    opportunities = []
    compared = 0
    for (key, higher), first_options in list(buckets.items()):
        if not higher:
            continue
        for first in first_options.values():
            for second in buckets.get((key, False), {}).values():
                if first['provider'] == second['provider']:
                    continue
                compared += 1
                cost = unit_cost(first) + unit_cost(second)
                if cost >= ONE:
                    continue
                label, outcomes = market_label(key, teams)
                legs = [{**leg, 'outcome': outcome} for leg, outcome in zip((first, second), outcomes)]
                opportunities.append(dict(id=request_key([bundle['id'], label, legs]), market=label, legs=legs,
                                          roi=float(ONE / cost - ONE), recent=recent(legs, now)))
    return sorted(opportunities, key=lambda row: (not row['recent'], -row['roi'], row['market'])), compared


def plan_leg(leg, amount):
    price = Decimal(leg['cost'])
    if leg['units'] is None:
        return dict(stake=amount, fees=ZERO, spend=amount, payout=cents(amount / price, ROUND_FLOOR), quantity=None)
    cash = amount * price
    fee = cents(amount * unit_cost(leg), ROUND_CEILING) - cash
    return dict(stake=cash, fees=fee, spend=cash + fee, payout=Decimal(amount), quantity=amount)


def allocation(opportunity, capital):
    """Size both sides within the budget and quoted depth, with conservative cash rounding."""
    budget = number(capital)
    if budget is None or budget <= 0:
        return None
    try:
        budget = cents(budget, ROUND_FLOOR)
    except InvalidOperation:
        return None
    legs = opportunity['legs']
    contracts = [leg for leg in legs if leg['units'] is not None]

    def score(plans):
        spend = sum(leg['spend'] for leg in plans)
        if spend > budget or any(leg['stake'] <= 0 for leg in plans):
            return None
        payout = min(leg['payout'] for leg in plans)
        return dict(legs=plans, spent=spend, unallocated=budget-spend, payout=payout, profit=payout-spend)

    if not contracts:
        ideal = budget * unit_cost(legs[0]) / sum(unit_cost(leg) for leg in legs)
        candidates = [score([plan_leg(legs[0], first), plan_leg(legs[1], budget-first)])
                      for first in (cents(ideal, ROUND_FLOOR), cents(ideal, ROUND_CEILING))]
    else:
        def plans(quantity, rounding):
            return [plan_leg(leg, quantity if leg['units'] is not None else cents(quantity*unit_cost(leg), rounding)) for leg in legs]

        minimum = max(leg['min_units'] for leg in contracts)
        low, high = minimum, min(leg['units'] for leg in contracts)
        upper = high
        while low <= high:
            quantity = (low + high) // 2
            if sum(leg['spend'] for leg in plans(quantity, ROUND_FLOOR)) <= budget:
                low = quantity + 1
            else:
                high = quantity - 1
        if high < minimum:
            return None
        candidates = [score(plans(quantity, rounding)) for quantity in range(max(minimum, high-2), min(high, upper)+1)
                      for rounding in (ROUND_FLOOR, ROUND_CEILING)]
    return max((plan for plan in candidates if plan is not None), key=lambda plan: plan['profit'], default=None)

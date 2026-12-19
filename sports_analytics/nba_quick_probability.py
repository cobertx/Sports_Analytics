"""NBA FanDuel Quick Filtering only. No fitting, I/O or changes to base forecasts."""
import math

from .nba_markets import NBA_MARKETS


POLICY = 'nba-fanduel-midpoint-v1'
EXPLANATION = ('NBA FanDuel half-point spreads, totals and player Overs use the midpoint between '
               'the lowest model estimate and the quoted implied probability when the model is higher. '
               'The price includes bookmaker margin. Both thresholds use the resulting probability and edge. '
               'Individual method estimates are unchanged.')


def supported(row):
    """Only the half-point lines and Over milestones covered by the replay."""
    line = row.get('line')
    if not isinstance(line, (int, float)) or not math.isfinite(line) or line % 1 != .5:
        return False
    market = row['market_key']
    return (market in ('alternate_spreads', 'alternate_totals')
            or (market in NBA_MARKETS and market.startswith('player_') and row['selection'] == 'Over'))


def adjusted_probability(lowest, implied):
    """Shrink a positive gap only. The quoted price includes the book's margin."""
    return (lowest + implied) / 2 if lowest > implied else lowest


def adjust(item, row):
    """Update a new consensus record, leaving each method and quote unchanged."""
    if not supported(row) or item.get('probability_policy') == POLICY:
        return
    raw, implied = item['probability'], item['implied']
    probability = adjusted_probability(raw, implied)
    item.update(probability_policy=POLICY, raw_probability=raw,
                probability=probability, edge=probability-implied)

"""NBA FanDuel Quick Filtering labels and legacy midpoint replay helpers."""
import math

from .nba_markets import NBA_MARKETS


FORECAST_POLICY = 'nba-forecast-v2'
EXPLANATION = ('Filter probability uses the selected forecast, or the lowest forecast when several methods '
               'are selected. Edge is the difference from market implied probability in percentage points.')

# Older saved results and the optional audit replay use this tag.
POLICY = 'nba-fanduel-midpoint-v1'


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

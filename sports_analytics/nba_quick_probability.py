"""NBA Quick Filtering probability rules and legacy midpoint replay helpers."""
import math

from .nba_markets import NBA_MARKETS


FORECAST_POLICY = 'nba-forecast-v2'
CALIBRATED = 'nba-validated-temperature-v1'
REFERENCE = dict(probability=.75, edge=.01)
EXPLANATION = ('Filtering starts with the lowest forecast among the selected methods. A calibration label indicates a reduction '
               'supported by earlier results. Edge compares the filter probability with the quoted price in percentage points.')

# Older saved results and the optional audit replay use this tag.
POLICY = 'nba-fanduel-midpoint-v1'


def in_scope(criteria):
    return all(criteria.get(key, -1) >= value for key, value in REFERENCE.items())


def apply_calibration(ranked, items, history, provider, criteria):
    """One correction to the raw minimum, then recheck both strict thresholds."""
    if ranked.get('custom_criteria') or not in_scope(criteria):
        return
    fits = {(entry['group'], entry['methods']): entry['calibration']
            for entry in history if entry.get('calibration')}
    if not fits:
        return
    from app.sections.markets.market_view import criteria_match
    from models.Game_Outcome.PPP.PPP import fair_american_odds
    from models.selection_calibration import scale_probability
    from .nba_quick_audit import market_group

    removed = set()
    for item in items:
        if item.get('probability_policy') or not item.get('estimates'):
            continue
        family = market_group(item.get('target') or item.get('row') or {})
        methods = ', '.join(sorted(e['method'] for e in item['estimates']))
        fit = fits.get((family, methods))
        if not fit:
            continue
        raw = item['probability']
        probability = scale_probability(raw, fit['slope'])
        edge = probability - item['implied']
        item.update(probability_policy=CALIBRATED, raw_probability=raw, calibration=fit,
                    probability=probability, edge=edge, model_odds=fair_american_odds(probability))
        counts = ranked.setdefault('calibration_counts', {}).setdefault(provider, dict(checked=0, excluded=0))
        counts['checked'] += 1
        if not criteria_match(probability, edge, criteria):
            removed.add(id(item))
            ranked.setdefault('calibration_excluded', []).append(item)
            counts['excluded'] += 1
    if provider in ranked.get('calibration_counts', {}):
        ranked['matches'] = [item for item in ranked['matches'] if id(item) not in removed]
        first, second = ('probability', 'edge') if ranked.get('probability_first') else ('edge', 'probability')
        ranked['matches'].sort(key=lambda item: (-item[first], -item[second]))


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

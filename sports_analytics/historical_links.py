"""Market-to-history links and exact, recorded-statistic selection helpers."""

import re
import math
import unicodedata
from urllib.parse import parse_qs, urlencode

import pandas as pd

from models.Player_Stats.Weighted_Historical_Performance.markets import stat_spec
from .display_time import EASTERN, eastern_datetime
from .nba_markets import NBA_TEAM_CODES
from .nfl_markets import NFL_TEAM_CODES


NBA_COMBINATIONS = {
    "points_assists": ("pts", "ast"),
    "points_rebounds": ("pts", "reb"),
    "rebounds_assists": ("reb", "ast"),
    "points_rebounds_assists": ("pts", "reb", "ast"),
}


def history_href(sport, kind, name, market="", snapshot=None, *, prompt=None):
    parameters = dict(sport=sport, name=name, market=market)
    stamp = (snapshot or {}).get("commence_time") or ((snapshot or {}).get("game") or {}).get("start")
    if stamp:
        try:
            day = eastern_datetime(stamp)
            # January football and spring NBA games belong to the prior starting year.
            parameters["season"] = day.year - (day.month < (7 if sport == "NBA" else 3))
        except (TypeError, ValueError, AttributeError, OverflowError):
            pass
    if prompt:
        parameters.update(prompt)
    return f"#historical-{kind}?" + urlencode(parameters)


def history_target(location_hash):
    path, _, query = (location_hash or "").partition("?")
    match = re.fullmatch(r"#historical-(player|team)", path)
    if not match or not query:
        return None
    values = parse_qs(query)
    if any(len(v) != 1 for v in values.values()):
        return None
    sport = values.get("sport", [""])[0]
    name = values.get("name", [""])[0]
    if sport not in {"NBA", "NFL", "NCAAF"} or not name.strip() or len(name) > 200:
        return None
    result = dict(sport=sport, kind=match[1], name=name, market=values.get("market", [""])[0])
    if 'opponent' in values:
        opponent = values['opponent'][0].strip()
        if (result['kind'] != 'team' or not opponent or len(opponent) > 200
                or opponent.casefold() == name.strip().casefold()):
            return None
        result['opponent'] = opponent
    if 'matchup_away' in values or 'matchup_home' in values:
        pair = [values.get(field, [''])[0].strip() for field in ('matchup_away', 'matchup_home')]
        if (result['kind'] != 'player' or any(not team or len(team)>200 for team in pair)
                or pair[0].casefold() == pair[1].casefold()):
            return None
        result['matchup_away'], result['matchup_home'] = pair
    if 'line' in values:
        try:line=float(values['line'][0])
        except ValueError:return None
        compare=values.get('compare',[''])[0]
        if not math.isfinite(line) or compare not in {'gt','ge','lt','le','eq','ne'}:return None
        result.update(line=line,compare=compare,push=values.get('push',['0'])[0]=='1')
    for key in ('prompt','as_of','origin','note'):
        if key in values:
            value=values[key][0]
            if len(value)>500:return None
            result[key]=value
    if result.get('as_of'):
        try:
            stamp=pd.Timestamp(result['as_of'])
            if pd.isna(stamp) or stamp.tzinfo is None:return None
        except (ValueError,TypeError):return None
    if result.get('origin') and not re.fullmatch(r'#'+sport.lower()+r'-(?:(?:draftkings-)?game-\d+|draftkings-market|betmgm-market(?:\?game=\d+)?|(?:kalshi|polymarket)-game-[A-Z0-9_.-]+)',result['origin']):
        return None
    if "season" in values:
        try:
            result["season"] = int(values["season"][0])
        except ValueError:
            return None
    return result


def game_days(frame):
    """Keep box-score calendar dates, but display real start times in Eastern time."""
    dates = pd.to_datetime(frame['event_date'], utc=True, errors='coerce', format='mixed')
    date_only = dates.eq(dates.dt.normalize())
    if 'game_id' in frame:
        # ESPN's NBA feed records actual tipoffs, including 7 pm ET (00:00 UTC).
        date_only &= ~frame.game_id.astype(str).str.startswith('espn:')
    return dates.dt.tz_convert(EASTERN).dt.date.where(~date_only, dates.dt.date)


def normalized_name(value):
    value = unicodedata.normalize("NFKD", str(value)).encode("ascii", "ignore").decode().casefold()
    # Providers disagree about punctuation and suffixes; never do fuzzy matching.
    value = re.sub(r"[^a-z0-9]", "", value)
    return re.sub(r"(?:jr|sr|iii|ii|iv)$", "", value)


def target_entity(frame, target):
    """Resolve only an unambiguous name/code, retaining the provider's ID."""
    columns = ["entity_id", "entity_name"]
    if target["kind"] == "team" and "team" in frame:
        columns.append("team")
    identities = frame[columns].drop_duplicates()
    exact = identities.loc[
        identities["entity_name"].astype(str).str.casefold().eq(target["name"].casefold()), "entity_id"
    ].unique()
    if len(exact) == 1:
        return exact[0]
    wanted = normalized_name(target["name"])
    mask = identities["entity_name"].map(normalized_name).eq(wanted)
    if target["kind"] == "team":
        codes = NBA_TEAM_CODES if target["sport"] == "NBA" else NFL_TEAM_CODES if target["sport"] == "NFL" else {}
        code = next((code for name, code in codes.items() if normalized_name(name) == wanted), target["name"])
        if "team" in identities:
            mask |= identities["team"].astype(str).str.casefold().eq(code.casefold())
        mask |= identities["entity_id"].astype(str).str.casefold().eq(code.casefold())
    matches = identities.loc[mask, "entity_id"].unique()
    return matches[0] if len(matches) == 1 else None


def matches_dataset(target, dataset):
    return bool(target and dataset and target["sport"] == dataset["sport"] and target["kind"] == dataset["kind"])


def market_metrics(frame, sport, kind):
    """Add exact sums/differences; missing components remain missing."""
    derived = {}
    if sport == "NBA" and kind == "player":
        for name, fields in NBA_COMBINATIONS.items():
            if set(fields) <= set(frame):
                derived[name] = frame[list(fields)].sum(axis=1, min_count=len(fields))
    if kind == "team":
        points = "pts" if sport == "NBA" else "pf" if sport == "NFL" else "points"
        if points in frame:
            allowed = frame["pa"] if sport == "NFL" and "pa" in frame else None
            if sport == "NCAAF" and "points_allowed" in frame:
                allowed = frame["points_allowed"]
            if sport == "NBA" and "plus_minus" in frame:
                allowed = frame[points] - frame["plus_minus"]
            if allowed is None and {"game_id", "team", "opponent"} <= set(frame):
                lookup = frame.drop_duplicates(["game_id", "team"], keep=False).set_index(["game_id", "team"])[points]
                allowed = pd.Series(lookup.reindex(pd.MultiIndex.from_arrays([frame.game_id, frame.opponent])).to_numpy(), index=frame.index)
            if allowed is not None:
                derived["scoring_margin"] = frame[points] - allowed
                derived["game_total"] = frame[points] + allowed
    return frame.assign(**derived) if derived else frame


def target_metric(target, available, frame=None):
    key = target["market"].removesuffix("_alternate")
    if target["kind"] == "team":
        candidates = (["game_total"] if key in {"totals", "alternate_totals"} else
                      ["scoring_margin"] if key in {"spreads", "alternate_spreads"} else [])
        if not candidates or 'line' not in target:
            candidates += [{'NBA':'pts','NFL':'pf','NCAAF':'points'}[target['sport']]] if 'line' in target else ["pts", "pf", "points"]
    else:
        spec = stat_spec(target["sport"], key)
        if spec and len(spec.fields) > 1:
            candidates = [key.removeprefix("player_")]
        else:
            candidates = list(spec.fields) if spec else []
        if key == 'player_pass_interceptions':
            candidates = ['passing_interceptions', 'interceptions']
        if key in {"player_anytime_td", "player_1st_td", "player_last_td", "player_tds"}:
            # Scorer-order history is not provided by a box score. Show labeled
            # touchdown counts rather than fabricate first/last scorer records.
            candidates = ["touchdowns", "receiving_tds", "rushing_tds", "special_teams_tds"]
            if 'line' in target:candidates=['touchdowns']
            if frame is not None:
                candidates = ['touchdowns'] + sorted(candidates[1:], reverse=True,
                    key=lambda field: pd.to_numeric(frame[field],errors='coerce').sum() if field in frame else -1)
    return next((name for name in candidates if name in available), None)

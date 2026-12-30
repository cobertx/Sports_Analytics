"""One recorded game per market-chart position, shared by all of its traces."""
from math import isfinite

import pandas as pd

from sports_analytics.availability_adjustment import club
from sports_analytics.data import DataSourceError, Query
from sports_analytics.display_time import eastern_datetime
from sports_analytics.historical_links import game_days
from sports_analytics.metrics import metric_label
from sports_analytics.service import DataService


_POINTS = {'NBA': 'pts', 'NFL': 'pf', 'NCAAF': 'points'}
_COMPARISON = {'gt': '>', 'ge': '≥', 'lt': '<', 'le': '≤', 'eq': '=', 'ne': '≠'}


def _number(value):
    if pd.isna(value):
        return None
    value = float(value)
    if not isfinite(value):
        return None
    return int(value) if value.is_integer() else round(value, 3)


def _scores(game, sport):
    # In the opposing schedule the plotted metric can be inverted or replaced
    # by points allowed. Use the untouched score from the original matchup.
    own = _number(getattr(game, 'scored', getattr(game, _POINTS[sport], None)))
    total = _number(getattr(game, 'game_total', None))
    if own is not None and total is not None:
        return [own, total-own]
    return None


def saved_scores(service, dataset, games, historical_frame):
    """Read an already saved team season. Player plus/minus is not a final score."""
    sport = dataset['sport']
    if sport not in {'NBA', 'NFL'} or not isinstance(service, DataService):
        return {}
    try:
        key = service.key(Query(sport, dataset['season'], 'team', dataset.get('phase', 'regular')))
        frame = historical_frame({**dataset, 'key': key, 'kind': 'team'})
    except (DataSourceError, OSError, ValueError, KeyError):
        return {}
    if not {'game_id','team','opponent','game_total'} <= set(frame):
        return {}
    matching = frame[frame.game_id.isin(games.game_id)].drop_duplicates(['game_id','team'], keep=False)
    return {(g.game_id, club(g.team,sport), club(g.opponent,sport)): _scores(g, sport)
            for g in matching.itertuples()}


def _facts(game, sport, metric, player):
    """Show the opportunities behind the selected statistic, keeping genuine zeros."""
    if sport == 'NBA':
        fields = [('pts','PTS'), ('reb','REB'), ('ast','AST')]
        if player:
            fields.insert(0, ('min','MIN'))
        if metric == 'fg3m' and player:
            fields.append(('fg3a','3PA'))
        elif metric == 'reb' and player:
            fields.extend([('oreb','OREB'), ('dreb','DREB')])
        elif player and metric in ('pts', 'points_assists', 'points_rebounds', 'points_rebounds_assists'):
            fields.append(('fga','FGA'))
        elif not player:
            fields.append(('tov','TOV'))
    elif metric.startswith('rush') or metric == 'carries':
        fields = [('carries','Carries'), ('rushing_yards','Rush yds'), ('rushing_tds','Rush TD'), ('targets','Targets')]
    elif metric.startswith('rece') or metric == 'targets':
        fields = [('targets','Targets'), ('receptions','Catches'), ('receiving_yards','Rec yds'), ('receiving_tds','Rec TD')]
    elif metric == 'touchdowns':
        fields = [('rushing_tds','Rush TD'), ('receiving_tds','Rec TD'), ('special_teams_tds','ST TD')]
    elif player and metric in ('completions','attempts','passing_yards','passing_tds','passing_interceptions','interceptions'):
        fields = [('completions','Comp'), ('attempts','Att'), ('passing_yards','Pass yds'),
                  ('passing_tds','Pass TD'), ('passing_interceptions','INT')]
    elif not player:
        fields = [('passing_yards','Pass yds'), ('rushing_yards','Rush yds'), ('turnovers','Turnovers')]
    else:
        return []
    return [(label, number) for key, label in fields if key != metric
            and (number := _number(getattr(game, key, None))) is not None]


def _injuries(game, sport, player, reports):
    if sport not in {'NBA','NFL'}:
        return None
    if player:
        report = reports.get(game.game_id)
        if not report or not report.retrieved:
            return None
        stamp = report.retrieved
        groups = [('Same position', report.out)]
    else:
        saved = reports.get(str(game.game_id))
        if not saved:
            return None
        stamp, names = saved
        groups = [(team, sorted(names.get(club(team,sport), {}).values()))
                  for team in (game.team, game.opponent)]
    return dict(at=eastern_datetime(stamp).strftime('%b %d, %H:%M %Z'), groups=groups)


def _market(target, metric, result):
    """Keep inclusive Kalshi conditions and sportsbook push rules distinct."""
    if result is None:
        return {}
    line, comparison = target['line'], target['compare']
    rule = f"{_COMPARISON[comparison]} {line:g}"
    if metric == 'scoring_margin':
        if comparison == 'gt':
            return dict(line=line, rule=rule, spread=f'{-line:+g}' if line else 'to win')
    elif comparison in ('gt', 'lt'):
        rule = f"{'Over' if comparison=='gt' else 'Under'} {line:g}"
    return dict(line=line, rule=rule)


def game_details(figure, games, history, target, metric, result, *, scores, reports,
                 participation, meetings, opposing):
    """Build hover details in plotted order, independent of the sorted game log."""
    sport = target['sport']
    player = target['kind'] == 'player'
    metric_name = metric_label(metric, sport)
    if metric == 'game_total':
        metric_name = 'Combined points'
    elif not player and metric in ('pf','pts','points'):
        metric_name = 'Team points'
    prior = set(history.game_id)
    matched = set(history.loc[meetings[1], 'game_id']) if meetings else set()
    averages = [(str(trace.meta['window']), trace.y) for trace in figure.data
                if isinstance(trace.meta, dict) and 'window' in trace.meta]
    if not player and target.get('opponent') and sport in ('NBA','NFL'):
        pair = {club(target[field], sport) for field in ('name','opponent')}
        matched = {g.game_id for g in history.itertuples()
                   if {club(g.team,sport), club(g.opponent,sport)} == pair}
    rows = []
    for i, (game, day, value) in enumerate(zip(games.itertuples(), game_days(games), games[metric])):
        team, other = game.team, game.opponent
        if player:
            score = scores.get((game.game_id, club(team,sport), club(other,sport)))
        else:
            score = _scores(game, sport)
        matchup = getattr(game, 'matchup', None)
        if pd.isna(matchup) or not matchup:
            matchup = f'{team} vs {other}'
        date = day.strftime('%b %d, %Y') if pd.notna(day) else str(game.season)
        if sport != 'NBA' and pd.notna(game.week):
            date += f' · Week {int(game.week)}'
        entry = dict(date=date, matchup=matchup, team=team, opponent=other,
                     score=score, value=_number(value),
                     result=result.iloc[i] if result is not None else None,
                     facts=_facts(game,sport,metric,player),
                     averages=[(span, round(float(values[i]),1)) for span,values in averages
                               if pd.notna(values[i])])
        if game.game_id not in prior:
            entry['outside'] = True
        else:
            if game.game_id in matched:
                entry['h2h'] = True
            if participation:
                states, info, _ = participation
                entry['focus'] = [info['player'], states.get(str(game.game_id), 'Unknown')]
            entry['report'] = _injuries(game, sport, player, reports)
        rows.append(entry)
    return dict(player=target['name'] if player else None, metric=metric_name, stat=metric,
                opposing=opposing and metric != 'game_total', rows=rows,
                **_market(target, metric, result))

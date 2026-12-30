"""Score the two independent schedules against the same market selection."""
from dash import html
import pandas as pd

from app.components.presentation import PALETTE
from app.sections.markets.prompt_history import outcomes, prior_history
from sports_analytics.availability_adjustment import club
from sports_analytics.forecast import recorded_games
from sports_analytics.historical_links import game_days, target_entity


def player_meetings(target, history):
    """Match both clubs in either venue, using only the player's eligible prior games."""
    if not target.get('matchup_away') or not target.get('as_of') or not {'team','opponent'} <= set(history):
        return None
    sport = target['sport']

    def code(name):
        return str(name).strip() if sport == 'NCAAF' else club(name, sport)

    away, home = code(target['matchup_away']), code(target['matchup_home'])
    if not away or not home or away.casefold() == home.casefold():
        return None
    pair = {away.casefold(), home.casefold()}
    matches = [pd.notna(team) and pd.notna(other) and
               {code(team).casefold(), code(other).casefold()} == pair
               for team, other in zip(history.team, history.opponent)]
    return f'{away} vs {home}', pd.Series(matches, index=history.index, dtype=bool)


def highlight_meetings(figure, chart_history, meetings, metric, target, label):
    """Shading behind the bars leaves outcome colors and injury diamonds visible."""
    if meetings.empty:
        return f'{label} · No prior meetings in this sample.'
    result = outcomes(meetings, metric, target)
    hits = result.eq('Hit').sum()
    pushes = result.eq('Push').sum()
    push_note = f" · {pushes} {'push' if pushes == 1 else 'pushes'}" if pushes else ''
    ids = set(meetings.game_id)
    for x, game in enumerate(chart_history.game_id, 1):
        if game in ids:
            figure.add_shape(type='rect', xref='x', x0=x-.47, x1=x+.47, yref='y domain', y0=0, y1=1,
                             layer='below', fillcolor=PALETTE['comparison'], opacity=.23, line_width=0)
    for trace in figure.data:
        if trace.type == 'bar':
            trace.customdata = [
                [day, matchup + (' · Head-to-head' if game in ids else ''), *details]
                for game, (day, matchup, *details) in zip(chart_history.game_id, trace.customdata)]
    return (f'{label} · {hits}/{len(meetings)} hits{push_note} · {meetings[metric].mean():.1f} average. '
            'Purple bands mark prior meetings. Look for H2H in the game log.')


def sample(frame, target, metric, *, opposing=False):
    """Measure the selected side, or the teams that faced its next opponent."""
    name = target['opponent'] if opposing else target['name']
    entity = target_entity(frame, {**target, 'name': name})
    if entity is None or metric not in frame:
        return pd.DataFrame()
    games = prior_history(frame.loc[frame.entity_id.eq(entity)], target).copy()
    points = {'NBA': 'pts', 'NFL': 'pf', 'NCAAF': 'points'}[target['sport']]
    games['scored'] = games[points]
    games['allowed'] = games.game_total - games.scored if 'game_total' in games else float('nan')
    if opposing:
        if metric == 'scoring_margin':
            # A five-point Charlotte win is a +5.5 cover by Charlotte's opponent.
            games[metric] = -games[metric]
        elif metric == points:
            games[metric] = games.allowed
    games = recorded_games(games.drop_duplicates('game_id', keep=False), metric)
    if games.empty:
        return games
    games['result'] = outcomes(games, metric, target)
    games['day'] = game_days(games)
    return games.dropna(subset=['result'])


def _rule(target, metric):
    line, compare = target['line'], target['compare']
    symbol = {'gt': '>', 'ge': '≥', 'lt': '<', 'le': '≤', 'eq': '=', 'ne': '≠'}[compare]
    if metric == 'game_total':
        return f'Game total {symbol} {line:g}', 'Combined points', 'Combined points'
    if metric == 'scoring_margin':
        if compare == 'gt':
            label = f'{-line:+g}' if line else 'to win'
            return f"{target['name']} {label}", f'Selected team {label}', f'Opponents {label}'
        return f"Margin {symbol} {line:g}", 'Selected team margin', 'Opponents’ margin'
    return f"Team points {symbol} {line:g}", 'Points scored', 'Points allowed'


def _record(games):
    return f"{games.result.eq('Hit').sum()}/{len(games)}"


def preview(frame, target, metric):
    """The first-paint table has room for two summaries without another fetch."""
    label, left, right = _rule(target, metric)
    rows = []
    for side, rule in [('name', left), ('opponent', right)]:
        games = sample(frame, target, metric, opposing=side == 'opponent')
        if games.empty:
            return None
        rows.append([target[side], rule, _record(games), int(games.result.eq('Push').sum()),
                     f'{games[metric].mean():.1f}'])
    return dict(title=label, columns=['Team', 'Measure', 'Hits', 'Pushes', 'Mean'], rows=rows)


def _side(name, description, games, metric, opposing, shared, participation=None):
    title = html.Div([html.H3(name), html.Span(description)], className='matchup-side-title')
    if games.empty:
        return html.Section([title, html.P('No matching prior scores in this scope.', className='matchup-empty')],
                            className='matchup-side')
    hits = games.result.eq('Hit').sum()
    misses = games.result.eq('Miss').sum()
    pushes = games.result.eq('Push').sum()
    column = ('Total' if metric == 'game_total' else
              ('Opp. margin' if opposing else 'Margin') if metric == 'scoring_margin' else
              'Allowed' if opposing else 'Points')
    rows = []
    states, info = participation[:2] if participation else ({}, {})
    for game in games.iloc[::-1].itertuples():
        value = getattr(game, metric)
        day = game.day.strftime('%b %d') if pd.notna(game.day) else '—'
        score = f'{game.scored:g}–{game.allowed:g}' if pd.notna(game.allowed) else '—'
        venue = '@' if str(getattr(game, 'matchup', '')).startswith(f'{game.team} @ ') else 'vs'
        state = states.get(str(game.game_id), 'Unknown')
        missed = state.startswith('Did not play')
        badge = None
        if participation and str(game.game_id) in states:
            text = 'DNP' if missed else 'Played'
            if state.endswith('listed out'):
                text += ' · Out'
            badge = html.Small(text, title=f"{info['player']} · {state}", className='participation-tag')
        rows.append(html.Tr([
            html.Td(day, title=str(game.day)),
            html.Td([f'{venue} {game.opponent}', html.Small('H2H') if game.game_id in shared else None, badge]),
            html.Td(score), html.Td(f'{value:+g}' if metric == 'scoring_margin' else f'{value:g}'),
            html.Td(game.result, className='result-' + game.result.lower()),
        ], className='missed-game' if missed else ''))
    return html.Section([
        title,
        html.Div([html.Strong(f'{hits}/{len(games)} hits'), html.B(f'{100*hits/len(games):.1f}%'),
                  html.Span(f"{misses} {'miss' if misses == 1 else 'misses'} · {pushes} {'push' if pushes == 1 else 'pushes'}")],
                 className='matchup-record'),
        html.Div([html.Span(f'Mean {games[metric].mean():.1f}'),
                  html.Span(info['player']) if participation else None,
                  *[html.Span(f'Last {span} · {_record(games.tail(span))}') for span in (5, 10) if len(games) >= span]],
                 className='matchup-splits'),
        html.Div(html.Table([
            html.Thead(html.Tr([html.Th(key, scope='col') for key in ['Date', 'Opponent', 'Score', column, 'Result']])),
            html.Tbody(rows),
        ]), className='matchup-games', role='region', tabIndex=0,
           **{'aria-label': f'{name} prior games, {description.lower()}, newest first'}),
    ], className='matchup-side')


def matchup_history(frame, opponent_frame, target, metric, dataset, view):
    selected = sample(frame, target, metric)
    other = sample(opponent_frame, target, metric, opposing=True)
    shared = set(selected.game_id) & set(other.game_id) if not selected.empty and not other.empty else set()
    label, left, right = _rule(target, metric)
    phase = 'Postseason' if dataset.get('phase') == 'postseason' else 'Regular season'
    season = dataset['season']
    scope = (f'{season}–{str(season+1)[-2:]}' if target['sport'] == 'NBA' else str(season)) + f' · {phase}'
    if dataset.get('week') is not None:
        scope += f" · Week {dataset['week']}"
    meeting = (f"Head-to-head · {_record(selected[selected.game_id.isin(shared)])} hits" if shared
               else 'No shared games in these samples')
    def panel(participation):
        # Participation belongs to the active team, even for a shared game.
        opposing = view == 'opposing' and not other.empty
        return html.Section([
            html.Div([html.H2(label), html.Span(scope)], className='matchup-heading'),
            html.Div([_side(target['name'], left, selected, metric, False, shared, None if opposing else participation),
                      _side(target['opponent'], right, other, metric, True, shared, participation if opposing else None)],
                     className='matchup-pair'),
            html.Div([html.Strong(meeting),
                      html.Span('Team score first. Pushes count in the sample. Scroll each log for older games.')],
                     className='matchup-foot'),
        ], className='matchup-history', **{'aria-label': 'Market history for both teams'})
    options = [dict(label=target['name'], value='primary')]
    if not other.empty:
        options.append(dict(label=target['opponent'] if metric == 'game_total' else f"Opponents vs {target['opponent']}",
                            value='opposing'))
    if shared:
        options.append(dict(label='Head-to-head', value='meetings'))
    if view == 'opposing' and not other.empty:
        return panel, options, other, f"{target['opponent']} · {right}"
    if view == 'meetings' and shared:
        return panel, options, selected[selected.game_id.isin(shared)], f'Head-to-head · {label}'
    return panel, options, None, target['name']

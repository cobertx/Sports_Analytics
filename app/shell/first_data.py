"""Small, read-only first responses for the hash-selected startup page."""
import re
import sqlite3
from urllib.parse import parse_qs

from flask import jsonify, request

from app.sections.backtesting.backtesting_summary import catalog
from app.sections.backtesting.backtesting_view import (
    PERFORMANCE_ROUTE, backtesting_route, find_model, format_backtest_time, model_name, summary_route,
)
from app.sections.historical.historical_view import historical_route
from sports_analytics.data import DataSourceError
from sports_analytics.display_time import format_eastern
from sports_analytics.schedule import ScheduleService


def _backtests(service, route, sport):
    summary = summary_route(route)
    if summary and summary.get('sport'):
        sport = summary['sport']
    scope = backtesting_route(route)
    if summary and summary.get('run_id'):
        scope = summary['group'], summary['model']
    if scope:
        model = find_model(sport, scope)
        if not model:
            return
        selectors = vars(service).get('selectors')
        if not summary and selectors and selectors is not service:
            selectors.warm(sport, *scope)
        runs = service.history(sport, *scope)
        if summary:
            runs = [run for run in runs if run['run_id'] == summary['run_id']]
        rows = [[format_backtest_time(run['created_at']), run['entity_label'], run.get('market') or 'Margin / total',
                 f"{run['evaluated']:,}", f"{run['skipped']:,}"] for run in runs[:8]]
        return dict(kind='report' if summary else 'method', title=f'{sport} · {model_name(model,sport)}',
                    note='Saved simulations · Original samples', rows=rows,
                    columns=['Completed','Team / player','Statistic','Evaluated','Skipped'])
    if not summary and route not in ('#backtesting', PERFORMANCE_ROUTE):
        return
    runs = catalog(service, sport)
    return dict(kind='catalog' if summary else 'performance' if route == PERFORMANCE_ROUTE else 'overview',
                title=f'{sport} · Saved simulations', note=f'{len(runs):,} completed simulations · Newest first',
                columns=['Completed','Method','Team / player','Statistic','Evaluated'],
                rows=[[run['created'],run['method'],run['entity'],run['market'],f"{run['evaluated']:,}"]
                      for run in runs[:8]])


def _markets(schedule, markets, sport, page, game=None, provider="FanDuel"):
    if game:
        service = markets[sport]
        options = service.snapshot_options(game)
        if not options:
            return
        selection = options[0].get('csv_file') or options[0]['pulled_at']
        saved = service.saved_snapshot(game, selection)
        if not saved or str(saved['game_id']) != game:
            return
        return dict(kind='game', title=f"{sport} · {saved['away_team']} at {saved['home_team']}",
                    note=f'Latest saved {provider} lines · '+format_eastern(saved['pulled_at']),
                    columns=['Market','Selection','Line','Odds'],
                    rows=[[row['market'], row['selection'], row.get('line'), row.get('odds')]
                          for row in saved['rows'][:8]])
    if not isinstance(schedule, ScheduleService):
        return
    slate = schedule.load(sport, 7, saved_only=True)
    label = 'Saved ESPN schedule' + (' · Partial coverage' if slate.failed_days else '')
    kind = {'games':'games','kalshi-market':'kalshi','polymarket-market':'polymarket'}.get(page,'slate')
    return dict(kind=kind, title=f'{sport} · Upcoming games',
                note=label+' · Oldest update '+format_eastern(slate.fetched_at),
                columns=['Start','Away','Home','Venue'],
                rows=[[format_eastern(game['start']), game['away']['name'], game['home']['name'], game['venue']]
                      for game in slate.games[:8]])


def _exchange(pages, match):
    sport, provider, game_id = match[1].upper(), match[2], match[3]
    name = 'Kalshi' if provider == 'kalshi' else 'Polymarket'
    cache = pages.get(name)
    catalog_data = cache.catalogs.saved(sport, 7) if cache else None
    if not catalog_data:
        return
    games = catalog_data['games']
    if game_id:
        games = [game for game in games if str(game['id']) == game_id]
    if not games:
        return
    return dict(kind=provider + ('-game' if game_id else ''), title=f'{sport} · {name}',
                note='Saved exchange events · '+format_eastern(catalog_data['fetched_at']),
                columns=['Start','Event','Linked markets'],
                rows=[[format_eastern(game['start']) if game.get('start') else 'TBD',
                       game['title'],len(game['events'])] for game in games[:8]])


def register(app, schedule, markets, backtesting, pages, draftkings=None):
    season = app.layout['season'].value

    @app.server.post(app.config.routes_pathname_prefix + '_dashboard/first')
    def first_data():
        params = request.get_json(silent=True)
        route = params.get('route') if isinstance(params, dict) else None
        if not isinstance(route, str) or len(route) > 4096:
            return '', 400
        sport = params.get('sport', 'NBA')
        if historical_route(route):
            sport = parse_qs(route.partition('?')[2]).get('sport', [sport])[0]
        if sport not in ('NBA', 'NFL', 'NCAAF'):
            return '', 400
        result = None
        try:
            if not route or historical_route(route):
                result = app._first_history(route, season, sport)
            elif route.startswith('#backtesting'):
                result = _backtests(backtesting, route, sport)
            elif match := re.fullmatch(r'#(nba|nfl|ncaaf)-(kalshi|polymarket)-(?:market|game-([A-Z0-9_.-]+))', route):
                result = _exchange(pages, match)
                if not result and not match[3]:
                    result = _markets(schedule, markets, match[1].upper(), match[2]+'-market')
            elif match := re.fullmatch(r'#(nba|nfl|ncaaf)-draftkings-(?:market|game-(\d+))', route):
                result = _markets(schedule, draftkings or {}, match[1].upper(), 'games', match[2], 'DraftKings')
            elif match := re.fullmatch(
                    r'#(nba|nfl|ncaaf)-(games|game-(\d+)|market-summary|arbitrage-opportunities|betmgm-market)', route):
                result = _markets(schedule, markets, match[1].upper(), match[2], match[3])
        except (DataSourceError, OSError, sqlite3.Error, KeyError, TypeError, ValueError, IndexError):
            # The normal scoped callbacks own refreshes and source errors.
            result = None
        response = jsonify(result if result and result.get('rows') else None)
        response.cache_control.no_store = True
        return response

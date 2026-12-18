"""Build the local dashboard indexes without downloading data or running models."""
import argparse
from pathlib import Path
import sys
from time import perf_counter

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.sections.backtesting.backtesting_summary import catalog
from app.sections.backtesting.performance_summary import PerformanceSummaries, GAME_MARKETS, NBA, FOOTBALL
from sports_analytics.dashboard_reports import DashboardBacktestingService
from sports_analytics.data import DataSourceError


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--views', action='store_true', help='Also prepare default saved comparisons and player lists.')
    args = parser.parse_args()
    service = DashboardBacktestingService(publish_latest=False)
    manager = PerformanceSummaries(service, watch=False)
    for sport in ('NBA', 'NFL', 'NCAAF'):
        started = perf_counter()
        rows = catalog(service, sport)
        print(f'{sport}  {len(rows):,} runs  {perf_counter() - started:.3f}s', flush=True)
        if args.views:
            try:
                players, _ = service.selectors.player_menu(sport)
                print(f'  Player list  {len(players):,} entries', flush=True)
            except DataSourceError as error:
                print(f'  Player list unavailable  {error}', flush=True)
            for group, market in [('game-outcome', GAME_MARKETS[0]['value']),
                                  ('player-stats', next(iter(NBA if sport == 'NBA' else FOOTBALL)))]:
                started = perf_counter()
                manifest = manager.latest(dict(sport=sport, group=group), market, '__all__')
                if manifest:
                    manager.presentation(manifest, market, 5)
                status = 'prepared' if manifest else 'no matching reports'
                print(f'  {market}  {status}  {perf_counter() - started:.3f}s', flush=True)
    size = sum(file.stat().st_size for file in (service.root / '.dashboard').iterdir()
               if file.suffix in {'.idx', '.menu', '.view'}) if (service.root / '.dashboard').is_dir() else 0
    print(f'Derived storage  {size:,} bytes')


if __name__ == '__main__':
    main()

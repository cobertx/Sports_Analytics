"""Cache only compact saved comparison views, never jobs or raw predictions."""
from functools import lru_cache
from hashlib import sha256
import json
from threading import Lock
import zlib

from dash import __version__ as dash_version
from dash._utils import to_json
from plotly import __version__ as plotly_version

from app.paths import PROJECT_DIRECTORY
from sports_analytics.dashboard_reports import DashboardBacktestingService, publish_compressed
from .backtesting_view import available_models


@lru_cache(maxsize=1)
def _version():
    digest = sha256(f'{dash_version}/{plotly_version}'.encode())
    for name in (
        'app/sections/backtesting/performance_summary.py', 'app/sections/backtesting/performance_cache.py',
        'app/sections/backtesting/backtesting_results.py', 'app/sections/backtesting/backtesting_view.py',
        'app/components/presentation.py', 'sports_analytics/comparison.py', 'sports_analytics/backtesting_service.py',
        'sports_analytics/display_time.py',
    ):
        digest.update((PROJECT_DIRECTORY / name).read_bytes())
    return digest.hexdigest()


class SavedComparisons:
    """One latest manifest and one rendered table/plot set per sport and group."""

    def __init__(self, service):
        self.service = service
        self._locks = {}

    def cached(self, context, kind, arguments, build):
        if not isinstance(self.service, DashboardBacktestingService):
            return build()
        sport, group = context['sport'], context['group']
        keys = [model.key for model in available_models(sport, group)]
        if not keys or kind not in ('manifest', 'results'):
            return build()
        path = self.service.root / '.dashboard' / f'{sport}-{group}-{kind}.view'
        def fingerprint():
            revisions = self.service.report_revisions(sport, group, keys)
            return sha256(json.dumps([_version(), context, revisions, arguments],
                                    sort_keys=True, separators=(',', ':')).encode()).hexdigest()
        with self._locks.setdefault(path, Lock()):
            try:
                revision = fingerprint()
            except OSError:
                return build()
            try:
                header, body = zlib.decompress(path.read_bytes()).split(b'\n',1)
                if header.decode() == revision:
                    return json.loads(body)
            except (OSError, ValueError, zlib.error):
                pass
            result = build()
            if result is not None:
                try:
                    # A report may have changed while its aggregate was being computed.
                    if revision == fingerprint():
                        payload = revision.encode() + b'\n' + to_json(result).encode()
                        publish_compressed(path, payload, limit=256*1024)
                except OSError:
                    pass
            return result

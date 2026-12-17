"""One read-only league fit per service, shared by matching NBA market scans."""
from concurrent.futures import Future
from threading import Lock


class LatestFit:
    """Coalesce equal inputs without serializing different historical samples.

    The caller supplies the complete eligible input identity and configuration.
    Do not put matchup-specific draws, quotes or user settings in the result.
    Readers must treat the published fit as immutable.
    """
    def __init__(self):
        self._lock = Lock()
        self._latest = None
        self._pending = {}

    def get(self, key, calculate):
        with self._lock:
            if self._latest is not None and self._latest[0] == key:
                return self._latest[1]
            future = self._pending.get(key)
            owner = future is None
            if owner:
                future = self._pending[key] = Future()
        if not owner:
            return future.result()
        try:
            result = calculate()
            with self._lock:
                self._latest = key, result
            future.set_result(result)
            return result
        except BaseException as exc:
            future.set_exception(exc)
            raise
        finally:
            with self._lock:
                self._pending.pop(key)

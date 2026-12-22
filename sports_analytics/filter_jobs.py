"""Shared bounded forecast reuse and existing background queues for quick scans."""
from collections import OrderedDict
from concurrent.futures import Future
from copy import deepcopy
from hashlib import sha256
import json
from threading import Lock

from .page_cache import PageTasks


FORECASTS_FINISHED = 80
WAITING = {'percent':0, 'message':'Waiting for a calculation worker'}


def request_key(value):
    return sha256(json.dumps(value,sort_keys=True,default=str,separators=(',',':')).encode()).hexdigest()


class QuickScanTasks(PageTasks):
    """Track completed stages alongside the existing bounded quick scan queue."""

    def __init__(self, capacity=16):
        super().__init__(capacity=capacity)
        self.progress_records = OrderedDict()
        self.tracked = OrderedDict()
        self.method_results = OrderedDict()

    def cached_method(self, key):
        with self.lock:
            if key in self.method_results:
                self.method_results.move_to_end(key)
                return self.method_results[key]
        return None

    def evaluate_method(self, key, calculate, reusable):
        """Keep successful, threshold-independent estimates for an unchanged input."""
        with self.lock:
            cached = self.method_results.get(key)
            if cached is not None and reusable(cached):
                self.method_results.move_to_end(key)
                return cached
        result = calculate()
        if reusable(result):
            with self.lock:
                self.method_results[key] = result
                self.method_results.move_to_end(key)
                while len(self.method_results) > 3 * self.capacity:
                    self.method_results.popitem(last=False)
        return result

    def track(self, owner, key, scope, request, *, provider, sport, matchup, methods):
        """Keep each browser's submitted scans discoverable outside the active market."""
        if not owner:
            return request
        with self.lock:
            request = {**request, 'run':self.generations[key]}
            identity = (owner, key)
            self.tracked[identity] = dict(scope=scope, request=deepcopy(request), provider=provider,
                                         sport=sport, matchup=matchup, methods=tuple(methods))
            self.tracked.move_to_end(identity)
            while len(self.tracked) > 128:
                old = next((item for item in self.tracked if not self.queue.pending(item[1])), None)
                if old is None:
                    break
                self.tracked.pop(old)
        return request

    def latest(self, owner, scope):
        if not owner:
            return None
        with self.lock:
            for (browser, key), record in reversed(self.tracked.items()):
                if browser == owner and record['scope'] == scope:
                    if (record['request']['run'] == self.generations.get(key) and
                            (self.queue.pending(key) or self.queue.state(key)['error'] or key in self.values)):
                        return deepcopy(record['request'])
                    return None
        return None

    def monitored(self, owner):
        cards, completed = [], []
        with self.lock:
            for (browser, key), record in reversed(self.tracked.items()):
                request = record['request']
                run = request['run']
                if browser != owner or run != self.generations.get(key):
                    continue
                state = self.queue.state(key)
                if not state['pending'] and not state['error'] and key not in self.values:
                    completed.append([key, 'expired', run])
                    continue
                progress = self.progress(key)
                status = 'waiting' if not progress['percent'] else 'running'
                if not state['pending']:
                    status = 'failed' if state['error'] else 'complete'
                    completed.append([key, status, run])
                message=progress['message'] if status!='complete' or progress['percent']==100 else 'Filtering complete'
                cards.append(dict(id=key, run=run, provider=record['provider'], sport=record['sport'], matchup=record['matchup'],
                    href=record['scope'][1]+('?game='+str(record['scope'][2]) if record['scope'][0]=='summary' else ''),
                    status=status, criteria=request['criteria'], methods=list(record['methods']),
                    percent=100 if status=='complete' else progress['percent'],
                    message=state['error'] or message))
        active = [card for card in cards if card['status'] in {'waiting','running'}]
        recent = [card for card in cards if card['status'] in {'complete','failed'}]
        return active + recent[:4], len(active), completed

    def scan(self, key, work, *, refresh=False, force=False):
        with self.lock:
            if self.queue.pending(key):
                return self.peek(key), True, None
            progress = dict(WAITING)

            def report(percent, message):
                with self.lock:
                    if percent >= progress['percent']:
                        progress.update(percent=percent,message=message)

            result, pending, error = self.read(key, lambda:work(report), refresh=refresh, force=force)
            if pending:
                self.progress_records[key] = progress
                self.progress_records.move_to_end(key)
                while len(self.progress_records)>128:
                    old = next(k for k in self.progress_records if not self.queue.pending(k))
                    self.progress_records.pop(old)
            return result, pending, error

    def progress(self, key):
        with self.lock:
            return dict(self.progress_records.get(key, WAITING))


def forecast_progress(report, completed, total):
    if report and total:
        report(15 + (FORECASTS_FINISHED - 15)*completed//total, f'{completed} of {total} forecast methods finished')


class FilterJobs:
    def __init__(self,capacity=16):
        self.tasks=QuickScanTasks(capacity=capacity)
        self.lock=Lock();self.forecasts=OrderedDict();self.pending={};self.capacity=capacity

    def forecast(self,key,calculate):
        with self.lock:
            if key in self.forecasts:
                self.forecasts.move_to_end(key);value=self.forecasts[key];future=None;owner=False
            else:
                value=None;future=self.pending.get(key);owner=future is None
                if owner:future=Future();self.pending[key]=future
        if future is None:return deepcopy(value)
        if not owner:return deepcopy(future.result())
        try:
            value=calculate()
            # Missing/failed estimates must remain retryable on the next explicit scan.
            failed=isinstance(value,tuple) and len(value)>1 and bool(value[1])
            retained=deepcopy(value) if not failed else None
            with self.lock:
                if not failed:
                    self.forecasts[key]=retained
                    while len(self.forecasts)>self.capacity:self.forecasts.popitem(last=False)
            future.set_result(value)
            return value
        except BaseException as exc:
            future.set_exception(exc);raise
        finally:
            with self.lock:self.pending.pop(key,None)

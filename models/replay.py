"""Bounded, run-local reuse of deterministic historical calculations.

Keys include the complete ordered input contents and model configuration, not
just dates or row counts. Rolling windows and revised observations therefore
cannot accidentally reuse a fit from a different information set. ContextVar
keeps concurrent jobs separate; nothing survives the replay that created it.
"""
from collections import OrderedDict
from contextlib import contextmanager
from contextvars import ContextVar
from copy import deepcopy
from dataclasses import fields, is_dataclass
from functools import wraps
from hashlib import sha256

import numpy as np
import pandas as pd
import json

_active = ContextVar('model_replay_cache', default=None)


def frame_key(frame,hashes):
    schema = (tuple(frame.columns), tuple(map(repr, frame.dtypes)),
              repr(frame.index.dtype), tuple(frame.index.names))
    return ('frame',schema,sha256(hashes.tobytes()).digest())


def fingerprint(value):
    """Content key retaining column types, order, index and subsecond times."""
    if isinstance(value, pd.DataFrame):
        return frame_key(value,pd.util.hash_pandas_object(value,index=True).to_numpy())
    if isinstance(value, np.ndarray):
        if value.dtype.hasobject:
            # Object-array bytes contain memory addresses, not value contents.
            return ('array', value.dtype.str, value.shape, fingerprint(value.tolist()))
        return ('array', value.dtype.str, value.shape, sha256(value.tobytes()).digest())
    if is_dataclass(value):
        return (type(value), tuple((f.name, fingerprint(getattr(value, f.name))) for f in fields(value)))
    if isinstance(value, dict):
        return tuple((key, fingerprint(item)) for key, item in value.items())
    if isinstance(value, (tuple, list)):
        return tuple(fingerprint(item) for item in value)
    return value


def input_digest(*frames):
    """Versioned content identity, without materializing whole tables as JSON.

    The normal path retains schema, index, ordering and nanosecond timestamps.
    Unhashable object cells retain the original table-JSON representation.
    """
    try:
        content=repr(fingerprint(frames)).encode()
    except (TypeError,ValueError):
        content=json.dumps([frame.to_json(orient='table',date_format='iso',date_unit='ns')
                            for frame in frames],ensure_ascii=True).encode()
    return sha256(b'frame-v2\0'+content).hexdigest()


class ReplayCache:
    def __init__(self):
        self.calculations = OrderedDict()
        self.sources = OrderedDict()
        self.instances = OrderedDict()
        self.scalars = OrderedDict()
        self.hits = self.misses = 0

    def compute(self, key, calculate, *, source=False):
        for cache in ([self.sources] if source else [self.scalars,self.calculations]):
            if key in cache:
                self.hits += 1
                cache.move_to_end(key)
                return deepcopy(cache[key])
        self.misses += 1
        result = calculate()
        # A league replay can visit hundreds of players * 40 WHP folds before
        # revisiting one player. Small scalar errors need their own working set;
        # they must not evict (or be evicted by) the larger fitted model objects.
        if source:cache,maximum=self.sources,4
        elif isinstance(result,(float,int,bool,np.number)):cache,maximum=self.scalars,32768
        else:cache,maximum=self.calculations,512
        # Callers may modify fitted arrays, frames or diagnostics. Keep an
        # independent copy so a later cache hit always sees the original result.
        cache[key] = deepcopy(result)
        if len(cache) > maximum:
            cache.popitem(last=False)
        return result


@contextmanager
def replay_cache():
    current = _active.get()
    if current is not None:
        yield current
        return
    cache = ReplayCache()
    token = _active.set(cache)
    try:
        yield cache
    finally:
        _active.reset(token)


def replay_scope(function):
    @wraps(function)
    def wrapped(*args, **kwargs):
        with replay_cache():
            return function(*args, **kwargs)
    return wrapped


def replay_instance(model_type, config):
    """Keep incremental fit state inside one replay, never across live jobs."""
    cache = _active.get()
    if cache is None:
        return model_type(config)
    key = (model_type, fingerprint(config))
    if key not in cache.instances:
        cache.instances[key] = model_type(config)
        if len(cache.instances) > 8:
            cache.instances.popitem(last=False)
    cache.instances.move_to_end(key)
    return cache.instances[key]


def cached_calculation(model, operation, inputs, calculate):
    cache = _active.get()
    if cache is None:
        return calculate()
    if callable(inputs):
        inputs = inputs()
    # Keep keys compact even for pace folds with long lists of prior records.
    # fingerprint has already reduced frames/arrays to their content digests;
    # repr of the remaining primitive tuples retains full values and types.
    input_key = sha256(repr(fingerprint(inputs)).encode()).digest()
    key = (type(model), fingerprint(model.config), operation, input_key)
    return cache.compute(key, calculate)


def replay_memoized(function):
    @wraps(function)
    def wrapped(self, *args, **kwargs):
        return cached_calculation(self, function.__qualname__, (args, kwargs),
                                  lambda: function(self, *args, **kwargs))
    wrapped._replay_calculation = function
    return wrapped


class CalibrationRows:
    """Use precomputed row hashes for unmodified subsets of one fold source."""
    def __init__(self,frame):
        self.frame=frame
        self.index=frame.index
        self.hashes=None
        self.events=pd.DatetimeIndex(frame.event_date)
        self.available=pd.DatetimeIndex(frame.available_at)
        if _active.get() is not None and self.index.is_unique:
            try:self.hashes=pd.util.hash_pandas_object(frame,index=True).to_numpy()
            except (TypeError,ValueError):pass

    def before(self,cutoff):
        """Retain the strict publication test even within a sorted event prefix."""
        if not self.events.is_monotonic_increasing:
            return self.frame.loc[(self.events<cutoff)&(self.available<cutoff)]
        end=self.events.searchsorted(cutoff,side='left')
        rows=self.frame.iloc[:end]
        eligible=self.available[:end]<cutoff
        return rows if eligible.all() else rows.iloc[eligible]

    def key(self,rows):
        if self.hashes is None:return rows
        if rows.index.equals(self.index[:len(rows)]):
            return frame_key(rows,self.hashes[:len(rows)])
        positions=self.index.get_indexer(rows.index)
        if (positions<0).any():return rows
        return frame_key(rows,self.hashes[positions])

    def fold(self,model,method,training,held,cutoff):
        calculate=getattr(method,'_replay_calculation',None)
        if self.hashes is None or calculate is None:return method(training,held,cutoff)
        return cached_calculation(model,calculate.__qualname__,(self.key(training),self.key(held),cutoff),
                                  lambda:calculate(model,training,held,cutoff))


class FoldTeamStats:
    """Reuse the original per-team reductions within one unchanged training fold."""
    LEAGUE = object()

    def __init__(self,frame,weights=None,*,float_values=False):
        self.frame=frame
        self.weight_function=weights
        self.float_values=float_values
        self.teams={}
        self.weights_by_team={}
        self.averages={}

    def rows(self,team):
        if team is self.LEAGUE:return self.frame
        if team not in self.teams:
            self.teams[team]=self.frame[self.frame.team.eq(team)]
        return self.teams[team]

    def weights(self,team):
        if team not in self.weights_by_team:
            rows=self.rows(team)
            self.weights_by_team[team]=rows['weight'] if self.weight_function is None else self.weight_function(rows)
        return self.weights_by_team[team]

    def average(self,team,columns):
        key=(team,columns)
        if key not in self.averages:
            values=self.rows(team)[list(columns) if isinstance(columns,tuple) else columns]
            if self.float_values:values=values.to_numpy(float)
            self.averages[key]=np.average(values,weights=self.weights(team),axis=0)
        return self.averages[key]


def repository_scope(sport, start, teams):
    """Identify the seasonal source files used by the replay repositories."""
    if sport == 'NCAAF':
        from sports_analytics.ncaaf_model_data import seasons_for_start
        return sport, tuple(seasons_for_start(start)), tuple(teams)
    from models.Player_Stats.Weighted_Historical_Performance.historical_data import seasons_for
    return sport, tuple(seasons_for(sport, start)), ()


def replay_repository(function):
    """Load the same saved seasonal sources once, then filter at each cutoff.

    Repository load methods select source seasons, not pregame eligibility.
    The forecast services still perform their strict availability filtering.
    """
    @wraps(function)
    def wrapped(self, sport, start, teams=()):
        cache = _active.get()
        if cache is None:
            return function(self, sport, start, teams)
        key = (self, function.__qualname__, repository_scope(sport, start, teams))
        return cache.compute(key, lambda: function(self, sport, start, teams), source=True)
    wrapped.repository_scope = repository_scope
    return wrapped


def reverse_dates(history):
    """Yield whole event batches newest first, materializing only visited dates."""
    dates = pd.DatetimeIndex(history.event_date)
    if not dates.is_monotonic_increasing:
        for _, held in reversed(list(history.groupby("event_date", sort=True))):
            yield held
        return
    end = len(history)
    for start in np.flatnonzero(~dates.duplicated())[::-1]:
        yield history.iloc[start:end]
        end = start


def calibration_tail(history, grouping, maximum, evaluate):
    """Compute exactly the newest N valid errors without fitting unused folds.

    Sort by each fold's latest possible record, not its week label. A postponed
    game can overlap another week. Stop only when no unvisited fold could change
    the retained tail; failed/insufficient folds do not count toward the limit.
    """
    def record_key(row):
        return row['date'], row['game_id']
    # With UTC event batches an older fold can never displace a result from
    # a newer one. Finish the entire boundary batch before applying the ID tie-break.
    if isinstance(grouping, str) and grouping == 'event_date' and str(history.event_date.dt.tz) == 'UTC':
        errors = []
        for held in reverse_dates(history):
            errors.extend(evaluate(held))
            if len(errors) >= maximum:
                break
        return sorted(errors, key=record_key)[-maximum:]
    folds = []
    for _, held in history.groupby(grouping, sort=True):
        if held.empty:
            continue
        upper = max(zip(held.event_date.map(pd.Timestamp.isoformat), held.game_id))
        folds.append((upper, held))
    folds.sort(key=lambda item: item[0], reverse=True)
    errors = []
    for upper, held in folds:
        if len(errors) == maximum and upper <= record_key(errors[0]):
            break
        errors.extend(evaluate(held))
        errors = sorted(errors, key=record_key)[-maximum:]
    return errors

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
        self.tails = OrderedDict()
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


def replay_fit(model, fit, history, cutoff, *, history_key=None):
    """Use an earlier forecast fit for validation only on identical inputs."""
    def inputs():
        # Replay sends ISO timestamps to predict, validation uses Timestamps.
        return (history if history_key is None else history_key, pd.Timestamp(cutoff).isoformat())
    return cached_calculation(model, 'league_fit', inputs, lambda: fit(history, cutoff))


class NBAReplay:
    """Validate only new, disjoint pairs in a chronological NBA replay.

    NBA box checks, season labels and derived factors are game-local. They
    precede all time weighting, calibration and fitting. Retain one independent
    source snapshot and fall back to full validation if the prefix changes.
    """
    def __init__(self, validate, prepare):
        self.validate = validate
        self.prepare = prepare
        self.source = self.validated = None

    def __call__(self, games, as_of):
        cutoff = pd.Timestamp(as_of).tz_convert('UTC')
        # ReplayHistory already applies the pair and lookback rules. The
        # NBA models additionally exclude the entire UTC forecast date.
        rows = games.loc[games.event_date.lt(cutoff.normalize()) & games.available_at.lt(cutoff)]
        history = self._extend(rows, as_of)
        if history is None:
            history = self.validate(games, as_of)
        if history is not self.validated:
            self.source, self.validated = rows.copy(), history
        return self.prepare(history, as_of)

    def _extend(self, rows, as_of):
        old = self.source
        if old is None or len(rows) < len(old) or not rows.iloc[:len(old)].equals(old):
            return None
        if len(rows) == len(old):
            return self.validated
        extra = rows.iloc[len(old):]
        if (extra.event_date.min() <= old.event_date.max()
                or extra.game_id.isin(old.game_id).any()):
            return None
        try:
            added = self.validate(extra, as_of)
        except ValueError:
            # A suffix may contain only games without usable box counts.
            # The full validator decides whether to omit them or raise.
            return None
        if not added.dtypes.equals(self.validated.dtypes):
            return None
        return pd.concat([self.validated, added])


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

    def fitted_fold(self, model, fit, score, training, held, cutoff):
        """Separate the fitted parameters from the held-out outcomes."""
        source = self.key(training)
        def calculate():
            fitted = replay_fit(model, fit, training, cutoff, history_key=source)
            return score(training, held, cutoff, fitted)
        return cached_calculation(model, 'validation_fold', lambda: (source, self.key(held), cutoff), calculate)

    def extend_tail(self, model, held, calculate, *, source=None):
        """Extend the newest valid date-fold errors only on a strict append.

        Each old fold trains solely on rows with earlier event and publication
        times. Appending strictly later events therefore leaves it unchanged.
        Check the entire training source, including rows ineligible as targets
        (e.g. overtime). Rebuild on revisions, window shifts or split dates.
        """
        cache = _active.get()
        if (cache is None or self.hashes is None or not len(self.events)
                or not self.events.is_monotonic_increasing or str(self.events.tz) != 'UTC'):
            return calculate(held)
        key = type(model), fingerprint(model.config), source
        previous = cache.tails.get(key)
        if previous is not None:
            count, digest, errors = previous
            if (count <= len(self.events)
                    and (count == len(self.events) or self.events[count] > self.events[count - 1])
                    and frame_key(self.frame, self.hashes[:count]) == digest):
                # The old errors and new errors are independently sorted and
                # bounded. Their concatenation preserves the date/ID tie-break.
                newer = held.loc[held.event_date.gt(self.events[count - 1])]
                errors = (errors + calculate(newer))[-model.config.maximum_calibration_games:]
            else:
                errors = calculate(held)
        else:
            errors = calculate(held)
        cache.tails[key] = len(self.frame), self.key(self.frame), deepcopy(errors)
        cache.tails.move_to_end(key)
        if len(cache.tails) > 4:
            cache.tails.popitem(last=False)
        return errors


class FoldTeamStats:
    """Reuse the original per-team reductions within one unchanged training fold."""
    LEAGUE = object()

    def __init__(self,frame,weights=None,*,float_values=False,row_weights=None):
        self.frame=frame
        self.weight_function=weights
        self.float_values=float_values
        self.teams={}
        self.weights_by_team={}
        self.averages={}
        # Calendar weights depend only on the row and cutoff. Slice the same
        # vector in source order for each team, retaining np.average below.
        self.positions=None
        if row_weights is not None:
            self.positions=frame.groupby('team',sort=False,observed=True).indices
            self.weights_by_team[self.LEAGUE]=row_weights

    def rows(self,team):
        if team is self.LEAGUE:return self.frame
        if team not in self.teams:
            if self.positions is None:
                self.teams[team]=self.frame[self.frame.team.eq(team)]
            else:
                indices=self.positions.get(team,[])
                self.teams[team]=self.frame.iloc[indices]
                self.weights_by_team[team]=self.weights_by_team[self.LEAGUE][indices]
        return self.teams[team]

    def weights(self,team):
        rows=self.rows(team)
        if team not in self.weights_by_team:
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

"""Chronological actual/expected defense ratios with neutralized offense priors."""
from collections import defaultdict, deque
from functools import lru_cache
from operator import itemgetter
import heapq
import math
import numpy as np
import pandas as pd
from models.season_weights import apply_season_weights, season_ids


@lru_cache(maxsize=256)
def recency(n, half_life):
    w = np.exp2(-np.arange(n-1,-1,-1,dtype=float)/half_life)
    return w/w.sum()


@lru_cache(maxsize=512)
def _season_recency(seasons, half_life, discount):
    """Reuse identical season/recency windows without rebuilding a DataFrame."""
    years = np.asarray(seasons, dtype=float)
    factors = np.power(discount, np.maximum(0., years.max()-years))
    result = recency(len(seasons), half_life)*factors
    result = result/result.sum()
    result.setflags(write=False)
    return result


def record_weights(records, half_life, config):
    # Fitted records already carry integer season-start years. Legacy archives
    # may need the original date/string inference, so retain that fallback.
    try:
        seasons = tuple(map(itemgetter('season'), records))
        years = set(seasons)
    except (KeyError, TypeError):
        years = set()
    if years and all(isinstance(year, (int, np.integer)) for year in years):
        return _season_recency(seasons, half_life, config.baseline.prior_season_weight).copy()
    return apply_season_weights(recency(len(records), half_life), pd.DataFrame(records),
                                config.baseline.sport, config.baseline.prior_season_weight)


@lru_cache(maxsize=512)
def _defense_weights(seasons, half_life, discount):
    # Same two normalizations as record_weights followed by shrunk_factor.
    weights = _season_recency(seasons, half_life, discount)
    weights = weights / weights.sum()
    weights.setflags(write=False)
    return weights, 1/float(weights@weights)


def shrunk_factor(actual, expected, weights=None, prior_strength=8, *, _prepared=None):
    a,e = np.asarray(actual,float),np.asarray(expected,float)
    if _prepared is None:
        w = np.ones(len(a)) if weights is None else np.asarray(weights,float)
        if (not len(a) or a.shape != e.shape or a.shape != w.shape
                or not all(np.isfinite(x).all() for x in (a,e,w)) or (e <= 0).any()
                or (w < 0).any() or w.sum() <= 0 or not math.isfinite(prior_strength) or prior_strength <= 0):
            raise ValueError('Defense factors need aligned finite allowed/expected production and positive exposure weights.')
        w=w/w.sum()
        effective=1/float(w@w)
    else:
        # Only the internal queue of finite observations with positive
        # expectations supplies pre-normalized weights and effective size.
        w,effective=_prepared
    raw=float(w@a)/float(w@e)
    alpha=effective/(effective+prior_strength)
    return dict(raw=raw,effective_n=effective,alpha=alpha,mean=alpha*raw+1-alpha)


class _RateWindow:
    """Chronological offense or league priors, updated only on publication."""
    def __init__(self, size):
        self.size = size
        self.seasons = ()
        self.values = np.empty((2, size), dtype=float)

    def __len__(self):
        return len(self.seasons)

    def append(self, record):
        if len(self) == self.size:
            self.values[:, :-1] = self.values[:, 1:]
            self.seasons = self.seasons[1:]
        self.values[:, len(self)] = record['neutral_actual'], record['exposure']
        self.seasons += (record['season'],)

    def prior(self, baseline):
        if not self.seasons:
            return None, 0.
        w = _season_recency(self.seasons, baseline.efficiency_half_life, baseline.prior_season_weight)
        # Keep both dot products contiguous and in the original record order.
        production, exposure = self.values[:, :len(self)]
        return float(w @ production) / float(w @ exposure), 1 / float(w @ w)


class ScheduleAdjustedDefense:
    """No coefficient or normalization factor is fit using later game results."""
    def __init__(self, config):
        self.config=config
        self.records=[]
        self.historical={}
        self._components={}
        self._fit_config=None
        self._profile_records=None

    def fit(self, features):
        try:
            return self._extend_fit(features)
        except Exception:
            # A partly processed batch must never become a reusable prefix.
            self._fit_config=None
            raise

    def _extend_fit(self, features):
        cfg=self.config
        features = features.assign(season=season_ids(features, cfg.baseline.sport))
        frames={name:frame.reset_index(drop=True) for name,frame in features.groupby('component',sort=True)}
        # Continue only an unchanged, ordered prefix. Revisions, rolling windows,
        # removed components and configuration changes always rebuild the fit.
        extend=(self._fit_config==cfg and self._components.keys()<=frames.keys() and all(
            len(frames[name])>=len(state['frame']) and frames[name].iloc[:len(state['frame'])].equals(state['frame'])
            for name,state in self._components.items()))
        if not extend:
            self._components={};self.historical={}
        self._fit_config=cfg
        for component, frame in frames.items():
            prior=cfg.position_prior if component.count(':')>1 else cfg.defense_prior
            state=self._components.get(component)
            if state is None:
                state=dict(frame=frame.iloc[:0],records=[],league=_RateWindow(cfg.league_window),
                    offense=defaultdict(lambda:_RateWindow(cfg.baseline.efficiency_window)),
                    defense=defaultdict(lambda:deque(maxlen=cfg.defense_window)),pending=[])
                self._components[component]=state
            league,offense,defense,pending=(state[key] for key in ['league','offense','defense','pending'])
            offset=len(state['frame'])
            league_rate,_=league.prior(cfg.baseline)
            for seq,row in enumerate(frame.iloc[offset:].itertuples(index=False),offset):
                # Availability, not merely start order, controls admission. Equal
                # timestamps are excluded, including concurrent slate results.
                league_changed=False
                while pending and pending[0][0] < row.event_date.value:
                    _,_,finished=heapq.heappop(pending)
                    league.append(finished); offense[finished['offense']].append(finished)
                    league_changed=True
                    if finished['expected'] > 0:
                        defense[finished['defense']].append(finished)
                old=defense[row.defense]
                factor=1.
                if len(old)>=cfg.minimum_defense_games:
                    actual=[r['actual'] for r in old]
                    expected=[r['expected'] for r in old]
                    if not all(map(math.isfinite, actual)) or not all(map(math.isfinite,expected)):
                        factor=shrunk_factor(actual,expected,record_weights(old,cfg.defense_half_life,cfg),prior)['mean']
                    else:
                        w,n=_defense_weights(tuple(map(itemgetter('season'),old)),cfg.defense_half_life,
                                             cfg.baseline.prior_season_weight)
                        factor=shrunk_factor(actual,expected,prior_strength=prior,_prepared=(w,n))['mean']
                    factor=float(min(max(factor,cfg.factor_floor),cfg.factor_ceiling))
                self.historical[(component,str(row.game_id),row.offense)]=factor
                if league_changed:
                    league_rate,_=league.prior(cfg.baseline)
                rate,n=offense[row.offense].prior(cfg.baseline)
                expected=0.
                if len(league)>=cfg.minimum_league_games and league_rate is not None and league_rate>0:
                    alpha=n/(n+cfg.offense_prior)
                    neutral=alpha*rate+(1-alpha)*league_rate if rate is not None else league_rate
                    expected=max(0.,neutral*row.exposure)
                record=dict(component=component,game_id=str(row.game_id),offense=row.offense,defense=row.defense,
                            event_date=row.event_date.isoformat(),available_at=row.available_at.isoformat(),season=int(row.season),
                            actual=float(row.actual),exposure=float(row.exposure),expected=float(expected),
                            neutral_actual=float(row.actual)/factor,historical_factor=factor)
                state['records'].append(record)
                heapq.heappush(pending,(row.available_at.value,seq,record))
            state['frame']=frame.copy(deep=True)
        self.records=[record for name in sorted(self._components) for record in self._components[name]['records']]
        self._profile_records=None
        return self

    def freeze_profiles(self):
        """Keep only the exact window per profile after archiving a complete fit.

        Historical neutralization still uses every game. Build the lookup
        before publishing so concurrent market scans are read-only.
        """
        groups = defaultdict(list)
        for record in self.records:
            if record['expected'] > 0:
                groups[record['defense'],record['component']].append(record)
        order = itemgetter('event_date', 'game_id')
        self._profile_records = {key: sorted(rows, key=order)[-self.config.defense_window:]
                                 for key, rows in groups.items()}
        self.records = [row for rows in self._profile_records.values() for row in rows]
        self._components = {}
        self._fit_config = None

    def profile(self, defense, component):
        cfg=self.config
        if self._profile_records is None:
            self._profile_records=defaultdict(list)
            for record in self.records:
                if record['expected']>0:
                    self._profile_records[record['defense'],record['component']].append(record)
        records=self._profile_records.get((defense,component),[])
        records=sorted(records,key=lambda r:(r['event_date'],r['game_id']))[-cfg.defense_window:]
        if len(records)<cfg.minimum_defense_games:
            return None
        prior=cfg.position_prior if component.count(':')>1 else cfg.defense_prior
        fit=shrunk_factor([r['actual'] for r in records],[r['expected'] for r in records],
                          record_weights(records,cfg.defense_half_life,cfg),prior)
        return {**fit,'component':component,'defense':defense,'records':records,
                'mean':float(np.clip(fit['mean'],cfg.factor_floor,cfg.factor_ceiling))}

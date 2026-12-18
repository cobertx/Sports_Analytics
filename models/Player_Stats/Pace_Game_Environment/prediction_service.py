"""Saved snapshots -> reproducible joint simulations -> cached prop estimates.

No HTTP or sportsbook request occurs here. Preparation is an explicit CLI step.
"""
from dataclasses import asdict
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import numpy as np
import pandas as pd
from models.replay import replay_instance, input_digest
from models.league_fit import LatestFit

from sports_analytics.data import DataSourceError
from sports_analytics.result_cache import load_json, save_json
from sports_analytics.nba_markets import NBA_TEAM_CODES
from sports_analytics.nfl_markets import NFL_TEAM_CODES
from .config import MODEL_VERSION, PaceConfig
from .distributions import PaceForecast
from .game_environment import GameEnvironment
from .features import volume_rows
from .pace_model import PaceModel
from models.Player_Stats.Usage_Opportunity.prediction_service import UsageMarketForecast
from .historical_data import PaceHistoryRepository, match_player, identity_name
from models.Player_Stats.Usage_Opportunity.historical_data import eligible_history_pair
from models.Player_Stats.Weighted_Historical_Performance.prediction_service import PlayerHistoryIndex
from models.Player_Stats.Usage_Opportunity.market_comparison import compare_price
from models.Player_Stats.Usage_Opportunity.markets import market_spec, prop_key, quote_index
from models.Player_Stats.Usage_Opportunity.nba_model import simulate_nba, usage_baseline
from models.Player_Stats.Usage_Opportunity.nfl_model import simulate_nfl




class PaceMarketForecast(UsageMarketForecast):
    def detail(self, row):
        fitted = self.forecasts.get(prop_key(row))
        if fitted is None:
            return self.errors.get(prop_key(row), 'PGE unavailable for this market.')
        d = fitted.diagnostics
        e = d['environment']
        unit = e['volume_unit']
        price = self.selection(row)
        comparison = compare_price(price,row.get('odds'))
        baseline = d['baseline_mean']
        baseline_text = f'{baseline:.2f}' if baseline is not None else 'unavailable'
        opportunity = ', '.join(f'{k} {v:.2f}' for k,v in d['opportunity_projection'].items())
        return (f'PGE mean {fitted.mean:.2f}; usage-only baseline {baseline_text}; '
                f'90% interval [{fitted.quantile(.05)}, {fitted.quantile(.95)}]; '
                f'game volume {e["mean_total_volume"]:.2f} {unit}; opportunity: {opportunity}; '
                f'{d["training_games"]} role games; {fitted.simulations:,} simulations; '
                f'latest input {d["last_game_date"]}. '
                + (f'EV/$1 {comparison["expected_net_per_dollar"]:+.3f}. '
                   if comparison['expected_net_per_dollar'] is not None else '')
                + d['limitations'])


class PaceGameEnvironmentMarketService:
    def __init__(self, repository=None, config=None, *, persist=True):
        self.repository = repository or PaceHistoryRepository()
        self.config = config
        self.persist = persist
        self._league_fit = LatestFit()

    def prepare(self, snapshot, refresh=False):
        return self.repository.prepare(snapshot['sport'], snapshot['commence_time'],
                                       [snapshot['home_team'], snapshot['away_team']], refresh)

    def forecast(self, snapshot):
        sport = snapshot['sport']
        if sport == 'NCAAF':
            from models.Player_Stats.Usage_Opportunity.ncaaf_model import CollegePlayerMarketService
            return CollegePlayerMarketService('PGE',self.repository,self.config,persist=self.persist).forecast(snapshot)
        config = self.config or PaceConfig.for_sport(sport)
        if sport not in {'NBA', 'NFL'}:
            raise DataSourceError('Pace & Game Environment is currently available for NBA and NFL only.')
        times = [pd.Timestamp(snapshot[key]) for key in ('pulled_at', 'commence_time')]
        if any(pd.isna(t) or t.tzinfo is None for t in times):
            raise DataSourceError('Snapshot and kickoff timestamps must include a timezone.')
        cutoff = min(times)
        names = [snapshot['home_team'], snapshot['away_team']]
        players, teams = eligible_history_pair(self.repository, sport, snapshot['commence_time'], names, cutoff)
        codes = NBA_TEAM_CODES if sport == 'NBA' else NFL_TEAM_CODES
        clubs = [codes.get(name, name) for name in names]
        all_teams = teams.copy()
        teams = teams[teams.team.isin(clubs)].copy()
        # Retain all clubs while resolving current identity. Otherwise filtering
        # first could erase a player's later trade away from this matchup.
        subjects = {identity_name(row['subject']) for row in snapshot['rows'] if row['market_key'].startswith('player_')}
        player_names = players.entity_name.map(identity_name)
        subject_mask = player_names.isin(subjects)
        players = players[subject_mask].copy()
        if teams.empty or players.empty:
            raise DataSourceError('No saved matchup team/player inputs before the snapshot cutoff. Run Pace_Game_Environment --prepare.')
        signature = sha256(b''.join(path.read_bytes() for path in sorted([*Path(__file__).parent.glob('*.py'), *(Path(__file__).parent.parent/'Usage_Opportunity').glob('*.py')]))).hexdigest()
        common = Path(__file__).parent.parent/'Weighted_Historical_Performance'
        signature = sha256((signature + ''.join(sha256((common/name).read_bytes()).hexdigest() for name in
            ['historical_data.py', 'prediction_service.py', 'markets.py', 'market_comparison.py', '../../season_weights.py'])).encode()).hexdigest()
        fingerprint = input_digest(players, all_teams)
        identity = dict(version=MODEL_VERSION, implementation=signature, input_sha256=fingerprint,
                        config=asdict(config), sport=sport, cutoff=cutoff.isoformat(),
                        snapshot={key: snapshot.get(key) for key in
                                  ['game_id', 'home_team', 'away_team', 'pulled_at', 'commence_time', 'rows']})
        digest = sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
        destination = self.repository.root/'forecasts'/sport.lower()/f'{digest}.json'
        cached = load_json(destination,self.repository.root,identity) if self.persist else None
        if cached is not None:
            try:
                if cached['identity'] == identity:
                    return PaceMarketForecast(
                        {tuple(record['key']): PaceForecast(**record['forecast']) for record in cached['forecasts']},
                        {tuple(record['key']): record['error'] for record in cached['errors']})
            except (KeyError, ValueError, TypeError):
                pass
        def fit_league():
            volumes = volume_rows(sport, all_teams)
            model = PaceModel(config) if share else replay_instance(PaceModel, config)
            return model.fit(volumes), frozenset(zip(volumes.game_id, volumes.team))

        share = self.persist and sport == 'NBA'
        if share:
            key = signature, config, input_digest(all_teams)
            model, valid_keys = self._league_fit.get(key, fit_league)
        else:
            model, valid_keys = fit_league()
        teams = teams[[key in valid_keys for key in zip(teams.game_id,teams.team)]].copy()
        result, matched, failed_players = PaceMarketForecast(), {}, {}
        players['_whp_name'] = player_names[subject_mask].to_numpy()
        player_index = PlayerHistoryIndex(players)
        for row in snapshot['rows']:
            if not row['market_key'].startswith('player_'):
                continue
            key = prop_key(row)
            if market_spec(sport, row['market_key']) is None:
                result.errors[key] = ('PGE requires explicit red-zone opportunities for touchdowns and an order model for '
                                      'first/last scorer. These inputs are not connected; WHP remains a separate option.')
                continue
            if row['subject'] in matched:
                continue
            if row['subject'] in failed_players:
                result.errors[key] = failed_players[row['subject']]
                continue
            try:
                history = match_player(players, snapshot, row['subject'], cutoff,index=player_index)
                latest = history.iloc[-1]
                # Only current-club appearances enter opportunity ratios.
                matched[row['subject']] = dict(team=latest.team, history=history[history.team.eq(latest.team)])
            except ValueError as exc:
                result.errors[key] = str(exc)
                failed_players[row['subject']] = str(exc)
        if matched:
            matched = dict(sorted(matched.items()))
            club_data = {club: rows for club, rows in teams.groupby('team')}
            if set(clubs) != set(club_data):
                raise DataSourceError('Both matchup teams need saved pre-snapshot team history for shared game simulation.')
            rng_seed = int(sha256(f'{sport}:{snapshot["game_id"]}:{config.baseline.seed}'.encode()).hexdigest()[:16], 16)
            engine = simulate_nba if sport == 'NBA' else simulate_nfl
            environment = GameEnvironment(sport,model,clubs,config,np.random.default_rng(rng_seed+1))
            baseline = (usage_baseline(engine,matched,club_data,config.baseline,rng_seed) if sport == 'NBA'
                        else engine(matched,club_data,config.baseline,np.random.default_rng(rng_seed)))
            simulation = engine(matched,club_data,config.baseline,np.random.default_rng(rng_seed),environment=environment)
            diagnostics_by_team = {}
            for row in snapshot['rows']:
                key = prop_key(row)
                if key in result.forecasts or key in result.errors:
                    continue
                spec = market_spec(sport, row['market_key'])
                if spec is None:
                    continue
                subject = row['subject']
                if subject not in simulation.players:
                    result.errors[key] = simulation.errors.get(subject, 'No complete observed history for this player.')
                    continue
                samples = simulation.players[subject]
                if not set(spec.fields) <= set(samples):
                    result.errors[key] = 'The required simulated outcome channels are unavailable.'
                    continue
                values = sum(samples[field] for field in spec.fields)
                club = matched[subject]['team']
                if club not in diagnostics_by_team:
                    diagnostics_by_team[club] = environment.diagnostics(club)
                env = deepcopy(diagnostics_by_team[club])
                baseline_values = baseline.players.get(subject,{})
                diagnostics = {**simulation.diagnostics[subject], 'model_version': MODEL_VERSION,
                               'environment': env,
                               'baseline_mean': float(sum(baseline_values[f] for f in spec.fields).mean()) if set(spec.fields)<=set(baseline_values) else None,
                               'last_game_date': max(env['last_game_date'],simulation.diagnostics[subject]['last_game_date']),
                               'limitations': 'Market-blind empirical pace/script scenarios. Box-score role proxies; no live injury, route, tracking, weather or red-zone feed. NFL TD/order props unsupported.',
                               'as_of': cutoff.isoformat(), 'input_sha256': fingerprint,
                               'implementation': signature, 'config': asdict(config)}
                result.forecasts[key] = PaceForecast.from_samples(values, diagnostics)
        if not self.persist:
            return result
        evaluations = []
        indexed_quotes = quote_index(snapshot['rows'])
        for row in snapshot['rows']:
            if not row['market_key'].startswith('player_'):
                continue
            price = result.selection(row)
            opposite = {'Over': 'Under', 'Under': 'Over'}.get(row['selection'])
            quotes = indexed_quotes.get((*prop_key(row), row['line'], opposite), [])
            evaluations.append(dict(subject=row['subject'], market=row['market_key'], line=row['line'], selection=row['selection'],
                **compare_price(price, row['odds'], quotes[0] if len(quotes) == 1 else None),
                win=price.win if price else None, loss=price.loss if price else None, push=price.push if price else None,
                detail=result.detail(row)))
        save_json(destination, dict(identity=identity,
            forecasts=[dict(key=list(key), forecast=asdict(value)) for key, value in result.forecasts.items()],
            errors=[dict(key=list(key), error=value) for key, value in result.errors.items()], evaluations=evaluations),self.repository.root)
        return result

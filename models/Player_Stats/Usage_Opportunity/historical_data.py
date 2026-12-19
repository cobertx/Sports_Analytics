"""Saved player and team inputs; downloads require the explicit preparation CLI."""
from pathlib import Path
import pandas as pd
from models.replay import replay_repository
from sports_analytics.data import DataSourceError, Query
from sports_analytics.history_freshness import scan_inputs
from sports_analytics.nba_model_data import with_player_minutes
from sports_analytics.service import DataService
from models.Player_Stats.Weighted_Historical_Performance.historical_data import (
    PlayerHistoryRepository, model_frame, saved_queries, seasons_for, identity_name, atomic_json,
)
from models.Player_Stats.Weighted_Historical_Performance.prediction_service import WHPMarketService, PlayerHistoryIndex
from .errors import UsageOpportunityError

ROOT = Path(__file__).resolve().parents[3] / 'data/modeling/player_stats/usage_opportunity'
TEAM_ALIASES = {
    'NBA': {'WSH': 'WAS', 'BRK': 'BKN', 'CHO': 'CHA', 'PHO': 'PHX'},
    'NFL': {'WAS': 'WSH', 'LA': 'LAR', 'JAC': 'JAX'},
    None: {'WAS': 'WSH', 'LA': 'LAR', 'JAC': 'JAX', 'BRK': 'BKN', 'CHO': 'CHA', 'PHO': 'PHX'},
}


def eligible(frame, cutoff, sport=None):
    cutoff = pd.Timestamp(cutoff)
    if cutoff.tzinfo is None or pd.isna(cutoff):
        raise UsageOpportunityError('Forecast timestamps must include a timezone.')
    data = model_frame(frame)
    data = data[data.event_date.lt(cutoff) & data.available_at.lt(cutoff)
                & data.available_at.ge(data.event_date)].copy()
    data['game_id'] = data.game_id.astype(str)
    data['entity_id'] = data.entity_id.astype(str)
    # Washington's canonical NBA code is WAS; WSH belongs to the NFL mapping.
    # Normalize opponents too, so paired game and defensive joins agree.
    aliases = TEAM_ALIASES.get(sport, {})
    for column in ('team', 'opponent'):
        if column in data:
            data[column] = data[column].astype('string').replace(aliases)
    if data.duplicated(['game_id', 'entity_id']).any():
        data = data.drop_duplicates()
        if data.duplicated(['game_id', 'entity_id']).any():
            raise UsageOpportunityError('Conflicting duplicate game identities in historical data.')
    return data.sort_values(['event_date', 'game_id', 'entity_id'])


class UsageHistoryRepository:
    def __init__(self, data=None, root=None, player_repository=None):
        self.players = player_repository or PlayerHistoryRepository(data=data)
        self.data = data or self.players.data
        self.root = Path(root or ROOT)

    def load_college(self, start, teams, *, include_opponent_cache=False):
        from sports_analytics.ncaaf_model_data import NcaafModelData,seasons_for_start
        data=NcaafModelData(directory=self.players.college_directory)
        through=seasons_for_start(start)[-1]
        options={'include_opponent_cache':True} if include_opponent_cache and isinstance(self.players,PlayerHistoryRepository) else {}
        return self.players.load('NCAAF',start,teams,**options),data.player_team_frames(data.saved_seasons('player_team_games',through))

    @replay_repository
    def load(self, sport, start, teams):
        if sport == 'NCAAF':
            return self.load_college(start,teams)
        if sport not in {'NBA', 'NFL'}:
            raise DataSourceError('Usage & Opportunity is currently available for NBA and NFL only.')
        players = self.players.load(sport, start, teams)
        frames = []
        for query in saved_queries(self.data, sport, 'team', seasons_for(sport, start)):
            saved = self.data.cached(self.data.key(query))
            if saved is not None:
                frames.append(saved.frame)
        if not frames:
            raise DataSourceError('Usage & Opportunity needs saved team history as well as player history. Run its --prepare CLI.')
        team_data = pd.concat(frames, ignore_index=True)
        if sport == 'NFL' and self.players.schedule_path.exists():
            schedule = pd.read_csv(self.players.schedule_path, dtype={'game_id': str}, usecols=['game_id', 'gameday'])
            dates = schedule.drop_duplicates('game_id', keep=False).set_index('game_id').gameday
            team_data['event_date'] = pd.to_datetime(team_data.event_date, utc=True, errors='coerce', format='mixed').fillna(
                pd.to_datetime(team_data.game_id.astype(str).map(dates), utc=True, errors='coerce'))
        return players, team_data

    def prepare(self, sport, start, teams=(), refresh=False):
        if sport == 'NCAAF':
            from sports_analytics.ncaaf_model_data import NcaafModelData
            data=NcaafModelData(directory=self.players.college_directory)
            _,notices=data.prepare(teams,start,refresh)
            data.prepare_player_inputs(teams,start,refresh)
            return ' '.join(notices)
        if sport not in {'NBA', 'NFL'}:
            raise DataSourceError('Usage & Opportunity preparation supports NBA and NFL only.')
        notices = [self.players.prepare(sport, start, teams, refresh)]
        total = 0
        for year in seasons_for(sport, start):
            for phase in ('regular', 'postseason'):
                query = Query(sport, year, 'team', phase)
                try:
                    saved = self.data.cached(self.data.key(query))
                    result = saved if saved is not None and not refresh else self.data.load(query, refresh=refresh)
                    total += len(result.frame)
                    if result.notice:
                        notices.append(result.notice)
                except DataSourceError as exc:
                    notices.append(f'{sport} {year} {phase}: {exc}')
        if not total:
            raise DataSourceError('No team history prepared. ' + ' '.join(notices))
        return f'{total:,} saved team-game rows. ' + ' '.join(dict.fromkeys(notices))


def eligible_history_pair(repository, sport, start, names, cutoff):
    """Share the league-wide NBA tables only for matching saved sources."""
    def prepare():
        players, teams = repository.load(sport, start, names)
        players, teams = eligible(players, cutoff, sport), eligible(teams, cutoff, sport)
        # ESPN team boxes omit minutes. Without them the opportunity and
        # rotation windows silently skip the current season. Reconcile only
        # eligible boxes, before narrowing the rows to the quoted players.
        if sport == 'NBA' and ('min' not in teams or teams['min'].isna().any()):
            teams = with_player_minutes(teams, players)
        return players, teams

    inputs = scan_inputs()
    if sport != 'NBA' or inputs is None:
        return prepare()
    from models.Player_Stats.Opponent_Adjusted_Matchup.historical_data import MatchupHistoryRepository
    from models.Player_Stats.Pace_Game_Environment.historical_data import PaceHistoryRepository
    from sports_analytics.page_cache import forecast_revision
    # All three built-in repositories read identical NBA sources. Keep custom
    # adapters independent, even when they advertise the same database path.
    if (type(repository) not in (UsageHistoryRepository, MatchupHistoryRepository, PaceHistoryRepository)
            or type(repository.players) is not PlayerHistoryRepository
            or type(repository.data) is not DataService or type(repository.players.data) is not DataService):
        return prepare()
    key = ('player boxes', start, tuple(names), cutoff.isoformat(), repository.data.path,
           repository.players.data.path, repository.players.root,
           repr(forecast_revision(repository.data, sport)), repr(forecast_revision(repository.players, sport)))
    players, teams = inputs.get(key, prepare)
    return players.copy(), teams.copy()


def match_player(data, snapshot, subject, cutoff, *, index=None):
    # Share the existing exact identity + latest known team rules, not the WHP
    # statistical engine. This also rejects stale/ambiguous name matches.
    return WHPMarketService._player(data, snapshot, subject, cutoff,index=index)

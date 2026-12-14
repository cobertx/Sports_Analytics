"""Backfill missing college model inputs from completed ESPN box scores."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path

import numpy as np
import pandas as pd

from models.Player_Stats.Weighted_Historical_Performance.historical_data import cfbd_player_rows, model_frame

from .data import DataSourceError, HttpClient, numeric_stats
from .ncaaf_model_data import NcaafModelData, aggregate_games, college_player_team_rows, save_results, seasons_for_start
from .nfl_model_data import atomic_text


BASE = 'https://site.api.espn.com/apis/site/v2/sports/football/college-football'
BOX_VOLUME = 'ESPN box passing attempts + rushing attempts'
PPA_VOLUME = 'CFBD archived PPA plays'
PLAYER_FIELDS = {
    'passing': {'completions/passingAttempts': 'C/ATT', 'passingYards': 'YDS',
                'passingTouchdowns': 'TD', 'interceptions': 'INT'},
    'rushing': {'rushingAttempts': 'CAR', 'rushingYards': 'YDS', 'rushingTouchdowns': 'TD'},
    'receiving': {'receptions': 'REC', 'receivingYards': 'YDS', 'receivingTouchdowns': 'TD'},
}


def observed_box(game_id, year, school_id, payload, names):
    """Join two final team boxes and preserve ESPN's explicit player statistics."""
    header = payload['header']
    competition, = header['competitions']
    season = header['season']
    phase = {2: 'regular', 3: 'postseason'}[season['type']]
    if (str(header['id']) != game_id or str(competition['id']) != game_id or season['year'] != year
            or competition['status']['type']['completed'] is not True):
        raise DataSourceError('ESPN box does not match a completed scheduled game.')
    event_date = pd.Timestamp(competition['date'])
    if pd.isna(event_date) or event_date.tzinfo is None:
        raise DataSourceError('ESPN box needs a timestamped start.')
    competitors = {side['homeAway']: side for side in competition['competitors']}
    game = dict(id=game_id, season=year, seasonType=phase, week=header['week'], completed=True,
                startDate=event_date.isoformat(), neutralSite=competition.get('neutralSite', False))
    schools = {}
    for name in ('home', 'away'):
        side = competitors[name]
        team_id = str(side['id'])
        school = names.get(team_id) or side['team']['location']
        schools[team_id] = school
        game.update({f'{name}Id': team_id, f'{name}Team': school, f'{name}Points': int(side['score'])})
    if len(schools) != 2 or school_id not in schools:
        raise DataSourceError('ESPN final does not include the requested school and opponent.')

    box = payload['boxscore']
    teams = []
    for side in box['teams']:
        team_id = str(side['team']['id'])
        observed = {stat['name']: stat['displayValue'] for stat in side['statistics']}
        numbers = numeric_stats(observed)
        if not {'attempts', 'completions', 'rushing_attempts'} <= numbers.keys():
            raise DataSourceError('ESPN team box is missing observed pass or rush attempts.')
        if not 0 <= numbers['completions'] <= numbers['attempts'] or numbers['rushing_attempts'] < 0:
            raise DataSourceError('ESPN team box includes invalid opportunity totals.')
        teams.append(dict(team=schools[team_id], teamId=team_id,
                          stats=[dict(category=key, stat=value) for key, value in observed.items()]))
    if len(teams) != 2 or {side['teamId'] for side in teams} != set(schools):
        raise DataSourceError('Both ESPN side totals are required.')

    players = []
    sides = [side for side in box.get('players', []) if str(side['team']['id']) == school_id]
    for side in sides:
        for group in side['statistics']:
            labels = PLAYER_FIELDS.get(group['name'])
            if labels is None:
                continue
            types = []
            for index, key in enumerate(group['keys']):
                if key not in labels:
                    continue
                athletes = [dict(id=row['athlete']['id'], name=row['athlete']['displayName'], stat=row['stats'][index])
                            for row in group['athletes'] if row.get('athlete', {}).get('id') and index < len(row.get('stats', []))]
                types.append(dict(name=labels[key], athletes=athletes))
            players.append(dict(name=group['name'], types=types))
    return game, dict(id=game_id, teams=teams), dict(id=game_id, teams=[dict(team=schools[school_id], categories=players)])


def prepare_espn(college, displays, start, *, cached_only=False, append_finals=False):
    """Populate missing school-season CSVs or append newly completed games."""
    raw = college.directory / 'raw'
    catalog = json.loads((college.directory / 'schools.json').read_text(encoding='utf-8'))
    names = {str(team['id']): team['school'] for team in catalog if team.get('id')}
    ids = {school: team_id for team_id, school in names.items()}
    before = pd.Timestamp(start)
    if pd.isna(before) or before.tzinfo is None:
        raise ValueError('Use a timezone-aware matchup start.')

    def source(name, endpoint, params):
        path = raw / name
        if path.is_file() and (cached_only or not append_finals or 'schedule' not in endpoint):
            return json.loads(path.read_text(encoding='utf-8'))
        if cached_only:
            raise DataSourceError(f'Missing saved ESPN archive {name}.')
        payload = HttpClient(retry_rate_limit=False).json(BASE + endpoint, params=params)
        record = payload['events'] if 'schedule' in endpoint else {key: payload[key] for key in ('header', 'boxscore')}
        atomic_text(path, json.dumps(record))
        return record

    report = []
    with ThreadPoolExecutor(max_workers=4) as workers:
        for display in displays:
            school = college.resolve_school(display)
            school_id = ids[school]
            seasons = seasons_for_start(start)
            for year in seasons[-1:] if append_finals else seasons:
                paths = [college.team_path(year, school), college.player_team_path(year, school), college.player_path(year, school)]
                if not append_finals and all(path.is_file() for path in paths):
                    continue
                game_ids = set()
                for phase in (2, 3):
                    schedule = source(f'espn_schedule_{year}_{school_id}_{phase}.json', f'/teams/{school_id}/schedule',
                                      {'season': year, 'seasontype': phase})
                    game_ids.update(str(event['id']) for event in schedule
                                    if event['competitions'][0]['status']['type']['completed'] is True
                                    and pd.Timestamp(event['competitions'][0]['date']) < before)
                existing = {}
                if append_finals:
                    for path in paths:
                        if path.is_file():
                            existing[path] = pd.read_csv(path, dtype={'game_id': str, 'entity_id': str, 'team_id': str})
                    if len(existing) == len(paths):
                        game_ids.difference_update(set.intersection(*(set(frame.game_id) for frame in existing.values())))
                    if not game_ids:
                        report.append(f'{school} {year}: saved history covers all completed ESPN games.')
                        continue

                def load(game_id):
                    try:
                        payload = source(f'espn_box_{game_id}.json', '/summary', {'event': game_id})
                        return observed_box(game_id, year, school_id, payload, names)
                    except (DataSourceError, OSError, KeyError, IndexError, TypeError, ValueError):
                        return None

                available = [record for record in workers.map(load, sorted(game_ids)) if record]
                if not available:
                    report.append(f'{school} {year}: no complete ESPN boxes available.')
                    continue
                games, teams, players = zip(*available)
                paired = aggregate_games(games, [], teams).assign(volume_source=BOX_VOLUME)
                totals = college_player_team_rows(games, teams)
                athletes = cfbd_player_rows(games, players, school)
                if not athletes.empty:
                    athletes = model_frame(athletes)
                for path, frame, keys in zip(paths, (paired, totals, athletes),
                                             (['game_id', 'team'], ['game_id', 'team'], ['game_id', 'entity_id'])):
                    if frame.empty or (path.is_file() and not append_finals):
                        continue
                    rows = frame.assign(history_source='ESPN')
                    if path in existing:
                        previous = existing[path]
                        rows = rows[~rows.game_id.isin(previous.game_id)]
                        if rows.empty:
                            continue
                        rows = pd.concat([previous, rows], ignore_index=True)
                    save_results(path, rows, keys)
                    if path == paths[0]:
                        metadata = path.with_suffix('.manifest.json')
                        manifest = json.loads(metadata.read_text(encoding='utf-8')) if append_finals and metadata.is_file() else {}
                        manifest.setdefault('source','ESPN completed team boxes')
                        manifest.update(version=1, school=school, season=year, games=rows.game_id.nunique(),
                                        fetched_at=datetime.now(timezone.utc).isoformat(),
                                        availability='Game start + 8 hours unless the final was already observed')
                        atomic_text(metadata, json.dumps(manifest, indent=2))
                report.append(f'{school} {year}: {paired.game_id.nunique() if not paired.empty else 0} paired games, '
                              f'{len(athletes)} player rows, {len(game_ids) - len(available)} incomplete boxes skipped.')
    return report


def attach_archived_ppa(college, displays, year, archive):
    """Accept a play-archive aggregate only after matching saved CFBD games exactly."""
    rated = pd.read_csv(archive, dtype={'game_id': str}).rename(columns={'pos_team': 'team', 'size': 'plays'})
    values = rated[['plays', 'mean', 'sum']].to_numpy(dtype=float)
    if (rated.duplicated(['game_id', 'team']).any() or not np.isfinite(values).all()
            or not rated.plays.gt(0).all() or not rated.plays.mod(1).eq(0).all()
            or not np.allclose(rated['mean'], rated['sum'] / rated.plays, rtol=0, atol=1e-10)):
        raise DataSourceError('The archived PPA rows are inconsistent.')
    rated = rated.set_index(['game_id', 'team'])
    checked = set()
    for path in (college.directory / 'raw').glob(f'advanced_{year}_*.json'):
        for row in json.loads(path.read_text(encoding='utf-8')):
            for team, official in ((row['team'], row['offense']), (row['opponent'], row['defense'])):
                key = (str(row['gameId']), team)
                if key not in rated.index or any(official.get(field) is None for field in ('plays', 'ppa', 'totalPPA')):
                    continue
                observed = rated.loc[key, ['plays', 'mean', 'sum']].to_numpy(dtype=float)
                if not np.allclose(observed, [official['plays'], official['ppa'], official['totalPPA']], rtol=0, atol=1e-8):
                    raise DataSourceError(f'Archived PPA differs from saved CFBD for {team} in game {key[0]}.')
                checked.add(key)
    if not checked:
        raise DataSourceError('No saved official CFBD games are available to validate this PPA archive.')

    report = [f'{year} archived PPA matched {len(checked)} saved CFBD team-game samples.']
    for display in displays:
        school = college.resolve_school(display)
        path = college.team_path(year, school)
        if not path.is_file():
            continue
        frame = pd.read_csv(path, dtype={'game_id': str, 'team_id': str})
        if 'history_source' not in frame or not frame.history_source.eq('ESPN').all():
            continue
        own = rated.reindex(pd.MultiIndex.from_frame(frame[['game_id', 'team']])).reset_index(drop=True)
        opponent = rated.reindex(pd.MultiIndex.from_arrays([frame.game_id, frame.opponent])).reset_index(drop=True)
        available = own.plays.notna() & opponent.plays.notna()
        for prefix, stats in (('off', own), ('def', opponent)):
            side = 'offensive' if prefix == 'off' else 'defensive'
            for column, source in ((f'{side}_plays', 'plays'), (f'{prefix}_ppa', 'mean'), (f'{prefix}_ppa_sum', 'sum')):
                frame.loc[available, column] = stats.loc[available, source]
        frame.loc[available, 'volume_source'] = PPA_VOLUME
        if not available.any():
            continue
        atomic_text(path, frame.to_csv(index=False))
        manifest_path = path.with_suffix('.manifest.json')
        manifest = json.loads(manifest_path.read_text(encoding='utf-8'))
        games = frame.loc[available, 'game_id'].nunique()
        manifest.update(ppa_games=games, ppa_source='SportsDataverse CFBD play-by-play PPA',
                        ppa_archive_sha256=sha256(Path(archive).read_bytes()).hexdigest(), verified_cfbd_team_games=len(checked))
        atomic_text(manifest_path, json.dumps(manifest, indent=2))
        report.append(f'{school} {year}: attached CFBD PPA to {games} paired games.')
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--teams', nargs='+', required=True)
    parser.add_argument('--start', required=True, help='Matchup start with timezone.')
    parser.add_argument('--cached-only', action='store_true')
    parser.add_argument('--append-finals', action='store_true')
    parser.add_argument('--ppa-archive', type=Path, help='School-season CFBD play-archive aggregates to validate and attach.')
    args = parser.parse_args()
    college = NcaafModelData()
    for message in prepare_espn(college, args.teams, args.start, cached_only=args.cached_only,
                                append_finals=args.append_finals):
        print(message)
    if args.ppa_archive:
        for message in attach_archived_ppa(college, args.teams, seasons_for_start(args.start)[-1], args.ppa_archive):
            print(message)


if __name__ == '__main__':
    main()

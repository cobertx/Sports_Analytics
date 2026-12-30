"""Local Quick Filtering reports; browsing never pulls prices or runs models."""
from datetime import datetime, timezone
from contextlib import contextmanager, closing
from hashlib import sha256
import json
import math
from pathlib import Path
import re
import sqlite3
import zlib
from models.season_weights import POLICY_VERSION

from .data import DataSourceError
from .availability import OUT
from . import injury_history, nba_quick_probability
from .kalshi import parse_time
from .nfl_markets import SPORTSBOOKS, DEDICATED_SPORTSBOOKS
from app.sections.markets.market_view import MARKET_NAMES, selection_text

SPORTS = {'NBA', 'NFL', 'NCAAF'}
SAVED_SPORTSBOOKS = set(SPORTSBOOKS)
PROVIDERS = SAVED_SPORTSBOOKS | {'Kalshi', 'Polymarket'}


def scan_absences(ranked):
    """Keep the scan's team identities even when no method adjusted a line."""
    return [[p['team'], p['player']] for p in (ranked.get('injury_report') or {}).get('players', [])
            if p['status'].casefold() in OUT and not p.get('return_by_game')]


def completed_scan(ranked):
    """A roster exclusion can clear a prior pick even on a player-only scan."""
    checks = (ranked.get('injury_report') or {}).get('role_checks', {})
    return bool(ranked['evaluated'] or not ranked['unavailable'] or
                any(check['withheld'] for check in checks.values()))


def route(value):
    found = re.fullmatch(r'#(nba|nfl|ncaaf)-filtered-results', value or '')
    return found[1].upper() if found else None


class FilteredResults:
    def __init__(self, path=None, now=None, *, history_path=None):
        self.path = Path(path or Path(__file__).resolve().parents[1]/'data/cache/filtered_results.sqlite3')
        self.history_path = Path(history_path) if history_path else self.path.with_name('sports.sqlite3')
        self.now = now or (lambda:datetime.now(timezone.utc))

    def nba_history(self, snapshot, ranked, criteria, *, provider='FanDuel'):
        """Optional read-only context. Missing local results must never block a scan."""
        from .nba_quick_audit import market_group, prior_results
        if snapshot.get('sport') != 'NBA' or ranked.get('custom_criteria'):
            return []
        methods = {}
        for item in ranked['matches']:
            group = market_group(item.get('target') or item.get('row') or {})
            if group and item.get('estimates'):
                method_set = ', '.join(sorted(e['method'] for e in item['estimates']))
                methods.setdefault(group, set()).add(method_set)
        if not methods:
            return []
        try:
            cutoff = min(parse_time(snapshot['pulled_at']), parse_time(snapshot['commence_time']))
            return prior_results(self.path, self.history_path, cutoff, criteria, methods,
                                 policy=ranked.get('probability_policy'), provider=provider)
        except (sqlite3.Error, OSError, ValueError, TypeError, KeyError, zlib.error):
            return []

    def attach_history(self, snapshot, ranked, criteria, provider, *, start=None, quote_time=None):
        """Attach source-specific history and validate NBA confidence before saving."""
        if snapshot.get('sport') not in {'NBA','NFL'} or not ranked['matches']:
            return
        from .nba_quick_audit import comparable_band
        items=[item for item in ranked['matches'] if item.get('provider',provider)==provider]
        # A saved quote may be repriced with a newer analysis timestamp.
        # Calibration must still stop at the original quote.
        source=dict(snapshot,pulled_at=quote_time or snapshot.get('pulled_at') or snapshot.get('fetched_at'),
                    commence_time=start or snapshot.get('commence_time'))
        report = ranked.get('injury_report') or {}
        if report.get('teams'):
            absent = scan_absences(ranked)
            records = [dict(sport=source['sport'], matchup=' at '.join(report['teams']), start=source['commence_time'],
                            quote_time=source['pulled_at'], target=item.get('target') or item.get('row'),
                            injury_impact=item.get('injury_impact'), absences=absent) for item in items]
            injury_history.attach(records, self.history_path)
            for item, record in zip(items, records):
                if record.get('injury_history'):
                    item['injury_history'] = record['injury_history']
        if snapshot['sport'] != 'NBA':
            return
        history=self.nba_history(source,dict(ranked,matches=items),criteria,provider=provider)
        prior = ranked.setdefault('prior_results', [])
        prior[:] = [entry for entry in prior if entry.get('provider') != provider]
        prior.extend(dict(entry,provider=provider) for entry in history if entry.get('bands'))
        for item in items:
            band=comparable_band(item,history)
            if band:
                item['prior_band']=band
        nba_quick_probability.apply_calibration(ranked, items, history, provider, criteria)

    @contextmanager
    def connect(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(self.path, timeout=15)
        try:
            with connection:
                connection.execute('''CREATE TABLE IF NOT EXISTS quick_runs (
                    run_id TEXT PRIMARY KEY, sport TEXT NOT NULL, provider TEXT NOT NULL,
                    game_id TEXT NOT NULL, starts REAL NOT NULL, completed REAL NOT NULL, payload TEXT NOT NULL)''')
                connection.execute('CREATE INDEX IF NOT EXISTS quick_games ON quick_runs(sport, provider, game_id, completed DESC)')
                yield connection
        finally:
            connection.close()

    def save(self, snapshot, ranked, criteria, *, provider='FanDuel', game=None, request=None):
        sport = snapshot.get('sport');game_id = str(snapshot.get('game_id', ''))
        if sport not in SPORTS or provider not in PROVIDERS:
            raise ValueError('Choose a supported sport and source for filtered results.')
        if not re.fullmatch(r'[A-Za-z0-9_.-]{1,200}',game_id):
            raise ValueError('The filtered game has no valid identifier.')
        start = parse_time(snapshot.get('commence_time') if provider in SAVED_SPORTSBOOKS else (game or {}).get('start'))
        if not start:
            raise ValueError('The filtered game needs its scheduled start.')
        if provider in SAVED_SPORTSBOOKS:
            matchup = snapshot['away_team']+' at '+snapshot['home_team']
            prefix = '-draftkings' if provider == 'DraftKings' else ''
            href = f'#{sport.lower()}{prefix}-game-{game_id}'
            if provider=='BetMGM':
                href=f'#{sport.lower()}-betmgm-market?game={game_id}'
        else:
            from app.sections.exchanges.kalshi_view import matchup as teams
            resolved = teams(game)
            matchup = ' at '.join(team['name'] for team in resolved[0]) if resolved else game.get('title',game_id)
            href = f'#{sport.lower()}-{provider.lower()}-game-{game_id}'
        report = dict(sport=sport,provider=provider,game_id=game_id,matchup=matchup,start=start.isoformat(),
            href=href,quote_time=snapshot.get('pulled_at') or snapshot.get('fetched_at'),criteria=criteria,
            request=request,absences=scan_absences(ranked),
            matches=self._matches(sport,provider,ranked['matches']),weighting_policy=POLICY_VERSION)
        if ranked.get('calibration_excluded'):
            report['calibration_excluded'] = self._matches(sport,provider,ranked['calibration_excluded'])
        return self._write(report)

    def save_summary(self,bundle,ranked,criteria,request=None):
        """Keep combined scans separate from each source's most recent standalone run."""
        game=bundle['game']
        sport=bundle['sport']
        for name,record in bundle['providers'].items():
            if record.get('snapshot'):
                self.attach_history(record['snapshot'],ranked,criteria,name,start=game['start'])
        provider=DEDICATED_SPORTSBOOKS.get(bundle.get('mode'))
        if provider:
            snapshot=bundle['providers'][provider]['snapshot']
            dedicated = dict(ranked)
            for key in ('matches', 'calibration_excluded'):
                dedicated[key] = [{**item,'row':snapshot['rows'][item['index']]} for item in ranked.get(key, ())]
            return self.save(snapshot,dedicated,criteria,provider=provider,request=request)
        game_id=str(game['id'])
        start=parse_time(game['start'])
        if sport not in SPORTS or not game_id.isdigit() or not start:
            raise ValueError('The filtered game needs a supported sport, game identifier and start time.')
        selections = {key: [] for key in ('matches', 'calibration_excluded') if key in ranked}
        for name,source in bundle['providers'].items():
            snapshot=source.get('snapshot')
            if not snapshot:
                continue
            stamp=snapshot.get('pulled_at') or snapshot.get('fetched_at')
            for key, records in selections.items():
                items=[{**item,'row':snapshot['rows'][item['index']]}
                       for item in ranked[key] if item['provider']==name]
                records.extend(dict(item,provider=name,channel='Market Summary',quote_time=stamp)
                               for item in self._matches(sport,name,items))
        return self._write(dict(sport=sport,provider='Market Summary',game_id=game_id,
            matchup=game['away']['name']+' at '+game['home']['name'],start=start.isoformat(),
            href=f'#{sport.lower()}-market-summary?game={game_id}',quote_time=None,criteria=criteria,
            request=request,absences=scan_absences(ranked),weighting_policy=POLICY_VERSION,**selections))

    @staticmethod
    def _matches(sport,provider,items):
        matches = []
        seen = set()
        for item in items:
            row = item['row']
            probability, implied, edge = (item[key] for key in ('probability','implied','edge'))
            if (not all(isinstance(value,(int,float)) and math.isfinite(value) for value in (probability,implied,edge))
                    or not 0 <= probability <= 1 or not 0 <= implied <= 1):
                raise ValueError('Filtered results need finite probabilities, prices and edges.')
            if provider in SAVED_SPORTSBOOKS:
                key = (row['market_key'],row['subject'],row['selection'],row.get('line'))
                selection = selection_text(row)
                direction = row['selection']
                market = row['market'] if provider=='DraftKings' else MARKET_NAMES.get(row['market_key'],(row['market'],))[0]
                category = 'Player Props' if row['market_key'].startswith('player_') else 'Game Lines'
                odds = row.get('odds')
            else:
                side = item['side']
                key = (row['ticker'],side)
                direction = side.title()
                label = row.get(f'{side}_label') or direction
                if provider == 'Polymarket':
                    direction = label
                selection = row['title']
                if label != direction and label != row.get('no_label' if side == 'yes' else 'yes_label'):
                    selection += ' — '+label
                market = row.get('section') or row.get('event_title') or row['title']
                category = row['category']
                odds = 100*(1-implied)/implied if 0 < implied <= .5 else -100*implied/(1-implied) if .5 < implied < 1 else None
            if key in seen:
                continue
            seen.add(key)
            matches.append(dict(selection=selection,direction=direction,market=market,category=category,probability=probability,
                implied=implied,edge=edge,odds=odds,method=item['method'],estimates=item.get('estimates',[])))
            if sport in {'NBA','NFL'}:
                target=item.get('target') or (row if provider in SAVED_SPORTSBOOKS else None)
                if target:
                    matches[-1]['target']={k:target.get(k) for k in ('market_key','subject','selection','line')}
                    matches[-1]['target']['opposite']=bool(item.get('invert')) != (item.get('side')=='no')
            if item.get('injury_impact'):
                matches[-1]['injury_impact']=item['injury_impact']
            if item.get('role_context'):
                matches[-1]['role_context']=item['role_context']
            if sport == 'NBA' and item.get('prior_band'):
                matches[-1]['prior_band'] = item['prior_band']
            if provider in {'FanDuel', 'Kalshi'} and sport == 'NBA' and item.get('probability_policy'):
                matches[-1].update(probability_policy=item['probability_policy'],
                                   raw_probability=item['raw_probability'])
                if item.get('calibration'):
                    matches[-1]['calibration'] = item['calibration']
        return matches

    def _write(self,report):
        sport,provider,game_id=(report[key] for key in ('sport','provider','game_id'))
        start=parse_time(report['start'])
        # Re-rendering the same completed scan must not duplicate its report.
        run_id = sha256(json.dumps(report,sort_keys=True,allow_nan=False).encode()).hexdigest()
        report.update(run_id=run_id,saved_at=self.now().isoformat())
        try:
            with self.connect() as connection:
                connection.execute('INSERT OR IGNORE INTO quick_runs VALUES (?,?,?,?,?,?,?)',
                    (run_id,sport,provider,game_id,start.timestamp(),self.now().timestamp(),json.dumps(report,allow_nan=False)))
        except sqlite3.Error as exc:
            raise DataSourceError('The filtered-results report could not be saved locally.') from exc
        return run_id

    def upcoming(self, sport, scope='latest'):
        if sport not in SPORTS or scope not in {'latest','all'}:
            raise ValueError('Choose a sport and saved-run view.')
        if not self.path.exists():
            return []
        with closing(sqlite3.connect(self.path,timeout=15)) as connection:
            rows = connection.execute('''SELECT payload FROM (
                SELECT payload, ROW_NUMBER() OVER (
                    PARTITION BY provider,game_id ORDER BY completed DESC,rowid DESC) AS position,
                    FIRST_VALUE(starts) OVER (
                    PARTITION BY provider,game_id ORDER BY completed DESC,rowid DESC) AS latest_start
                FROM quick_runs WHERE sport=?) WHERE latest_start>? AND (?='all' OR position=1)''',
                (sport,self.now().timestamp(),scope)).fetchall()
        result = []
        for (payload,) in rows:
            report = json.loads(payload)
            current=report.get('weighting_policy')==POLICY_VERSION
            if scope=='latest' and not current:
                continue
            for index,match in enumerate(report['matches']):
                result.append({**{key:report[key] for key in
                    ('sport','provider','game_id','matchup','start','href','quote_time','criteria','run_id','saved_at')},
                    **match,'id':report['run_id']+':'+str(index),'absences':report.get('absences',[]),
                    'weighting_policy':report.get('weighting_policy'),
                    'weighting':'Current-season priority' if current else 'Earlier weighting; rerun Quick Filtering'})
        return sorted(result,key=lambda row:(-row['probability'],-row['edge'],row['start'],row['provider'],row['id']))

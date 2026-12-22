"""Public, read-only Kalshi sports markets. No credentials or trading endpoints."""
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
import csv
import hashlib
import io
import json
from pathlib import Path
import re
import sqlite3
from threading import RLock
from urllib.parse import quote

from .data import DataSourceError, HttpClient
from .nfl_model_data import atomic_text
from .cache_refresh import RefreshQueue

BASE = 'https://external-api.kalshi.com/trade-api/v2'
DOCS = 'https://docs.kalshi.com/getting_started/quick_start_market_data'
SPORTS = {'NBA', 'NFL', 'NCAAF'}
CATEGORIES = ['Game Lines', 'Player Props', 'Passing Props', 'Receiving Props', 'Rushing Props',
              'Touchdowns & Scoring', 'Protected Props', 'Periods & Team Props', 'Other Markets']
ALL_MARKETS = 'All Markets'
GAME_ARCHIVE = 'game:'
NBA_TABS = {
    'Points': {'PTS'}, 'Rebounds': {'REB'}, 'Assists': {'AST'}, 'Threes': {'3PT'},
    'Combos': {'PRA', 'PR', 'PA', 'RA'}, 'Defense': {'STL', 'BLK', 'STOCK'},
    'Turnovers': {'TOV'},
}
ARCHIVE_NAME = re.compile(r'\d{8}T\d{12}Z_[a-f0-9]{12}\.json')
ROOT = Path(__file__).resolve().parents[1]


def ticker(value):
    return isinstance(value, str) and bool(re.fullmatch(r'[A-Z0-9][A-Z0-9_.-]{0,199}', value))


def category(sport, event_ticker):
    family = event_ticker.split('-', 1)[0].removeprefix('KX' + sport)
    if family in {'GAME', 'SPREAD', 'TOTAL', 'TEAMTOTAL'}:
        return 'Game Lines'
    if family.endswith('PROT'):
        return 'Protected Props'
    if re.match(r'[1-4][HQ]', family) or family.startswith('TEAM'):
        return 'Periods & Team Props'
    if sport == 'NBA' and (family in {'2D', '3D', 'DD'} or any(family in group for group in NBA_TABS.values())):
        return 'Player Props'
    if sport != 'NBA':
        if 'PASS' in family: return 'Passing Props'
        if any(word in family for word in ['RSH', 'RUSH', 'RRYDS']): return 'Rushing Props'
        if 'REC' in family: return 'Receiving Props'
        if 'TD' in family or family in {'FG', 'SFTY'}: return 'Touchdowns & Scoring'
    return 'Other Markets'


def in_category(sport, event, selected):
    """The NBA stat tabs are subsets of Player Props, never additional scan targets."""
    if sport == 'NBA' and selected in NBA_TABS:
        return event.partition('-')[0].removeprefix('KXNBA') in NBA_TABS[selected]
    return category(sport, event) == selected


def game_slice(snapshot, selected):
    """Filter one immutable, whole-game archive without consulting the live catalog."""
    return {**snapshot, 'category': selected,
            'rows': [row for row in snapshot['rows'] if in_category(snapshot['sport'], row['event_ticker'], selected)]}


def valid_category(sport, selected):
    return selected in CATEGORIES or (sport == 'NBA' and selected in NBA_TABS)


def numeric(value):
    try:
        result = Decimal(str(value))
        return float(result) if result.is_finite() else None
    except (InvalidOperation, ValueError, TypeError):
        return None


def price(row, key):
    # Dollar strings are authoritative; legacy integer-cent fields are a fallback.
    value = numeric(row.get(key + '_dollars')) if key + '_dollars' in row else numeric(row.get(key))
    if value is not None and key + '_dollars' not in row:
        value /= 100
    notional = numeric(row.get('notional_value_dollars')) or 1
    if value is None or not 0 <= value <= notional:
        return None
    size_key = key + '_size_fp'
    if key.endswith(('bid', 'ask')) and size_key in row and numeric(row[size_key]) == 0:
        return None
    return value


def contract(row, event, sport):
    identity = row.get('ticker')
    if not ticker(identity) or row.get('event_ticker', event['event_ticker']) != event['event_ticker']:
        raise DataSourceError('Kalshi returned a contract for an unexpected event.')
    result = dict(ticker=identity, event_ticker=event['event_ticker'], event_title=event.get('title', ''),
        category=category(sport, event['event_ticker']), title=row.get('title') or row.get('yes_sub_title') or identity,
        yes_label=row.get('yes_sub_title') or 'Yes', no_label=row.get('no_sub_title') or 'No',
        status=row.get('status', ''), notional=numeric(row.get('notional_value_dollars')) or 1,
        close_time=row.get('close_time'), metadata_updated=row.get('updated_time'),
        line=numeric(row.get('floor_strike')),
        rules_primary=row.get('rules_primary', ''), rules_secondary=row.get('rules_secondary', ''))
    for key in ('market_type','strike_type','cap_strike','subtitle'):
        result[key] = row.get(key)
    for key in ['yes_bid', 'yes_ask', 'no_bid', 'no_ask', 'last_price']:
        result[key] = price(row, key)
    for key in ['volume', 'volume_24h', 'open_interest', 'yes_bid_size', 'yes_ask_size', 'no_bid_size', 'no_ask_size']:
        result[key] = numeric(row.get(key + '_fp', row.get(key)))
    fee_multiplier = numeric(row.get('fee_multiplier_override', event.get('fee_multiplier_override')))
    fee_type = row.get('fee_type_override') or event.get('fee_type_override')
    if fee_type and fee_type not in {'quadratic', 'quadratic_with_maker_fees'}:
        result['fee_exponent'] = 'unsupported'
    elif fee_multiplier is not None and fee_multiplier >= 0:
        result['fee_rate'] = str(Decimal(str(fee_multiplier)) * Decimal('.07'))
    return result


def parse_time(value):
    try:
        parsed = datetime.fromisoformat(str(value).replace('Z', '+00:00'))
        return parsed.astimezone(timezone.utc) if parsed.tzinfo else None
    except ValueError:
        return None


class KalshiService:
    def __init__(self, directory=None, archive=None, client=None, now=None,background=False):
        # Exchange quotes are not model inputs and must not invalidate model replay caches.
        self.directory = Path(directory or ROOT / 'data/kalshi_market/.cache')
        self.archive = Path(archive or ROOT / 'data/kalshi_market')
        self.client = client or HttpClient()
        self.now = now or (lambda: datetime.now(timezone.utc))
        self._memory = OrderedDict()
        self._lock = RLock()
        self._requests = {}
        self.background=background
        self._refresh=RefreshQueue()

    @contextmanager
    def _request_slot(self, key):
        # Identical reads share one fetch; unrelated pages never wait on its HTTP.
        with self._lock:
            slot = self._requests.setdefault(key, [RLock(), 0])
            slot[1] += 1
        try:
            with slot[0]: yield
        finally:
            with self._lock:
                slot[1] -= 1
                if not slot[1]: del self._requests[key]

    def _remember(self, key, saved):
        with self._lock:
            self._memory[key] = saved
            self._memory.move_to_end(key)
            while len(self._memory) > 32:
                self._memory.popitem(last=False)

    def _connect(self):
        self.directory.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(self.directory / 'public.sqlite3', timeout=30)
        with db:
            db.execute('CREATE TABLE IF NOT EXISTS responses (key TEXT PRIMARY KEY, fetched_at TEXT, payload TEXT)')
        return db

    def _request(self, path, params, ttl=2, refresh=False, *, current=False):
        key = hashlib.sha256(json.dumps([path, params], sort_keys=True).encode()).hexdigest()
        def read_saved():
            with self._lock: saved = self._memory.get(key)
            if saved is None:
                with closing(self._connect()) as db:
                    row = db.execute('SELECT fetched_at,payload FROM responses WHERE key=?', (key,)).fetchone()
                if row:
                    try: saved = dict(fetched_at=row[0], data=json.loads(row[1]), stale=False, notice='')
                    except ValueError: pass
            if saved is not None:self._remember(key,saved)
            return saved
        if self.background and not refresh and not current:
            saved=read_saved()
            stamp=parse_time(saved['fetched_at']) if saved else None
            if saved and stamp and 0<=(self.now()-stamp).total_seconds():
                if (self.now()-stamp).total_seconds()<ttl:return saved
                def update():
                    result=self._request(path,params,ttl,refresh=True)
                    if result['stale']:raise DataSourceError(result['notice'])
                state=self._refresh.request(key,update)
                return {**saved,'stale':True,'updating':not bool(state['error']),
                        'notice':state['error'] or 'Saved Kalshi data shown; updating in the background.'}
        with self._request_slot(key):
            saved=read_saved()
            stamp = parse_time(saved['fetched_at']) if saved else None
            age = (self.now() - stamp).total_seconds() if stamp else float('inf')
            if saved and not refresh and 0 <= age < ttl:
                self._remember(key, saved)
                return saved
            try:
                data = self.client.json(BASE + path, params=params)
                if not isinstance(data, dict) or 'error' in data or not isinstance(data.get('events'), list):
                    raise DataSourceError('Kalshi returned an invalid market-data response.')
                if params.get('tickers') and params.get('with_nested_markets')=='true':
                    events=data['events']
                    expected=set(params['tickers'].split(','))
                    returned={event.get('event_ticker') for event in events}
                    if returned-expected:
                        raise DataSourceError('Kalshi returned an event outside the selected game.')
                    if any(not isinstance(event.get('markets'),list) for event in events):
                        raise DataSourceError('Kalshi did not include contracts for this event.')
                    if not data.get('cursor') and not params.get('cursor') and expected-returned:
                        raise DataSourceError('Kalshi omitted linked events from this quote refresh.')
                    before={event.get('event_ticker'):event for event in saved['data']['events']} if saved else {}
                    if any(not event['markets'] and before.get(event.get('event_ticker'),{}).get('markets') for event in events):
                        raise DataSourceError('Kalshi returned an empty contract list for a previously loaded event.')
                saved = dict(data=data, fetched_at=self.now().isoformat(timespec='milliseconds'), stale=False, notice='')
                with closing(self._connect()) as db, db:
                    db.execute('INSERT OR REPLACE INTO responses VALUES (?,?,?)',
                               (key, saved['fetched_at'], json.dumps(data, allow_nan=False)))
            except DataSourceError as exc:
                if not saved:
                    raise DataSourceError(f'Kalshi public data unavailable. {exc}') from None
                saved = {**saved, 'stale': True, 'notice': 'Refresh failed; showing previously fetched Kalshi data. ' + str(exc)}
            self._remember(key, saved)
            return saved

    def _events(self, params, ttl, refresh=False,updates=None,*,current=False):
        events, milestones, stamps, notices = {}, {}, [], []
        cursor, seen = '', set()
        for _ in range(30):
            response = self._request('/events', {**params, **({'cursor': cursor} if cursor else {})}, ttl, refresh, current=current)
            if updates is not None and response.get('updating'):updates.append(True)
            data = response['data']
            if not isinstance(data.get('events'), list):
                raise DataSourceError('Kalshi did not return an event list.')
            for event in data['events']:
                if not ticker(event.get('event_ticker')):
                    raise DataSourceError('Kalshi returned an invalid event ticker.')
                events[event['event_ticker']] = event
            for milestone in data.get('milestones', []):
                milestones[milestone.get('id')] = milestone
            stamps.append(response['fetched_at'])
            if response['notice']: notices.append(response['notice'])
            cursor = data.get('cursor') or ''
            if not cursor: break
            if cursor in seen: raise DataSourceError('Kalshi repeated a pagination cursor; refresh to retry.')
            seen.add(cursor)
        else:
            raise DataSourceError('Kalshi returned too many event pages; refresh to retry.')
        return list(events.values()), list(milestones.values()), min(stamps), list(dict.fromkeys(notices))

    def games(self, sport, days=7, refresh=False, *, current=False):
        if sport not in SPORTS or days not in {1, 7, 14}:
            raise ValueError('Choose NBA, NFL or NCAAF and a 1, 7 or 14 day window.')
        prefix = f'KX{sport}'
        updates=[]
        events, milestones, stamp, notices = self._events(dict(series_ticker=prefix + 'GAME', status='open',
            with_milestones='true', limit=200), ttl=60, refresh=refresh,updates=updates,current=current)
        by_event = {t: m for m in milestones for t in [*m.get('related_event_tickers', []), *m.get('primary_event_tickers', [])]}
        games = []
        lower, upper = self.now() - timedelta(hours=12), self.now() + timedelta(days=days)
        for event in events:
            identity = event['event_ticker']
            if not identity.startswith(prefix + 'GAME-'): continue
            milestone = by_event.get(identity, {})
            start = parse_time(milestone.get('start_date'))
            if start and not lower <= start <= upper: continue
            # Exact provider links, never fuzzy team-name matching across games.
            related = [t for key in ('primary_event_tickers', 'related_event_tickers')
                       for t in milestone.get(key, []) if ticker(t) and t.startswith(prefix)
                       and not t.startswith(prefix+'GAME-')]
            venue = (milestone.get('details') or {}).get('venue') or {}
            games.append(dict(sport=sport, id=identity, title=event.get('title') or milestone.get('title') or identity,
                matchup_title=milestone.get('title') or event.get('title') or identity,
                start=start.isoformat() if start else None, events=sorted(set([identity, *related])),
                milestone_id=milestone.get('id'), **({'venue':venue.get('name'), 'location':venue.get('city')}
                    if isinstance(venue,dict) and venue.get('name') else {})))
        return dict(sport=sport, games=sorted(games, key=lambda g: (g['start'] or '9999', g['title'])),
                    fetched_at=stamp, notices=notices,updating=bool(updates))

    def quotes(self, game, selected='Game Lines', refresh=False, save=False, *, current=False):
        sport = game.get('sport')
        if sport not in SPORTS or not valid_category(sport, selected) or not ticker(game.get('id')) or not game['id'].startswith(f'KX{sport}GAME-'):
            raise ValueError('Choose a Kalshi game and market category.')
        tickers = sorted({t for t in game.get('events', []) if ticker(t) and t.startswith(f'KX{sport}') and in_category(sport, t, selected)})
        result = self._load_events(game, selected, tickers, refresh, current)
        if save:
            if not any(not row.get('quote_stale') for row in result['rows']):
                raise DataSourceError('No fresh contracts. The previous tab snapshot has been kept.')
            result['saved'] = self.save(result)
        return result

    def _load_events(self, game, selected, tickers, refresh, current=False):
        sport = game['sport']
        if not tickers:
            return dict(sport=sport, game_id=game['id'], category=selected, rows=[], fetched_at=None, notices=[], saved=None)
        rows, stamps, notices, updates = {}, [], [], []
        # Limit URLs as well as results. A batch retains exact event linkage.
        for start in range(0, len(tickers), 20):
            batch = tickers[start:start + 20]
            events, _, stamp, warnings = self._events(dict(tickers=','.join(batch), with_nested_markets='true', limit=200),
                                                     ttl=2, refresh=refresh,updates=updates,current=current)
            stamps.append(stamp); notices.extend(warnings)
            for event in events:
                if event['event_ticker'] not in batch:
                    raise DataSourceError('Kalshi returned an event outside the selected game.')
                if not isinstance(event.get('markets'), list):
                    raise DataSourceError('Kalshi did not include contracts for this event.')
                for raw in event['markets']:
                    row = contract(raw, event, sport)
                    if warnings:
                        row.update(quote_stale=True, quote_fetched_at=stamp)
                    rows[row['ticker']] = row
            if set(batch)-{event['event_ticker'] for event in events}:
                raise DataSourceError('Kalshi omitted linked events from this quote refresh. Previously loaded markets are retained.')
        result = dict(sport=sport, game_id=game['id'], category=selected, rows=list(rows.values()),
                      fetched_at=min(stamps), notices=list(dict.fromkeys(notices)), saved=None,updating=bool(updates))
        return result

    def all_quotes(self, game, refresh=False, save=False):
        """Use the same exact game linkage and cache for a deliberate filter scan."""
        self._archive_directory(game,ALL_MARKETS)
        sport = game['sport']
        linked = {event for event in game.get('events',[]) if ticker(event) and event.startswith('KX'+sport)}
        if game['id'] not in linked or any(t.startswith('KX'+sport+'GAME-') and t!=game['id'] for t in linked):
            raise ValueError('Choose a single linked Kalshi game.')
        # Keep Game Lines independently recoverable and cache-compatible with
        # the landing tab. Pack other families into the same 20-event requests
        # used by the quote reader instead of one HTTP call per display tab.
        groups = {c:[] for c in CATEGORIES}
        for event in sorted(linked):
            groups[category(sport,event)].append(event)
        other = [t for name,events in groups.items() if name!='Game Lines' for t in events]
        batches = [groups['Game Lines'], *[other[i:i+20] for i in range(0,len(other),20)]]
        snapshots, notices = [], []
        with ThreadPoolExecutor(max_workers=2,thread_name_prefix='kalshi-filter') as pool:
            jobs = [(batch,pool.submit(self._load_events,game,ALL_MARKETS,batch,refresh)) for batch in batches]
            for batch, job in jobs:
                try:
                    part = job.result()
                except DataSourceError as exc:
                    names=', '.join(dict.fromkeys(category(sport,t) for t in batch))
                    notices.append(f'{names} incomplete. {exc}')
                    continue
                snapshots.append(part)
                notices.extend(part['notices'])
        if not snapshots:
            raise DataSourceError('No linked Kalshi markets could be loaded. ' + ' '.join(notices))
        rows = [{**row, 'quote_fetched_at':row.get('quote_fetched_at') or part['fetched_at']}
                for part in snapshots for row in part['rows']]
        returned = {row['event_ticker'] for row in rows}
        missing = [group for group,expected in groups.items() if set(expected)-returned]
        if missing:
            notices.insert(0, 'Missing linked quotes in ' + ', '.join(missing) + '.')
        result = dict(sport=game['sport'],game_id=game['id'],category=ALL_MARKETS,rows=rows,
                      fetched_at=min((s['fetched_at'] for s in snapshots if s['fetched_at']),default=None),
                      notices=list(dict.fromkeys(notices)),saved=None,missing=missing,
                      updating=any(s.get('updating') for s in snapshots))
        if save:
            result['saved'] = self.save_game(result)
            for group, events in groups.items():
                if events and group not in missing:
                    part=game_slice(result,group)
                    if all(not row.get('quote_stale') for row in part['rows']):
                        self.save(dict(part,saved=None,fetched_at=min(r['quote_fetched_at'] for r in part['rows'])))
        return result

    def save_game(self, snapshot):
        """Publish the game as one selection, never by joining separate past pulls."""
        if snapshot['category'] != ALL_MARKETS or not any(not row.get('quote_stale') for row in snapshot['rows']):
            raise DataSourceError('No fresh contracts returned. The last saved game has been kept.')
        return self.save(snapshot)

    def _archive_directory(self, game, selected):
        sport, game_id = game.get('sport'), game.get('id')
        if (sport not in SPORTS or not ticker(game_id) or not game_id.startswith(f'KX{sport}GAME-')
                or (selected != ALL_MARKETS and not valid_category(sport, selected))):
            raise ValueError('Choose a Kalshi game and category.')
        return self.archive / sport.lower() / game_id / selected.replace(' ', '_')

    def save(self, snapshot):
        directory = self._archive_directory(dict(sport=snapshot['sport'], id=snapshot['game_id']), snapshot['category'])
        digest = hashlib.sha256(json.dumps(snapshot, sort_keys=True).encode()).hexdigest()[:12]
        stem = self.now().strftime('%Y%m%dT%H%M%S%fZ') + '_' + digest
        buffer = io.StringIO()
        if snapshot['rows']:
            # Fee overrides and stale flags can occur on only part of a board.
            metadata = dict(sport=snapshot['sport'], game_id=snapshot['game_id'],
                            quote_fetched_at=snapshot['fetched_at'], price_unit='USD per contract')
            fields = dict.fromkeys(metadata)
            for row in snapshot['rows']:
                fields.update(dict.fromkeys(row))
            writer = csv.DictWriter(buffer, fieldnames=list(fields))
            writer.writeheader()
            writer.writerows({**metadata, **row} for row in snapshot['rows'])
        payload = json.dumps(snapshot, ensure_ascii=False, indent=2, allow_nan=False)
        atomic_text(directory / (stem + '.csv'), buffer.getvalue())
        # The JSON is the discoverable archive. Publish it after its CSV is complete.
        atomic_text(directory / (stem + '.json'), payload)
        return str(directory / (stem + '.csv'))

    def history(self, game, selected):
        directory = self._archive_directory(game, selected)
        return sorted((p.name for p in directory.glob('*.json') if ARCHIVE_NAME.fullmatch(p.name)), reverse=True)

    def saved(self, game, selected, filename):
        if not ARCHIVE_NAME.fullmatch(filename or ''):
            raise ValueError('Choose an available Kalshi snapshot.')
        path = self._archive_directory(game, selected) / filename
        result = json.loads(path.read_text(encoding='utf-8'))
        if (result.get('sport'), result.get('game_id'), result.get('category')) != (game['sport'], game['id'], selected):
            raise DataSourceError('The saved Kalshi snapshot does not match this game and category.')
        return result

    @staticmethod
    def url(event_ticker):
        series = event_ticker.split('-', 1)[0]
        slug = {'KXNFLGAME': 'nfl-game', 'KXNBAGAME': 'nba-game', 'KXNCAAFGAME': 'college-football-game'}.get(series, 'sports')
        return f'https://kalshi.com/markets/{quote(series.lower(), safe="")}/{slug}/{quote(event_ticker.lower(), safe="")}'

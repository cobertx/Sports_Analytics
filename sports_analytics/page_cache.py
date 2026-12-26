"""Bounded page work and timestamped exchange views outside navigation callbacks."""
from collections import OrderedDict
from datetime import datetime,timedelta,timezone
from copy import deepcopy
from hashlib import sha256
import json
from os import walk
from pathlib import Path
from threading import Condition,RLock

from .cache_refresh import RefreshQueue
from .data import DataSourceError
from .kalshi import KalshiService, parse_time
from .nfl_model_data import atomic_text


def forecast_revision(service,sport):
    """Cheap source revisions; generated forecasts/audits are not inputs."""
    files=set();seen=set()
    def inspect(source):
        if id(source) in seen:return
        seen.add(id(source));fields=getattr(source,'__dict__',{})
        for key in ('path','schedule_path'):
            value=fields.get(key)
            if isinstance(value,(str,Path)):
                path=Path(value);files.update([path,Path(str(path)+'-wal')])
        for key in ('root','directory','college_directory','pbp_root'):
            value=fields.get(key)
            if not isinstance(value,(str,Path)):continue
            root=Path(value)
            files.update(root.glob('*.csv'));files.update(root.glob('*.manifest.json'))
            files.update(root.glob('state_statistics_*.npz'))
            if sport=='NBA' and key=='directory':
                files.update((root/'raw').glob('nba_*.csv.gz'))
            files.add(root/'imports'/f'{sport.lower()}.csv')
            files.update((root/'ncaaf').glob('*.json'))
            if sport=='NCAAF' and key!='root':
                for folder,children,names in walk(root):
                    children[:]=[name for name in children if name not in {'forecasts','evaluations','calibration','model_cache'}]
                    files.update(Path(folder)/name for name in names if Path(name).suffix in {'.csv','.json'})
        lineups=fields.get('lineup_directory')
        if isinstance(lineups,(str,Path)):
            files.update(Path(lineups).glob('*.json'))
        for key in ('data','service','repository','players'):
            child=fields.get(key)
            if child is not None:inspect(child)
    inspect(service)
    revision=[]
    for path in sorted(files):
        try:
            stat=path.stat()
            # Store revisions use JSON arrays and opaque strings for large
            # filesystem integers, so browser round trips preserve equality.
            revision.append([str(path),stat.st_size,str(stat.st_mtime_ns),str(stat.st_ctime_ns),str(stat.st_ino)])
        except OSError:pass
    return revision


class PageTasks:
    def __init__(self, capacity=4, workers=2):
        self.queue=RefreshQueue(workers=workers)
        self.lock=RLock();self.values=OrderedDict();self.generations={};self.capacity=capacity
        self.ready=Condition(self.lock)
        self.publish_locks={}

    def peek(self,key):
        with self.lock:return self.values.get(key)

    def _put(self,key,value):
        self.values[key]=value;self.values.move_to_end(key)
        while len(self.values)>self.capacity:self.values.popitem(last=False)
        self.ready.notify_all()

    def wait(self,key,timeout):
        with self.ready:
            self.ready.wait_for(lambda:key in self.values,timeout)
            return self.values.get(key)

    def put(self,key,value,publish=None):
        with self.lock:
            # A manual pull takes precedence over an earlier background read.
            self.generations[key]=self.generations.get(key,0)+1
            generation=self.generations[key]
            self._put(key,value)
        self._publish(key,value,generation,publish)

    def _publish(self,key,value,generation,publish):
        if publish is None:return
        with self.lock:guard=self.publish_locks.setdefault(key,RLock())
        # File writes never hold the memory-cache lock used by navigation.
        with guard:
            with self.lock:current=self.generations.get(key)==generation
            if current:publish(value)

    def read(self,key,work,*,refresh=False,publish=None,force=False):
        with self.lock:
            state=self.queue.state(key)
            if not state['pending'] and (refresh or key not in self.values):
                generation=self.generations.get(key,0)+1
                self.generations[key]=generation
                def update():
                    value=work()
                    with self.lock:
                        if self.generations.get(key)==generation:
                            self._put(key,value)
                    self._publish(key,value,generation,publish)
                state=self.queue.request(key,update,force=force)
            value=self.values.get(key)
            return value,state['pending'],state['error']


class GameCatalogs:
    """Share public discovery across the exchange and comparison pages.

    Only the normalized list is kept, one file per supported sport/window.
    Never write a pending response or a failed refresh over the last good list.
    """
    def __init__(self, service, directory, now):
        self.service = service
        self.directory = directory
        self.now = now
        self.tasks = PageTasks(capacity=9, workers=2)

    def _key(self, sport, days):
        if sport not in {'NBA','NFL','NCAAF'} or type(days) is not int or days not in (1,7,14):
            raise ValueError('Choose a supported sport and game window.')
        return f'catalog-v1-{sport}-{days}'

    def _valid(self, catalog, sport, days):
        return (isinstance(catalog, dict) and catalog.get('sport') == sport
                and catalog.get('window_days') == days and parse_time(catalog.get('fetched_at'))
                and isinstance(catalog.get('notices', []), list)
                and all(isinstance(note, str) for note in catalog.get('notices', []))
                and isinstance(catalog.get('games'), list) and all(
                    isinstance(game, dict) and game.get('sport') == sport and game.get('id')
                    and game.get('title') and isinstance(game.get('events'), list)
                    and (not game.get('start') or parse_time(game['start'])) for game in catalog['games']))

    def saved(self, sport, days):
        key = self._key(sport, days)
        catalog = self.tasks.peek(key)
        if catalog is None:
            try:
                catalog = json.loads((self.directory / (key+'.json')).read_bytes())
                if not self._valid(catalog, sport, days):
                    return None
            except (OSError, ValueError, TypeError):
                return None
        return self._window(catalog)

    def _window(self, catalog):
        now = self.now()
        stamp = parse_time(catalog['fetched_at'])
        if not timedelta(0) <= now-stamp < timedelta(days=1):
            return None
        lower, upper = now-timedelta(hours=12), now+timedelta(days=catalog['window_days'])
        games = [game for game in catalog['games'] if not game.get('start') or
                 ((start:=parse_time(game['start'])) and lower <= start <= upper)]
        return deepcopy({**catalog, 'games':games})

    def read(self, sport, days, *, refresh=False, poll=False):
        key = self._key(sport, days)
        current = self.tasks.peek(key)
        saved = None if current is not None else self.saved(sport, days)

        def load():
            # This worker already runs off the request thread. Let Kalshi reuse
            # fresh responses, but wait for stale ones to refresh here so an
            # expired list cannot end polling before discovery completes.
            options = {'current': True} if isinstance(self.service, KalshiService) else {}
            result = {**self.service.games(sport, days, refresh=refresh, **options), 'window_days':days}
            if not self._valid(result, sport, days):
                raise DataSourceError('Invalid exchange game list.')
            if self._window(result) is None:
                raise DataSourceError('No recent exchange game list is available. Select Refresh games to retry.')
            return result

        def publish(catalog):
            if catalog.get('updating') or catalog.get('notices'):
                return
            try:
                atomic_text(self.directory / (key+'.json'), json.dumps(catalog, separators=(',',':'), allow_nan=False))
            except (ValueError, OSError):
                pass

        stale = current and not 0 <= (self.now()-parse_time(current['fetched_at'])).total_seconds() < 60
        check = refresh or bool(current and current.get('updating')) or (not poll and stale)
        value, pending, error = self.tasks.read(key, load, refresh=check, force=refresh, publish=publish)
        if not value and not saved and pending:
            value = self.tasks.wait(key, .025)
            state = self.tasks.queue.state(key)
            pending, error = state['pending'], state['error']
        result = self._window(value) if value else saved
        if not result:
            if error or not pending:
                raise DataSourceError(error or 'No recent exchange game list is available.')
            return dict(sport=sport, games=[], fetched_at=None, updating=True, pending=True, notices=[])
        result['updating'] = bool(pending or result.get('updating') and not error)
        notices = list(result.get('notices', []))
        if error:
            notices.append('Showing the saved game list. '+error)
        elif pending:
            notices.append('Showing the saved game list while checking for updates.')
        result['notices'] = notices
        return result


class QuotePages:
    def __init__(self,service,directory=None,now=None):
        self.service=service
        self.directory=Path(directory or service.directory/'page_views')
        self.now=now or (lambda:datetime.now(timezone.utc))
        self.tasks=PageTasks(capacity=8)
        self.catalogs=GameCatalogs(service,self.directory,getattr(service,'now',None) or self.now)

    @staticmethod
    def key(game,category):
        return sha256(json.dumps([1,game,category],sort_keys=True).encode()).hexdigest()

    def publish(self,key,record):
        try:atomic_text(self.directory/(key+'.json'),json.dumps(record,allow_nan=False))
        except OSError:
            record['snapshot'].setdefault('notices',[]).append('The local page snapshot could not be saved.')

    def remember(self,game,category,snapshot):
        key=self.key(game,category)
        self.tasks.put(key,dict(snapshot=snapshot,checked_at=self.now().isoformat()),lambda r:self.publish(key,r))

    def read(self,game,category,*,poll=False):
        key=self.key(game,category);saved=self.tasks.peek(key)
        first_read=saved is None
        if saved is None:
            try:
                saved=json.loads((self.directory/(key+'.json')).read_text(encoding='utf-8'))
                snapshot=saved['snapshot']
                if (snapshot['sport'],snapshot['game_id'],snapshot['category'])!=(game['sport'],game['id'],category):
                    saved=None
                if saved is not None:self.tasks.put(key,saved)
            except (OSError,ValueError,KeyError,TypeError):saved=None
        checked=parse_time(saved.get('checked_at')) if saved else None
        # A completion poll observes the current refresh. Starting another one
        # here can keep a large, multi-batch market permanently pending.
        refresh=(not poll or first_read) and (not checked or not 0 <= (self.now()-checked).total_seconds()<2 or bool(saved['snapshot'].get('updating')))
        def load():
            # PageTasks is already the background boundary. Finish one complete
            # quote batch here instead of nesting the provider's stale reads and
            # re-triggering their two-second refresh cycle on every page poll.
            snapshot=(self.service.all_quotes(game,refresh=True) if category=='All Markets' else self.service.quotes(game,category,refresh=True))
            if (snapshot['sport'],snapshot['game_id'],snapshot['category'])!=(game['sport'],game['id'],category):
                raise DataSourceError('The provider returned quotes for another game or category.')
            return dict(snapshot=snapshot,checked_at=self.now().isoformat())
        record,pending,error=self.tasks.read(key,load,refresh=refresh,publish=lambda r:self.publish(key,r))
        if record is None and pending:
            # An already-cached raw response often assembles in a few ms. Allow
            # that fast result through without waiting for a slow API request.
            record=self.tasks.wait(key,.025)
            state=self.tasks.queue.state(key);pending,error=state['pending'],state['error']
        record=record or saved
        if not record and error:raise DataSourceError(error)
        snapshot=dict(record['snapshot']) if record else dict(sport=game['sport'],game_id=game['id'],category=category,
            rows=[],fetched_at=None,notices=[])
        snapshot['notices']=list(snapshot.get('notices',[]))
        snapshot['rows']=[dict(row) for row in snapshot['rows']]
        if pending:
            snapshot['notices'].append('Loading current quotes in the background; any displayed prices retain their original timestamp.')
        if error:snapshot['notices'].append('Showing saved quotes. '+error)
        snapshot['updating']=pending or (bool(snapshot.get('updating')) and not error)
        snapshot['page_pending']=snapshot['updating']
        return snapshot

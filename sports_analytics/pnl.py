"""Local USD betting ledger. Integer cents separate cash funding from realized P&L."""
from contextlib import contextmanager
from datetime import datetime,timezone
from decimal import Decimal,InvalidOperation,ROUND_HALF_UP
import csv
from hashlib import sha256
from io import StringIO
import json
import re
from pathlib import Path
import sqlite3
from uuid import uuid4
from zoneinfo import ZoneInfo

ROOT=Path(__file__).resolve().parents[1]
ZONE=ZoneInfo('America/Indianapolis')
STATUSES=('open','won','lost','push','void','cashed_out','settled')
MARKET_TYPES=('Game Outcome','Player Props')
KALSHI_API_ACCOUNT='__kalshi_api__'
FIELDS=['record_type','external_id','account','currency','placed_at','sport','description','market','stake','american_odds',
        'status','settled_at','gross_return','fees','placement_fees','amount','notes','market_type','selection','portfolio_excluded','legs']


def money(value,*,signed=False):
    try:
        if isinstance(value,bool):raise ValueError('Enter a monetary amount.')
        amount=Decimal(str(value))
        if not amount.is_finite() or abs(amount)>Decimal('1000000000'):raise ValueError('Enter a finite amount no larger than $1 billion.')
        if amount!=amount.quantize(Decimal('.01')):raise ValueError('Money amounts may have at most two decimal places.')
        if not signed and amount<0:raise ValueError('Enter a nonnegative amount.')
        return int(amount*100)
    except (InvalidOperation,TypeError):raise ValueError('Enter a valid monetary amount.') from None


def stamp(value=None,*,required=False):
    if not value:
        if required:raise ValueError('Imported records require explicit dates.')
        return datetime.now(timezone.utc).isoformat(timespec='microseconds')
    try:
        parsed=datetime.fromisoformat(str(value).strip().replace('Z','+00:00'))
        if parsed.tzinfo is None:
            if parsed.replace(tzinfo=ZONE,fold=0).utcoffset()!=parsed.replace(tzinfo=ZONE,fold=1).utcoffset():
                raise ValueError('Use an explicit UTC offset during a daylight-saving clock change.')
            parsed=parsed.replace(tzinfo=ZONE)
        return parsed.astimezone(timezone.utc).isoformat(timespec='microseconds')
    except (ValueError,TypeError) as exc:raise ValueError('Enter an ISO date/time, with a UTC offset for daylight-saving clock changes.') from exc


def text(value,label,required=False,maximum=500):
    result=str(value or '').strip()
    if (required and not result) or len(result)>maximum:raise ValueError(f'{label} is required and must be at most {maximum} characters.' if required else f'{label} must be at most {maximum} characters.')
    return result


def odds(value):
    if value in {None,''}:return None
    try:
        number=Decimal(str(value))
        if not number.is_finite() or not 100<=abs(number)<=1000000:raise ValueError('American odds must be at least +100 or at most −100.')
        return format(number.normalize(),'f')
    except InvalidOperation:raise ValueError('Enter valid American odds or leave them blank.') from None


def settlement(stake,american,status,gross=None,fees=0):
    if status not in STATUSES:raise ValueError('Choose a supported bet status.')
    american=odds(american)
    fee=money(fees or 0)
    if status=='open':
        if gross not in {None,''} or fee:raise ValueError('Open bets cannot have a return or settlement fees. Map paid trade/fill fees to placement fees.')
        return None,0
    if gross not in {None,''}:returned=money(gross)
    elif status in {'push','void'}:returned=stake
    elif status=='lost':returned=0
    elif status=='won' and american is not None:
        a=Decimal(american);profit=Decimal(stake)*(a/100 if a>0 else 100/-a)
        returned=stake+int(profit.quantize(Decimal('1'),rounding=ROUND_HALF_UP))
    else:raise ValueError('Enter the actual gross return, including returned stake.')
    if status=='lost' and returned!=0:raise ValueError('Lost bets must have zero gross return.')
    if status in {'push','void'} and returned!=stake:raise ValueError('Push/void returns must equal the stake; record charges as fees.')
    if status=='won' and returned<=stake:raise ValueError('A winning return must exceed the stake. Use Settled or Cashed out for other returns.')
    return returned,fee


def entered_return(stake, status, amount):
    """Convert manual cash-out profit to the ledger's gross cash credit in dollars."""
    if status != 'cashed_out':
        return amount
    if amount in (None, ''):
        raise ValueError('Enter the cash-out profit. Use a negative amount for a loss.')
    total = stake + money(amount, signed=True)
    if total < 0:
        raise ValueError('A cash-out loss cannot exceed the stake.')
    return str(Decimal(total) / 100)


def record(values,*,importing=False):
    kind=text(values.get('record_type'),'Record type',True)
    if kind not in {'bet','opening','deposit','withdrawal','adjustment'}:raise ValueError('Record type must be bet, opening, deposit, withdrawal or adjustment.')
    account=text(values.get('account'),'Account',True,100)
    if ' '.join(account.casefold().split()) in {'__all__',KALSHI_API_ACCOUNT}:raise ValueError('Choose a named account.')
    if str(values.get('currency') or 'USD').strip().upper()!='USD':raise ValueError('This ledger records USD only; convert other currencies before importing.')
    result=dict(record_type=kind,account=account,account_key=' '.join(account.casefold().split()),currency='USD',
        external_id=text(values.get('external_id'),'External ID',importing,200) or None,
        placed_at=stamp(values.get('placed_at'),required=importing),notes=text(values.get('notes'),'Notes'))
    if kind!='bet':
        amount=money(values.get('amount'),signed=kind=='adjustment')
        if kind not in {'opening'} and amount==0:raise ValueError('Enter a nonzero cash transaction.')
        result['amount']=(-amount if kind=='withdrawal' else amount)
        return result
    stake=money(values.get('stake'))
    if stake<=0:raise ValueError('Stake must be greater than zero.')
    status=values.get('status') or 'open';american=odds(values.get('american_odds'))
    returned,fee=settlement(stake,american,status,values.get('gross_return'),values.get('fees',0))
    closed=stamp(values.get('settled_at'),required=importing) if status!='open' else None
    if closed and closed<result['placed_at']:raise ValueError('Settlement cannot precede placement.')
    result.update(stake=stake,american_odds=american,status=status,settled_at=closed,gross_return=returned,fees=fee,
                  placement_fees=money(values.get('placement_fees') or 0),
                  sport=text(values.get('sport') or 'Other','Sport',True,30),description=text(values.get('description'),'Bet description',True),
                  market=text(values.get('market'),'Market',maximum=200))
    market_type=text(values.get('market_type'),'Market type',maximum=30)
    if market_type and market_type not in MARKET_TYPES:
        raise ValueError('Choose Game Outcome or Player Props.')
    if market_type:
        result['market_type']=market_type
    if selection:=text(values.get('selection'),'Selection',maximum=200):
        result['selection']=selection
    if legs := text(values.get('legs'), 'Parlay legs', maximum=3000):
        result['legs'] = '\n'.join(line.strip() for line in legs.splitlines() if line.strip())
    excluded = values.get('portfolio_excluded')
    if excluded in (True, 'true', 'True'):
        result['portfolio_excluded'] = True
    elif excluded not in (None, False, '', 'false', 'False'):
        raise ValueError('The portfolio exclusion must be true or false.')
    return result


class Ledger:
    def __init__(self,path=None):self.path=Path(path or ROOT/'data/pnl/history.sqlite3')

    @contextmanager
    def connect(self):
        self.path.parent.mkdir(parents=True,exist_ok=True)
        db=sqlite3.connect(self.path,timeout=15)
        try:
            with db:
                db.execute('CREATE TABLE IF NOT EXISTS records(id TEXT PRIMARY KEY, kind TEXT, account_key TEXT, external_id TEXT, payload TEXT, UNIQUE(account_key,external_id))')
                db.execute('CREATE TABLE IF NOT EXISTS requests(id TEXT PRIMARY KEY, result TEXT)')
                db.execute('CREATE TABLE IF NOT EXISTS revisions(id INTEGER PRIMARY KEY, record_id TEXT, changed_at TEXT, before_json TEXT, after_json TEXT)')
                db.execute('''CREATE TABLE IF NOT EXISTS kalshi_snapshots(
                    observed_at TEXT PRIMARY KEY, confirmed_at TEXT NOT NULL,
                    cash INTEGER NOT NULL, open_stake INTEGER NOT NULL, realized INTEGER NOT NULL)''')
                db.execute('''CREATE TABLE IF NOT EXISTS kalshi_backfill(
                    id INTEGER PRIMARY KEY CHECK(id=1), observed_at TEXT NOT NULL, payload TEXT NOT NULL)''')
                db.execute('''CREATE TABLE IF NOT EXISTS kalshi_order_history(
                    id INTEGER PRIMARY KEY CHECK(id=1), observed_at TEXT NOT NULL,
                    bet_count INTEGER NOT NULL, payload TEXT NOT NULL)''')
                yield db
        finally:db.close()

    def write(self,operation,values,request_id):
        if not isinstance(request_id,str) or not 1<=len(request_id)<=100:raise ValueError('Reload the page before saving.')
        request_hash=sha256(json.dumps([operation,values],sort_keys=True).encode()).hexdigest()
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            prior=db.execute('SELECT result FROM requests WHERE id=?',(request_id,)).fetchone()
            if prior:
                saved=json.loads(prior[0])
                if saved.pop('_request_hash',None)!=request_hash:raise ValueError('This save request already recorded different data. Refresh the page before trying again.')
                return saved
            if operation=='settle':
                old=db.execute('SELECT payload FROM records WHERE id=? AND kind=?',(values.get('id'),'bet')).fetchone()
                if not old:raise ValueError('Choose a recorded bet.')
                before=json.loads(old[0]);after=dict(before)
                status=values.get('status')
                gross=values.get('gross_return')
                if 'cashout_profit' in values:
                    gross=entered_return(before['stake'],status,values['cashout_profit'])
                returned,fee=settlement(before['stake'],before['american_odds'],status,gross,values.get('fees',0))
                at=stamp(values.get('settled_at')) if status!='open' else None
                if at and at<before['placed_at']:raise ValueError('Settlement cannot precede placement.')
                after.update(status=status,settled_at=at,gross_return=returned,fees=fee)
                self._revise(db, before, after)
                result=dict(added=0,skipped=0,message='Settlement saved.')
            elif operation == 'set_portfolio_exclusion':
                result = self._set_portfolio_exclusion(db, values)
            else:
                raw=values if operation=='import' else [values]
                if operation not in {'import','add'} or not isinstance(raw,list) or not raw or len(raw)>10000:raise ValueError('Import 1–10,000 rows at a time.')
                records=[record(item,importing=operation=='import') for item in raw]
                added=skipped=0
                for item in records:
                    existing=db.execute('SELECT payload FROM records WHERE account_key=? AND (external_id=? OR id=?)',
                                        (item['account_key'],item['external_id'],item['external_id'])).fetchone() if item['external_id'] else None
                    if existing:
                        original=json.loads(existing[0])
                        if original['record_type']=='bet':original.setdefault('placement_fees',0)
                        if original['external_id'] is None and item['external_id']==original['id']:item['external_id']=None
                        original.pop('id',None)
                        # Membership changes belong to this portfolio. Reimporting a
                        # ticket or backup cannot overwrite a newer selection.
                        original.pop('portfolio_excluded', None)
                        if original != {key: value for key, value in item.items() if key != 'portfolio_excluded'}:
                            raise ValueError('An external ID already exists with different data. Correct its settlement through the page; imports do not overwrite history.')
                        skipped+=1;continue
                    if item['record_type']=='opening' and db.execute('SELECT 1 FROM records WHERE account_key=? AND kind=?',(item['account_key'],'opening')).fetchone():
                        raise ValueError('This account already has an opening balance. Use a deposit, withdrawal or adjustment.')
                    item['id']=uuid4().hex
                    db.execute('INSERT INTO records VALUES(?,?,?,?,?)',(item['id'],item['record_type'],item['account_key'],item['external_id'],json.dumps(item)))
                    db.execute('INSERT INTO revisions(record_id,changed_at,before_json,after_json) VALUES(?,?,?,?)',(item['id'],stamp(),None,json.dumps(item)))
                    added+=1
                result=dict(added=added,skipped=skipped,message=f'{added} records saved; {skipped} duplicate records skipped.')
            db.execute('INSERT INTO requests VALUES(?,?)',(request_id,json.dumps({**result,'_request_hash':request_hash})))
            return result

    @staticmethod
    def _revise(db, before, after):
        payload = json.dumps(after)
        db.execute('UPDATE records SET payload=? WHERE id=?', (payload, after['id']))
        db.execute('INSERT INTO revisions(record_id,changed_at,before_json,after_json) VALUES(?,?,?,?)',
                   (after['id'], stamp(), json.dumps(before), payload))

    def _set_portfolio_exclusion(self, db, values):
        ids, excluded, account = values.get('ids'), values.get('excluded'), values.get('account')
        if (not isinstance(ids, list) or not ids or any(not isinstance(identity, str) for identity in ids)
                or type(excluded) is not bool or not isinstance(account, str)):
            raise ValueError('Select bets in the current account.')
        updated = 0
        for identity in dict.fromkeys(ids):
            row = db.execute('SELECT payload FROM records WHERE id=? AND kind=?', (identity, 'bet')).fetchone()
            if row is None:
                raise ValueError('A selected bet could not be found. Refresh Bet History and select it again.')
            before = json.loads(row[0])
            if account != '__all__' and before['account_key'] != account:
                raise ValueError('Select bets in the current account.')
            if bool(before.get('portfolio_excluded')) == excluded:
                continue
            after = dict(before)
            if excluded:
                after['portfolio_excluded'] = True
            else:
                after.pop('portfolio_excluded', None)
            self._revise(db, before, after)
            updated += 1
        if updated:
            action = 'excluded from' if excluded else 'restored to'
            message = f'{updated} {"bet" if updated == 1 else "bets"} {action} the portfolio.'
        else:
            state = 'excluded' if excluded else 'included'
            message = f'The selected bets are already {state}.'
        return dict(updated=updated, message=message)

    def records(self):
        with self.connect() as db:return [json.loads(row[0]) for row in db.execute('SELECT payload FROM records ORDER BY rowid')]

    def save_kalshi_snapshot(self, observed_at, cash, open_stake, realized, *, backfill=None):
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            latest = db.execute('''SELECT observed_at, confirmed_at, cash, open_stake, realized
                                   FROM kalshi_snapshots ORDER BY observed_at DESC LIMIT 1''').fetchone()
            if latest and latest[1] >= observed_at:
                return
            if latest and latest[2:] == (cash, open_stake, realized):
                db.execute('UPDATE kalshi_snapshots SET confirmed_at=? WHERE observed_at=?', (observed_at, latest[0]))
            else:
                db.execute('INSERT INTO kalshi_snapshots VALUES(?,?,?,?,?)',
                           (observed_at, observed_at, cash, open_stake, realized))
            if backfill is not None:
                events = {key: value for key, value in backfill.items() if key != 'bets'}
                db.execute('INSERT OR REPLACE INTO kalshi_backfill VALUES(1,?,?)',
                           (observed_at, json.dumps(events)))
                if 'bets' in backfill:
                    bets = backfill['bets']
                    db.execute('INSERT OR REPLACE INTO kalshi_order_history VALUES(1,?,?,?)',
                               (observed_at, len(bets), json.dumps(bets)))

    def kalshi_snapshots(self, *, latest_only=False):
        with self.connect() as db:
            db.row_factory = sqlite3.Row
            if latest_only:
                row = db.execute('''SELECT s.*, (SELECT MIN(observed_at) FROM kalshi_snapshots) AS first_observed_at,
                                           b.id IS NOT NULL AS history_ready,
                                           json_extract(b.payload, '$.first_fill_at') AS first_fill_at,
                                           t.bet_count
                                    FROM kalshi_snapshots s LEFT JOIN kalshi_backfill b ON b.id=1
                                    LEFT JOIN kalshi_order_history t ON t.id=1
                                    ORDER BY s.observed_at DESC LIMIT 1''').fetchone()
                return dict(row) if row else None
            return [dict(row) for row in db.execute('SELECT * FROM kalshi_snapshots ORDER BY observed_at')]

    def kalshi_history(self, *, include_bets=False):
        with self.connect() as db:
            db.execute('BEGIN')
            db.row_factory = sqlite3.Row
            snapshots = [dict(row) for row in db.execute('SELECT * FROM kalshi_snapshots ORDER BY observed_at')]
            row = db.execute('SELECT observed_at, payload FROM kalshi_backfill WHERE id=1').fetchone()
            bets = db.execute('SELECT payload FROM kalshi_order_history WHERE id=1').fetchone() if include_bets else None
        backfill = dict(json.loads(row[1]), observed_at=row[0]) if row else None
        if bets is not None and backfill is not None:
            backfill['bets'] = json.loads(bets[0])
        return snapshots, backfill


def kalshi_events(records, snapshots, backfill):
    opening = next((r for r in records if r['account_key'] == 'kalshi' and r['record_type'] == 'opening'), None)
    anchor = opening['placed_at'] if opening else ''
    cash, exposure, profit = 0, 0, 0
    events = []
    covered = ''
    realized_before_anchor = 0
    exposure_before_anchor = 0
    if backfill is not None:
        covered = backfill['observed_at']
        for event in backfill['events']:
            if event['at'] < anchor:
                exposure_before_anchor += event['open']
                realized_before_anchor += event['pnl']
                continue
            events.append(event)
            cash += event['cash']
            exposure += event['open']
            profit += event['pnl']
    if opening:
        events.append(dict(at=anchor, order=0, account='Kalshi', type='opening',
                           description=opening.get('notes', ''), cash=opening['amount'],
                           open=exposure_before_anchor, pnl=0))
        cash += opening['amount']
        exposure += exposure_before_anchor

    # Current totals are authoritative. Any difference from past transactions is dated
    # to the observation, rather than attributed to a guessed historical transaction.
    checkpoints = [s for s in snapshots if s['confirmed_at'] >= covered and s['confirmed_at'] >= anchor]
    for snapshot in checkpoints:
        observed = max(snapshot['observed_at'], covered)
        cash_now, open_now = snapshot['cash'], snapshot['open_stake']
        profit_now = snapshot['realized'] - realized_before_anchor
        deltas = cash_now-cash, open_now-exposure, profit_now-profit
        if any(deltas) or not events:
            events.append(dict(at=observed, order=9, account='Kalshi',
                               type='API reconciliation' if backfill is not None else 'API sync',
                               description='Difference from reported Kalshi totals' if backfill is not None else 'Reported Kalshi totals',
                               cash=deltas[0], open=deltas[1], pnl=deltas[2]))
        cash, exposure, profit = cash_now, open_now, profit_now
    return events


def history(records,account='__all__',kalshi_snapshots=(),kalshi_backfill=None):
    chosen=[r for r in records if account=='__all__' or r['account_key']==account]
    synced = bool(kalshi_snapshots and account in {'__all__',KALSHI_API_ACCOUNT})
    if synced:
        # An API snapshot already covers the Kalshi trades in the manual account.
        chosen = [r for r in chosen if r['account_key'] != 'kalshi']
    excluded_bets = [r for r in chosen if r['record_type'] == 'bet' and r.get('portfolio_excluded')]
    chosen = [r for r in chosen if r['record_type'] != 'bet' or not r.get('portfolio_excluded')]
    bets=[r for r in chosen if r['record_type']=='bet'];closed=[r for r in bets if r['status']!='open']
    events=[]
    for r in chosen:
        if r['record_type']!='bet':
            events.append(dict(at=r['placed_at'],order=0,account=r['account'],type=r['record_type'],description=r.get('notes',''),cash=r['amount'],open=0,pnl=0))
        else:
            entry_fee=r.get('placement_fees',0)
            events.append(dict(at=r['placed_at'],order=1,account=r['account'],type='Stake',description=r['description'],cash=-r['stake']-entry_fee,open=r['stake'],pnl=-entry_fee))
            if r['status']!='open':
                events.append(dict(at=r['settled_at'],order=2,account=r['account'],type=r['status'],description=r['description'],
                    cash=r['gross_return']-r['fees'],open=-r['stake'],pnl=r['gross_return']-r['fees']-r['stake']))
    if synced:
        events.extend(kalshi_events(records, kalshi_snapshots, kalshi_backfill))
    cash=exposure=profit=0;timeline=[]
    for event in sorted(events,key=lambda e:(e['at'],e['order'])):
        cash+=event['cash'];exposure+=event['open'];profit+=event['pnl']
        timeline.append({**event,'cash_balance':cash,'open_stake':exposure,'bankroll':cash+exposure,'cumulative_pnl':profit})
    risk=sum(r['stake'] for r in closed);wins=sum(r['status']=='won' for r in closed);losses=sum(r['status']=='lost' for r in closed)
    closed_profit=sum(r['gross_return']-r['fees']-r['stake']-r.get('placement_fees',0) for r in closed)
    return dict(records=chosen,bets=bets,excluded_bets=excluded_bets,timeline=timeline,cash=cash,open_stake=exposure,bankroll=cash+exposure,pnl=profit,
                roi=closed_profit/risk if risk else None,win_rate=wins/(wins+losses) if wins+losses else None,settled=len(closed),
                kalshi_synced=synced)


def parse_csv(value):
    reader=csv.DictReader(StringIO(value.lstrip('\ufeff')))
    if not reader.fieldnames or not {'record_type','account','external_id','placed_at'}<=set(reader.fieldnames):raise ValueError('Use the ledger CSV template and its column names.')
    result=[]
    for index,row in enumerate(reader):
        if index>=10000:raise ValueError('Import no more than 10,000 rows.')
        if None in row:raise ValueError('A CSV row has extra columns; check quoted text.')
        if any(v for v in row.values()):result.append({k:v for k,v in row.items() if v is not None and v!=''})
    return result


ALIASES={
    'external_id':['externalid','betid','wagerid','ticketid','transactionid','referenceid','id'],
    'account':['account','accountname','sportsbook','bookmaker','platform'],
    'record_type':['recordtype','transactiontype','activitytype'],
    'placed_at':['placedat','dateplaced','placeddate','betdate','timestamp','date','datetime','createdat'],
    'settled_at':['settledat','datesettled','settlementdate','settleddate','resolvedat'],
    'description':['description','selection','betdescription','bet','event','title'],
    'stake':['stake','betamount','wageramount','wager','risk','cost','totalcost'],
    'gross_return':['grossreturn','payout','totalpayout','return','winnings','netprofit','profit','netpnl','pnl'],
    'american_odds':['americanodds','odds'], 'fees':['fees','fee','commission','totalfees'], 'placement_fees':['placementfees','entryfees','tradefees','fillfees'],
    'status':['status','outcome','result','betstatus'], 'amount':['amount','transactionamount'],
    'sport':['sport','league'], 'market':['market','bettype'], 'currency':['currency'], 'notes':['notes','note'],
    'market_type':['markettype'], 'selection':['selectionname'], 'portfolio_excluded':['portfolioexcluded'], 'legs':['legs','parlaylegs']}


def statement_rows(value):
    try:
        reader=csv.DictReader(StringIO(value.lstrip('\ufeff')))
        columns=reader.fieldnames
        if not columns or len(columns)!=len(set(columns)):raise ValueError('The CSV needs unique column headings.')
        rows=[]
        for index,row in enumerate(reader):
            if index>=10000:raise ValueError('Import no more than 10,000 rows.')
            if None in row:raise ValueError('A CSV row has extra columns. Check quoted descriptions.')
            if any(row.values()):rows.append(row)
        if not rows:raise ValueError('The statement has no records.')
        return columns,rows
    except csv.Error:raise ValueError('The CSV could not be parsed. Check its formatting.') from None


def column_mapping(columns):
    indexed={re.sub(r'[^a-z0-9]','',name.casefold()):name for name in columns}
    return {field:next((indexed[name] for name in ALIASES.get(field,[]) if name in indexed),None) for field in FIELDS}


def mapped_statement(rows,mapping,account,kind='bet',status='open',basis='gross',date_format='iso',debits=False,fees_at='settlement'):
    if basis not in {'gross','profit','net'}:raise ValueError('Choose whether the return column contains gross return, profit before fees or profit after fees.')
    formats={'us-time':'%m/%d/%Y %H:%M:%S','us-minute':'%m/%d/%Y %H:%M','us-ampm':'%m/%d/%Y %I:%M %p','us-date':'%m/%d/%Y'}
    if date_format not in {'iso',*formats}:raise ValueError('Choose a date format.')
    if fees_at not in {'placement','settlement'}:raise ValueError('Choose when the mapped fee column is charged.')
    def amount(value):
        raw=str(value).strip()
        if not re.fullmatch(r'\(?[+-]?\$?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d{1,2})?\)?',raw):raise ValueError('Use monetary values with at most two decimal places.')
        if raw.startswith('('):
            if not raw.endswith(')') or '+' in raw or '-' in raw:raise ValueError('Invalid negative amount.')
            raw='-'+raw[1:-1]
        elif ')' in raw:raise ValueError('Invalid amount.')
        return Decimal(raw.replace('$','').replace(',',''))
    result=[]
    for index,source in enumerate(rows,2):
        try:
            values={key:source.get(column) for key,column in mapping.items() if column and source.get(column) not in {None,''}}
            values.setdefault('account',account);values.setdefault('record_type',kind);values.setdefault('status',status)
            values['record_type']={'wager':'bet','opening balance':'opening','starting balance':'opening'}.get(str(values['record_type']).casefold().strip(),str(values['record_type']).casefold().strip())
            outcome=re.sub(r'[ _-]+',' ',str(values['status']).casefold().strip())
            values['status']={'pending':'open','unsettled':'open','win':'won','loss':'lost','voided':'void','cancelled':'void','canceled':'void',
                              'cashout':'cashed_out','cash out':'cashed_out','cashedout':'cashed_out','cashed out':'cashed_out','closed':'settled'}.get(outcome,outcome)
            for field in ['placed_at','settled_at']:
                if values.get(field) and date_format!='iso':values[field]=datetime.strptime(values[field].strip(),formats[date_format]).isoformat()
            for field in ['stake','gross_return','fees','placement_fees','amount']:
                if values.get(field) not in {None,''}:
                    number=amount(values[field])
                    if debits and field in {'stake','fees','placement_fees'}:number=abs(number)
                    if field=='amount' and values['record_type']=='withdrawal':number=abs(number)
                    values[field]=str(number)
            if fees_at=='placement' and values.get('fees') is not None:
                values['placement_fees']=str(Decimal(values.get('placement_fees',0))+Decimal(values['fees']));values['fees']='0'
            if values['status']=='open' and Decimal(values.get('gross_return',0))==0:values.pop('gross_return',None)
            if values.get('gross_return') is not None and basis!='gross':
                values['gross_return']=str(Decimal(values['gross_return'])+Decimal(values.get('stake',0))+
                    (Decimal(values.get('fees',0))+Decimal(values.get('placement_fees',0)) if basis=='net' else 0))
            record(values,importing=True)
            result.append(values)
        except (ValueError,InvalidOperation,TypeError) as exc:raise ValueError(f'CSV row {index}: {exc}') from None
    if not result:raise ValueError('The statement has no records.')
    return result


def csv_text(records=None):
    output=StringIO();writer=csv.DictWriter(output,fieldnames=FIELDS);writer.writeheader()
    for item in records or []:
        row={k:item.get(k,'') for k in FIELDS}
        # Stable IDs allow an exported ledger to be reimported without duplication.
        row['external_id']=item.get('external_id') or item['id']
        for field in ['stake','gross_return','fees','placement_fees','amount']:
            if item.get(field) is not None:row[field]=f"{Decimal(abs(item[field]) if field=='amount' and item['record_type']=='withdrawal' else item[field])/100:.2f}"
        writer.writerow(row)
    return output.getvalue()

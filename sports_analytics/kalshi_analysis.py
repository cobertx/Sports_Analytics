"""Translate supported binary contracts to existing, historical-only forecasts."""
import hashlib
import json
import math
import re
from models.season_weights import POLICY_VERSION

from .data import DataSourceError
from .history_freshness import current_analysis_snapshot
from .kalshi import parse_time
from app.sections.markets.market_view import criteria_match
from app.sections.markets.mispricing import ALL_PROBABILITIES, consensus_rankings, run_forecasts
from .availability import revision as availability_revision
from .availability import AvailabilityStore
from .availability_adjustment import note as availability_note
from .injury_report import annotate, from_forecasts, latest
from app.sections.markets import quick_methods
from app.sections.markets.prop_probability import stored_fit

FILTER = 'Mispricing Filter'
ADAPTER_VERSION = 5
NBA_STATS = {'PTS':'points','REB':'rebounds','AST':'assists','3PT':'threes','STL':'steals',
             'BLK':'blocks','PRA':'points_rebounds_assists','PR':'points_rebounds',
             'PA':'points_assists','RA':'rebounds_assists','TOV':'turnovers'}
FOOTBALL_STATS = {'PASSYDS':'pass_yds','PASSATT':'pass_attempts','PASSCOMP':'pass_completions',
                  'PASSTD':'pass_tds','PASSTDS':'pass_tds','PASSINT':'pass_interceptions','RUSHYDS':'rush_yds',
                  'RSHTDS':'rush_tds','RSHTD':'rush_tds','RECTDS':'reception_tds','RECTD':'reception_tds',
                  'RSHYDS':'rush_yds','RSHATT':'rush_attempts','RUSHATT':'rush_attempts',
                  'RECYDS':'reception_yds','REC':'receptions','RECEPTIONS':'receptions',
                  'TD':'tds'}


def definition(row):
    fields=('ticker','event_ticker','event_title','title','yes_label','line','strike_type',
            'cap_strike','market_type','rules_primary','rules_secondary')
    return hashlib.sha256(json.dumps([ADAPTER_VERSION,*[row.get(key) for key in fields]],sort_keys=True).encode()).hexdigest()


def identity(game, selected, method, player_method, *, revision=None):
    return [game['sport'],game['id'],game.get('start'),game.get('matchup_title') or game.get('title'),
            game.get('teams'),bool(game.get('neutral',False)),POLICY_VERSION,
            availability_revision(game['sport']) if revision is None else revision,selected,method,player_method]


def quick_scope(game, selected, methods, player_methods):
    """User selections stay stable while discovery and availability refresh."""
    return [game['sport'],str(game['id']),selected,methods,player_methods]


def model_matches(models, game, selected, method, player_method):
    """Display completed work for the selected game/method through source refreshes.

    Availability revisions invalidate the calculation cache, but cannot erase a
    completed forecast or invalidate a job while it is still being calculated.
    Contract definitions are checked separately for every displayed prediction.
    """
    context=(models or {}).get('context')
    expected=identity(game,selected,method,player_method,revision=[])
    return (isinstance(context,list) and len(context)==len(expected) and
            context[:7]+context[8:]==expected[:7]+expected[8:])


def tradable(row):
    """Keep stale prices visible but out of active scans on both exchanges."""
    return (str(row.get('status','')).casefold() in {'open','active'} and
            row.get('tradable') is not False and not row.get('quote_stale'))


def implied(row, side):
    if row.get('market_type') not in {None,'binary'}:return None
    ask,notional=row.get(side+'_ask'),row.get('notional')
    if not all(isinstance(v,(int,float)) and not isinstance(v,bool) and math.isfinite(v) for v in (ask,notional)):
        return None
    return ask/notional if notional>0 and 0<=ask<=notional else None


def contract_pricing(row):
    return definition(row), implied(row, 'yes'), implied(row, 'no')


def model_snapshot(game, snapshot, cutoff=None):
    # Match only explicit away/home labels; a "vs" title does not establish venue.
    from app.sections.exchanges.kalshi_view import matchup
    found=matchup(game)
    if not found or found[1]!=['Away','Home']:
        raise DataSourceError('The provider has not identified away/home teams for this game.')
    away,home=found[0]
    start,stamp=parse_time(game.get('start')),parse_time(cutoff or snapshot.get('fetched_at'))
    if not start or not stamp:raise DataSourceError('A timestamped game start and quote are required for forecasts.')
    # Never create a pregame estimate using history after kickoff.
    stamp=min(start,stamp)
    return dict(sport=game['sport'],game_id=game['id'],home_team=home['name'],away_team=away['name'],
                commence_time=start.isoformat(),pulled_at=stamp.isoformat(),rows=[],
                game={'neutral':bool(game.get('neutral',False))})


def threshold(row):
    line=row.get('line');kind=row.get('strike_type')
    if not isinstance(line,(int,float)) or not math.isfinite(line):return None
    if kind not in {'greater','greater_or_equal','less','less_or_equal'}:
        if kind:return None
        # Older saved snapshots did not preserve strike_type. Only explicit wording qualifies.
        label=row.get('yes_label','')+' '+row.get('title','')
        if re.search(r'\b(over|more than)\b',label,re.I):kind='greater'
        elif re.search(r'\b(at least)\b|\d\s*\+',label,re.I):kind='greater_or_equal'
        else:return None
    # Observed stats are integers. Half-integer boundaries retain equality mass
    # on its actual binary side rather than treating it as a sportsbook push.
    if kind=='greater':return math.floor(line)+.5,'Over'
    if kind=='greater_or_equal':return math.ceil(line)-.5,'Over'
    if kind=='less':return math.ceil(line)-.5,'Under'
    return math.floor(line)+.5,'Under'


def player_subject(row):
    """Read explicit player names from current contracts or older event titles."""
    for text in (row.get('title',''),row.get('yes_label',''),row.get('no_label',''),row.get('subtitle',''),row.get('event_title','')):
        text=' '.join(str(text or '').split())
        match=re.fullmatch(r'([^:]+):\s*(.+)',text)
        if (match and len(match[1].split())>=2 and
                not re.search(r'\b(vs\.?|at|versus)\b|@',match[1],re.I) and
                match[1].strip().casefold() not in {'full game','first half','second half'}):
            return match[1].strip()
    # Other provider variants explicitly name the player before a count/verb.
    for text in (row.get('title',''),row.get('yes_label','')):
        match=re.match(r'^(?:Will\s+)?(.+?)\s+(?:(?:to\s+)?(?:over|under|records?|scores?|have|get|at least)\b|\d+(?:\.\d+)?\s*\+)',str(text or ''),re.I)
        if match and len(match[1].split())>=2 and not re.search(r'\b(vs|at|versus)\b|@',match[1],re.I):
            return match[1].strip()
    return None


def team_total_subject(row, sport, teams):
    from app.sections.exchanges.kalshi_view import team_identity
    for value in (row.get('yes_label',''),row.get('title',''),row.get('subtitle','')):
        match=re.match(r'^(?:Will\s+)?(.+?)(?:\s*:\s*|\s+(?:over|under|scores?|to score|at least|more than)\b)',value or '',re.I)
        if match:
            name=team_identity(match[1].strip(),sport)['name']
            if name in teams:return name
    return None


def adapter(row, sport, teams):
    if row.get('market_type') not in {None,'binary'} or row.get('cap_strike') is not None:
        return None
    rules=row.get('rules_primary','')+' '+row.get('rules_secondary','')
    if re.search(r'\b(ties?|draws?)\b.{0,70}(\$0?\.50?|50\s*(cents|¢)|fair price|refund)|\b(protected|refund|regulation.only)\b',rules,re.I):
        return None
    family=row['event_ticker'].split('-',1)[0].removeprefix('KX'+sport)
    label=row.get('yes_label','');title=row.get('title','')
    base=dict(group='Game',market=title,odds=None)
    if family in {'GAME','SPREAD'}:
        from app.sections.exchanges.kalshi_view import team_identity
        name=label if family=='GAME' else re.split(r'\s+wins?\s+by\s+',label,flags=re.I)[0]
        team=team_identity(name,sport)['name']
        if team not in teams:return None
        if family=='GAME':
            if not re.search(r'\bwins?\b',title,re.I):return None
            return dict(base,market_key='alternate_spreads',subject=team,selection=team,line=0),False
        strike=threshold(row)
        if not strike:return None
        line,side=strike
        return dict(base,market_key='alternate_spreads',subject=team,selection=team,line=-line),side=='Under'
    strike=threshold(row)
    if not strike:return None
    line,side=strike
    if family=='TOTAL':return dict(base,market_key='alternate_totals',subject=side,selection=side,line=line),False
    if family=='TEAMTOTAL':
        team=team_total_subject(row,sport,teams)
        return (dict(base,market_key='team_totals',subject=team,selection=side,line=line),False) if team else None
    stat=(NBA_STATS if sport=='NBA' else FOOTBALL_STATS).get(family)
    if not stat:return None
    # Current feeds put the player in the contract title and the matchup in the
    # event title. Older snapshots used a player-specific event title.
    event=row.get('event_title','')
    subject=player_subject(row)
    if not subject or re.search(r'\b(?:and|or|with)\b|[&+/]',subject,re.I):return None
    # Exclude conditional/period targets which the full-game player models do not cover.
    if re.search(r'\b(first|last|quarter|half|each|double.double|triple.double)\b',event+' '+title,re.I):return None
    if re.search(r'\bcombined\b',event+' '+title,re.I):
        # "Player: 15+ combined points, rebounds, and assists" is one PRA
        # target. A shared total for several players is a different outcome.
        if sport!='NBA' or family not in {'PRA','PR','PA','RA'}:return None
        detail=re.fullmatch(re.escape(subject)+r':\s*\d+\+\s+combined\s+(.+)',title,re.I)
        if not detail or re.findall(r'\b(?!and\b)[a-z]+\b',detail[1].lower())!=stat.split('_'):return None
    return dict(base,group=row['category'],market_key='player_'+stat+'_alternate',subject=subject,selection=side,line=line),False


def prepare_targets(game,snapshot,cutoff=None):
    source=model_snapshot(game,snapshot,cutoff)
    teams=[source['home_team'],source['away_team']]
    return source,{row['ticker']:adapter(row,game['sport'],teams) for row in snapshot['rows']}


def calculate(game, snapshot, selected, method, player_method, game_forecast, player_forecast, previous=None, *,
              context=None,prepared=None,contracts=None,include_presentation=True):
    context=context if context is not None else identity(game,selected,method,player_method)
    old=previous if previous and previous.get('context')==context else {}
    records=dict(old.get('predictions',{}))
    rows=snapshot['rows']
    signatures=(definition(row) for row in rows) if contracts is None else (signature for signature,_,_ in contracts)
    pending=[(row,signature) for row,signature in zip(rows,signatures)
             if records.get(row['ticker'],{}).get('definition')!=signature]
    if not pending:return old
    errors=[]
    try:
        source,mapped=prepare_targets(game,snapshot,old.get('cutoff')) if prepared is None else prepared
    except DataSourceError as exc:
        return dict(context=context,predictions={},errors=[str(exc)],cutoff=None)
    source={**source,'rows':[item[0] for item in mapped.values() if item]}
    game_rows=[row for row in source['rows'] if not row['market_key'].startswith('player_')]
    player_rows=[row for row in source['rows'] if row['market_key'].startswith('player_')]
    gf=pf=None;history=dict(old.get('history',{}))
    if game_rows:
        gf,error=game_forecast({**source,'rows':game_rows},method)
        if error:errors.append(f'{method}: {error}')
        history['game']=gf.diagnostics.get('last_game_date') if gf else None
    if player_rows:
        pf,error,record=player_forecast({**source,'rows':player_rows},player_method)
        if error:errors.append(f'{player_method}: {error}')
        history['player']=record.get('latest_date')
    report=latest(old.get('injury_report'),from_forecasts(gf,pf))
    message=availability_note(gf,pf) if not report else None
    if message:errors.append(message)
    distributions=old.get('game_distributions',{});distribution_errors=old.get('distribution_errors',[])
    player_fits=dict(old.get('player_fits',{}))
    if pf:
        from app.sections.markets.prop_probability import remember_fit
        player_fits[snapshot.get('category','')]=remember_fit(pf)
    if game_rows and include_presentation:
        distributions={};distribution_errors=[]
        if gf:
            from app.sections.markets.game_distribution import distributions as game_distributions
            try:distributions,distribution_errors=game_distributions(gf,source,method)
            except AttributeError:distribution_errors=['This forecast does not provide a compatible game distribution.']
            except (ValueError,TypeError,OverflowError) as exc:distribution_errors=[str(exc)]
    for row,signature in pending:
        item=mapped[row['ticker']];probability=None
        detail='This contract is not supported by the selected full-game models.'
        model=method
        if item:
            target,invert=item;player=target['market_key'].startswith('player_');model=player_method if player else method
            try:
                if player:
                    estimate=pf.selection(target) if pf else None
                    detail='Player history or this forecast target is unavailable.'
                    if include_presentation and pf and hasattr(pf,'detail'):detail=pf.detail(target)
                    elif not include_presentation and estimate is not None:detail='Player forecast'
                else:
                    estimate=None
                    if gf:
                        if target['market_key']=='alternate_totals':estimate=gf.total(target['line'],target['selection'])
                        else:
                            team=gf.diagnostics.get('team_aliases',{}).get(target['subject']) or (gf.home_team if target['subject']==source['home_team'] else gf.away_team)
                            if target['market_key']=='team_totals':estimate=gf.team_total(team,target['line'],target['selection'])
                            else:estimate=gf.spread(team,target['line'])
                    detail=f'{method} full-game forecast; historical cutoff {source["pulled_at"]}.'
                if estimate is not None:probability=estimate.loss if invert else estimate.win
                if probability is not None and not (math.isfinite(probability) and 0<=probability<=1):probability=None
            except (ValueError,TypeError,OverflowError) as exc:detail=str(exc)
        records[row['ticker']]=dict(definition=signature,probability=probability,method=model,detail=detail)
    return dict(context=context,predictions=records,errors=list(dict.fromkeys([*old.get('errors',[]),*errors])),
                history=history,cutoff=source['pulled_at'],game_distributions=distributions,distribution_errors=distribution_errors,
                player_fits=player_fits,injury_report=report)


def decorate(snapshot, game, selected, method, player_method, models=None, criteria=None, *, context=None,contracts=None):
    matching=(models and models.get('context')==context) if context is not None else model_matches(models,game,selected,method,player_method)
    current=models if matching else {}
    originals=snapshot['rows']
    pricing=(contract_pricing(row) for row in originals) if contracts is None else contracts
    rows=[]
    for original,(signature,yes_implied,no_implied) in zip(originals,pricing):
        row=dict(original);record=current.get('predictions',{}).get(row['ticker'],{})
        probability=record.get('probability') if record.get('definition')==signature else None
        row.update(model_method=record.get('method',method),model_detail=record.get('detail','Calculating or unavailable for this contract.'))
        for side,p,market in (('yes',probability,yes_implied),
                              ('no',1-probability if probability is not None else None,no_implied)):
            edge=p-market if p is not None and market is not None else None
            row.update({side+'_implied':market,side+'_probability':p,side+'_edge':edge,
                        side+'_match':tradable(row) and criteria_match(p,edge,criteria)})
        rows.append(row)
    return {**snapshot,'rows':rows}


def rank(snapshot, criteria):
    matches=[];unavailable=evaluated=0
    seen=set()
    for row in snapshot['rows']:
        for side in ('yes','no'):
            key=(row['ticker'],side)
            if key in seen:continue
            seen.add(key)
            p,market,edge=(row.get(side+'_'+field) for field in ('probability','implied','edge'))
            if p is None or market is None or not tradable(row):
                unavailable+=1;continue
            evaluated+=1
            if criteria_match(p,edge,criteria):matches.append(dict(row=row,side=side,probability=p,implied=market,edge=edge,method=row['model_method']))
    matches.sort(key=lambda item:(-item['edge'],-item['probability'],item['row']['ticker'],item['side']))
    return dict(matches=matches,evaluated=evaluated,unavailable=unavailable)


def prompt_targets(game,snapshot):
    _,mapped=prepare_targets(game,snapshot)
    return {ticker:target[0] if target else dict(market_key='unsupported',market='Unsupported contracts')
            for ticker,target in mapped.items()}


def quick_calculate(game, snapshot, selected, methods, player_methods, criteria, game_forecast, player_forecast,
                    prompt_methods=None,report=None,*,evaluate_method=None,prompt_criteria=None,availability=None):
    """Fit each selected method once, with the same quotes and historical cutoff."""
    try:
        source,mapped=prepare_targets(game,snapshot)
    except DataSourceError as exc:
        return dict(matches=[],evaluated=0,unavailable=2*len(snapshot['rows']),consensus=True), [str(exc)]
    targets={ticker:target[0] if target else dict(market_key='unsupported',market='Unsupported contracts')
             for ticker,target in mapped.items()}
    groups={False:[],True:[]}
    for row in snapshot['rows']:
        groups[targets[row['ticker']]['market_key'].startswith('player_')].append(row)
    assignments=quick_methods.plan(targets.values(),methods,player_methods,prompt_methods)
    needed={method for choices in assignments.values() for method in choices}
    # A refresh can finish after the quote arrived. Fetch before freezing the
    # analysis cutoff, then use one report for every method in this scan.
    store=getattr(availability,'store',None)
    packet=None
    check_roles=False
    if (isinstance(store,AvailabilityStore) and game['sport'] in {'NBA','NFL'}
            and needed.intersection(quick_methods.player_methods(game['sport']))):
        now=store.now()
        remaining=(parse_time(source['commence_time'])-now).total_seconds()
        check_roles=0 < remaining <= (48*3600 if game['sport']=='NBA' else 7*86400)
        if check_roles:
            if report:report(11,'Checking pregame injuries')
            packet,_=store.load(source)
        source=current_analysis_snapshot(source,now=store.now())
        if packet and parse_time(packet['fetched_at'])>parse_time(source['pulled_at']):
            packet,_=store.at_cutoff(source)
    else:
        source=current_analysis_snapshot(source)
    revision=availability_revision(game['sport'])
    prompts={ticker:quick_methods.prompt_key(target) for ticker,target in targets.items()}
    inputs={player:({**snapshot,'rows':rows},(source,{row['ticker']:mapped[row['ticker']] for row in rows}),
                    tuple(contract_pricing(row) for row in rows))
            for player,rows in groups.items()}
    def price(method, player):
        subset,prepared,contracts=inputs[player]
        game_method,player_method=(methods[0],method) if player else (method,player_methods[0])
        context=identity(game,selected,game_method,player_method,revision=revision)
        models=calculate(game,subset,selected,game_method,player_method,game_forecast,player_forecast,
                         context=context,prepared=prepared,contracts=contracts,include_presentation=False)
        displayed=decorate(subset,game,selected,game_method,player_method,models,context=context,contracts=contracts)
        ranking=rank(displayed,ALL_PROBABILITIES)
        ranking['injury_report']=models.get('injury_report')
        ranking['scan_report_at']=(packet or {}).get('fetched_at')
        return (ranking,models.get('errors',[]),displayed['rows'] if player else [],
                models.get('player_fits',{}).get(subset.get('category','')) if player else None)

    def evaluate_price(method,player):
        if evaluate_method is None:return price(method,player)
        return evaluate_method(method,lambda:price(method,player),lambda record:
            record[0].get('scan_report_at')==(packet or {}).get('fetched_at')
            and all(error.startswith('Game injuries:') for error in record[1])
            and (not record[3] or stored_fit(record[3]) is not None))
    def evaluate(method,player):
        if not packet:return evaluate_price(method,player)
        with store.scan_report(source,packet):
            return evaluate_price(method,player)
    tasks={method:lambda method=method:evaluate(method,False) for method in quick_methods.game_methods(game['sport']) if method in needed}
    tasks.update({method:lambda method=method:evaluate(method,True) for method in quick_methods.player_methods(game['sport']) if method in needed})
    forecasts=run_forecasts(tasks,game['sport'],report,use_saved_history=True)
    if report:report(85,'Applying thresholds and ranking selections')
    ranked=quick_methods.consensus({method:record[0] for method,record in forecasts.items()},assignments,
        snapshot['rows'],criteria,lambda item:(item['row']['ticker'],item['side']),consensus_rankings,
        prompt=lambda row:prompts[row['ticker']],sides=2,prompt_criteria=prompt_criteria)
    ranked['injury_report']=latest(*(record[0].get('injury_report') for record in forecasts.values()))
    for item in ranked['matches']:
        item['target'],item['invert']=mapped[item['row']['ticker']]
    annotate(ranked)
    if game['sport']=='NBA':
        from app.sections.markets.mispricing import prioritize_probability
        prioritize_probability(ranked,criteria)
    ranked['player_lines']=[row for _,_,rows,_ in forecasts.values() for row in rows]
    ranked['player_fits']={method:record[3] for method,record in forecasts.items() if record[3]}
    if check_roles:
        from .kalshi_roles import screen
        screen(ranked,source,availability,packet,{m:stored_fit(key) for m,key in ranked['player_fits'].items()})
    errors=list(dict.fromkeys(error for _,messages,_,_ in forecasts.values() for error in messages))
    return ranked,errors

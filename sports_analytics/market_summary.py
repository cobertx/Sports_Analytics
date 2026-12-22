"""Cross-provider game matching and one shared, historical-only forecast."""
import math
import re

from models.Game_Outcome.PPP.PPP import fair_american_odds,implied_probability
from models.season_weights import POLICY_VERSION
from .kalshi import parse_time
from app.sections.exchanges.kalshi_view import matchup,team_identity
from .kalshi_analysis import adapter as kalshi_target,implied as exchange_implied,tradable
from app.sections.markets.market_view import MARKET_NAMES,_market_probability,selection_text
from app.sections.markets.mispricing import run_forecasts
from app.sections.markets.prompt_history import exchange_target
from .availability import revision as availability_revision
from .availability_adjustment import note as availability_note
from .injury_report import from_forecasts
from .nfl_markets import DEDICATED_SPORTSBOOKS, SPORTSBOOKS

PROVIDERS = ('FanDuel', 'Kalshi', 'Polymarket', *DEDICATED_SPORTSBOOKS.values())
MARKET_ROUTE = re.compile(r'#(nba|nfl|ncaaf)-((?:market-summary|betmgm-market)(?:\?game=\d+)?|'
                          r'arbitrage-opportunities|draftkings-market)')


def route(value):
    match = MARKET_ROUTE.fullmatch(value or '')
    return match[1].upper() if match else None


def route_mode(value):
    match = MARKET_ROUTE.fullmatch(value or '')
    if match and match[2] == 'arbitrage-opportunities':
        return 'arbitrage'
    mode = match[2].partition('?')[0] if match else 'market-summary'
    return mode.removesuffix('-market') if mode != 'market-summary' else 'summary'


def providers_for(mode):
    return (DEDICATED_SPORTSBOOKS[mode],) if mode in DEDICATED_SPORTSBOOKS else PROVIDERS


def matching_game(game,sport,catalog):
    """Require both teams, a nearby start, and exactly one matching event."""
    wanted={team_identity(game[side]['name'],sport)['name'].casefold() for side in ('away','home')}
    start=parse_time(game.get('start'))
    if len(wanted)!=2 or not start:return None
    found=[]
    for candidate in (catalog or {}).get('games',[]):
        if candidate.get('sport')!=sport:continue
        teams=matchup(candidate);stamp=parse_time(candidate.get('start'))
        if not teams or not stamp or abs((stamp-start).total_seconds())>90*60:continue
        if {team['name'].casefold() for team in teams[0]}==wanted:found.append(candidate)
    return found[0] if len(found)==1 else None


def exchange_bundle(provider, game, snapshot):
    found=matchup(game)
    if not found:
        return None
    away,home=found[0]
    return dict(id=str(game['id']),sport=game['sport'],oriented=found[1]==['Away','Home'],
                game={**game,'away':away,'home':home},
                providers={provider:dict(snapshot=snapshot,game=game)})


def polymarket_target(snapshot,row):
    kind=row.get('sports_market_type','')
    rules=' '.join(str(row.get(key) or '') for key in ('title','rules_primary','rules_secondary'))
    # Only full-game binary outcomes with unambiguous settlement boundaries.
    if (re.search(r'\b(protected|refund|regulation.only|first half|second half|quarter)\b|50\s*(?:cents|/\s*50)|\$0\.50',rules,re.I)
            or kind in {'first_td','last_td'}):return None
    target=exchange_target(snapshot,row,'Polymarket','yes')
    if not target or target.get('note'):return None
    line=target.get('line')
    if not isinstance(line,(int,float)) or not math.isfinite(line):return None
    if kind!='moneyline' and (line*2%2!=1):return None
    team_total=target['market']=='team_total'
    spread=target['market']=='alternate_spreads'
    player=target['kind']=='player'
    key='team_totals' if team_total else target['market']+('_alternate' if player else '')
    side='Over' if target['compare'] in {'gt','ge'} else 'Under'
    return dict(market_key=key,subject=target['name'] if player or spread or team_total else side,
                selection=target['name'] if spread else side,line=-line if spread else line,
                group='Game' if not player else row['category'],market=row['title'],odds=None),False


def comparison(target,invert,side,provider,sport,teams):
    """Identify the same integer-valued outcome, including its push treatment."""
    if not target:return None
    key=target['market_key'].removesuffix('_alternate')
    spread=key=='alternate_spreads';player=key.startswith('player_')
    if not spread and target['selection'] not in {'Over','Under'}:return None
    line=target.get('line')
    if not isinstance(line,(int,float)) or not math.isfinite(line):return None
    subject=team_identity(target['subject'],sport)['name'] if spread or key=='team_totals' else target['subject'] if player else ''
    boundary=-line if spread else line
    compare='gt' if spread or target['selection']=='Over' else 'lt'
    push=provider in SPORTSBOOKS and float(line).is_integer()
    if invert != (side=='no'):compare={'gt':'le','lt':'ge'}[compare]
    if spread and compare in {'lt','le'}:
        other=[team for team in teams if team!=subject]
        if len(other)!=1:return None
        subject=other[0];boundary=-boundary
        compare={'lt':'gt','le':'ge'}[compare]
    # A half-point boundary gives identical winning outcomes for integer stats.
    # Integer sportsbook lines retain their separate refunded equality outcome.
    if not push:
        boundary=(math.floor(boundary)+.5 if compare in {'gt','le'} else math.ceil(boundary)-.5)
        compare='gt' if compare in {'gt','ge'} else 'lt'
    category='Player Props' if player else 'Game Lines'
    market=MARKET_NAMES.get(key+'_alternate',MARKET_NAMES.get(key,(key.replace('_',' ').title(),)))[0]
    group=subject+' - '+market if player else subject+' - Team total' if key=='team_totals' else 'Spread / Winner' if spread else 'Game Total'
    label=f'{subject} {-boundary:+g}' if spread else f'{"Over" if compare=="gt" else "Under"} {boundary:g}'
    if spread and target.get('market')=='Moneyline':label=f'{subject} moneyline'
    if key=='team_totals':label=subject+' '+label
    return dict(key=[category,key,' '.join(subject.casefold().split()),boundary,compare,push],
                category=category,group=group,label=label,line=-boundary if spread else boundary,
                note=f'Push at {line:g}' if push else '')


def entries(bundle):
    game=bundle['game'];sport=bundle['sport'];result=[]
    teams=[team_identity(game[side]['name'],sport)['name'] for side in ('home','away')]
    for provider in PROVIDERS:
        record=bundle.get('providers',{}).get(provider) or {}
        snapshot=record.get('snapshot')
        if not snapshot:continue
        context={**snapshot,'game':record.get('game')}
        for index,row in enumerate(snapshot['rows']):
            if provider in SPORTSBOOKS:
                target=dict(row);invert=False;sides=[None]
                if target['market_key'] not in {'alternate_spreads','alternate_totals','team_totals'} and not target['market_key'].startswith('player_'):target=None
            else:
                adapted=(kalshi_target(row,sport,teams) if provider=='Kalshi' else polymarket_target(context,row))
                target,invert=adapted if adapted else (None,False);sides=['yes','no']
            key=target['market_key'] if target else ''
            player=key.startswith('player_')
            if target:
                market=MARKET_NAMES.get(key,(key.replace('alternate_','').replace('_',' ').title(),))[0]
                group=(target['subject']+' - '+market if player else
                       target['subject']+' - Spread / Winner' if key=='alternate_spreads' else
                       target['subject']+' - Team total' if key=='team_totals' else 'Game Total')
                category='Player Props' if player else 'Game Lines'
            else:
                group=row.get('event_title') or row.get('market') or row.get('title') or 'Other markets'
                category='Game Lines' if provider in SPORTSBOOKS and row['market_key']=='h2h' else 'Other Markets'
            for side in sides:
                try:
                    market_implied=(implied_probability(row['odds']) if side is None and row.get('odds') is not None else
                                    exchange_implied(row,side) if side else None)
                except (TypeError,ValueError,OverflowError):market_implied=None
                result.append(dict(provider=provider,index=index,side=side,target=target,invert=invert,
                    tradable=provider in SPORTSBOOKS or tradable(row),
                    comparison=comparison(target,invert,side,provider,sport,teams),
                    category=category,group=group,line=target.get('line') if target else row.get('line'),
                    selection=selection_text(row) if side is None else row['title']+' - '+row[side+'_label'],implied=market_implied,
                    odds=(row.get('odds') if side is None else fair_american_odds(market_implied)) if market_implied is not None else None,
                    ask=row.get(side+'_ask') if side else None,status=row.get('status','Saved quote'),
                    probability=None,model_odds=None,edge=None,method=None,
                    detail='No compatible full-game model for this contract or its settlement rules.' if target is None else 'Calculating the selected method.'))
    return result


def current_models(models,bundle,method,player_method):
    return bool(models and not models.get('pending') and models.get('weighting_policy')==POLICY_VERSION and
                models.get('availability_revision')==availability_revision(bundle['sport']) and
                [models.get('bundle_id'),models.get('method'),models.get('player_method')]==[bundle['id'],method,player_method])


def prepare_forecast(bundle):
    rows=entries(bundle);game=bundle['game'];sport=bundle['sport']
    stamps=[parse_time(record['snapshot'].get('pulled_at') or record['snapshot'].get('fetched_at') or
                       record['snapshot'].get('metadata_fetched_at')) for record in bundle['providers'].values() if record.get('snapshot')]
    start=parse_time(game.get('start'));stamps=[stamp for stamp in stamps if stamp]
    cutoff=min([start,*stamps]) if start and stamps else None
    unique={}
    for row in rows:
        target=row['target']
        if target:unique.setdefault(tuple(target.get(key) for key in ('market_key','subject','selection','line')),target)
    if not cutoff:return rows,None
    source=dict(sport=sport,game_id=str(game['id']),home_team=team_identity(game['home']['name'],sport)['name'],
                away_team=team_identity(game['away']['name'],sport)['name'],commence_time=start.isoformat(),
                pulled_at=cutoff.isoformat(),game={'neutral':bool(game.get('neutral',False))},rows=list(unique.values()))
    return rows,source


def target_key(target):
    key=tuple(target.items())
    try:hash(key)
    except TypeError:return None
    return key


def calculate(bundle,method,player_method,game_forecast,player_forecast,*,kinds=('game','player'),prepared=None,inline=False,
              include_distributions=False):
    base_rows,source=prepare_forecast(bundle) if prepared is None else prepared
    sport=bundle['sport']
    if source is None:
        return dict(bundle_id=bundle['id'],method=method,player_method=player_method,rows=clean(base_rows),cutoff=None,weighting_policy=POLICY_VERSION,
                    errors=['Timestamped quotes and a game start are required for calculated probabilities.'])
    cutoff=source['pulled_at']
    tasks={}
    if 'game' in kinds and any(not target['market_key'].startswith('player_') for target in source['rows']):
        tasks['game']=lambda:game_forecast(source,method)
    if 'player' in kinds and any(target['market_key'].startswith('player_') for target in source['rows']):
        tasks['player']=lambda:player_forecast(source,player_method)
    forecasts={kind:work() for kind,work in tasks.items()} if inline else run_forecasts(tasks,sport) if tasks else {}
    rows=[dict(row) for row in base_rows]
    estimates={}
    for row in rows:
        target=row['target']
        if not target:continue
        if ('player' if target['market_key'].startswith('player_') else 'game') not in kinds:continue
        player=target['market_key'].startswith('player_');row['method']=player_method if player else method
        forecast=forecasts.get('player' if player else 'game',(None,None))[0]
        try:
            # Include every target field, including provider-specific metadata.
            # An alternate quote or its opposite exchange side can share pricing.
            key=target_key(target)
            if key is None or key not in estimates:
                if forecast and target['market_key'] in {'alternate_spreads','team_totals'}:
                    team=forecast.diagnostics.get('team_aliases',{}).get(target['subject']) or (
                        forecast.home_team if target['subject']==source['home_team'] else
                        forecast.away_team if target['subject']==source['away_team'] else None)
                    estimate=None
                    if team:
                        estimate=(forecast.team_total(team,target['line'],target['selection'])
                                  if target['market_key']=='team_totals' else forecast.spread(team,target['line']))
                else:estimate=_market_probability(target,forecast)
                if key is not None:estimates[key]=estimate
            else:estimate=estimates[key]
            probability=(estimate.probability if row['provider'] in SPORTSBOOKS else
                         estimate.loss if row['invert'] else estimate.win) if estimate else None
            if row['side']=='no' and probability is not None:probability=1-probability
            if probability is not None and (not math.isfinite(probability) or not 0<=probability<=1):probability=None
        except (TypeError,ValueError,OverflowError):probability=None
        row.update(probability=probability,model_odds=fair_american_odds(probability),
                   edge=probability-row['implied'] if probability is not None and row['implied'] is not None else None,
                   detail='Forecast as of '+cutoff if probability is not None else 'History or this forecast target is unavailable.')
    sources=[record[0] for record in forecasts.values()]
    report=from_forecasts(*sources)
    injuries=availability_note(*sources) if not report else None
    result=dict(bundle_id=bundle['id'],method=method,player_method=player_method,rows=clean(rows),cutoff=cutoff,weighting_policy=POLICY_VERSION,
                availability_revision=availability_revision(sport),injury_report=report,
                errors=[f'{method if kind=="game" else player_method}: {record[1]}' for kind,record in forecasts.items() if record[1]]+
                       ([injuries] if injuries else []))
    if include_distributions:
        from app.sections.markets.game_distribution import distributions
        from app.sections.markets.prop_probability import remember_fit
        gf=forecasts.get('game',(None,))[0]
        if gf:
            try:result['game_distributions']=distributions(gf,source,method)[0]
            except (AttributeError,ValueError,TypeError,OverflowError):pass
        result['player_fit']=remember_fit(forecasts.get('player',(None,))[0])
    return result


def clean(rows):
    return [{key:value for key,value in row.items() if key not in {'target','invert'}} for row in rows]

"""Small navigation contexts and pure UI descriptions; no model work."""
from functools import wraps
import json
import re

from dash import Input, Output, State, html, no_update
from dash._utils import to_json
from dash.exceptions import PreventUpdate
from sports_analytics.data import SOURCES
from sports_analytics.nba_markets import NBA_MARKETS
from sports_analytics.nfl_markets import SPORTSBOOK_NAMES, NFL_MARKETS, sportsbook_markets
from sports_analytics.ncaaf_markets import NCAAF_MARKETS
from sports_analytics.kalshi_analysis import FILTER
from sports_analytics.schedule import FANDUEL_LINKS
from app.sections.historical.historical_view import navigation as historical_navigation, historical_route
from sports_analytics.historical_links import history_target
from app.sections.markets.market_navigation import market_bookmaker, market_game_id, market_game_sport, remembered_market
from app.sections.backtesting.backtesting_view import (backtesting_route, navigation as backtesting_navigation,
                               summary_route as backtest_summary_route, PERFORMANCE_ROUTE)
from sports_analytics.information import route as information_route
from app.sections.exchanges import kalshi_view as default_view
from app.sections.exchanges.kalshi_view import route as kalshi_route
from sports_analytics.filtered_results import route as filtered_results_route
from sports_analytics import market_summary
from app.sections.exchanges import polymarket_view
from app.sections.research import research_view

PAGES=('historical','market','kalshi','polymarket','market-summary','filtered-results','backtesting','in-game','information','odds','pnl')


def scoped_callback(app,page,*dependencies,**options):
    """Wake only the active workspace; keep original function arguments intact.

    Global navigation values remain server-validated State. The small context
    changes only while its workspace is active, so leaving a page generates no
    data request there. Independent controls still use their original Inputs.
    """
    # The initial layout has no scope. The navigation callback supplies it
    # after resolving the URL, which also triggers the active workspace.
    options.setdefault('prevent_initial_call', True)
    converted=[];count=0;route=False
    for dependency in dependencies:
        if isinstance(dependency,(Input,State)):
            count+=1
            if isinstance(dependency,Input) and dependency.component_id=='market-url':route=True
            if isinstance(dependency,Input) and isinstance(dependency.component_id,str) and dependency.component_id in {'market-url','sport','workspace-page'}:
                dependency=State(dependency.component_id,dependency.component_property)
        converted.append(dependency)
    def decorate(function):
        @wraps(function)
        def dispatch(*values):
            if len(values)==count+4:
                *values,context,current_page,sport,location=values
                active='backtesting' if sport=='RESEARCH' else 'odds' if sport=='ODDS_API' else 'pnl' if sport=='PNL' else current_page
                if (not isinstance(context,dict) or context.get('v')!=1 or active!=page or
                    (context.get('sport'),context.get('page'))!=(sport,current_page) or
                    ('hash' in context and context['hash']!=(location or ''))):
                    raise PreventUpdate
            return function(*values)
        return app.callback(*converted,Input('nav-'+page+('' if route else '-active'),'data'),State('workspace-page','value'),
                            State('sport','value'),State('market-url','hash'),**options)(dispatch)
    return decorate


def register_shell(app,*outputs):
    # Generate the finite UI descriptors from the existing Python presentation
    # function. This keeps labels/visibility consistent without a server request.
    views=[];lookup={}
    for page in PAGES:
        for sport in ('NBA','NFL','NCAAF','ODDS_API','RESEARCH','PNL'):
            value=navigate(page,sport)
            if value not in views:views.append(value)
            lookup[f'{page}:{sport}']=views.index(value)
    app.clientside_callback('function(page,sport){const views='+json.dumps(views)+',lookup='+json.dumps(lookup)+';'
        'return views[lookup[page+":"+sport]??lookup["historical:"+sport]];}',
        *outputs,Input('workspace-page','value'),Input('sport','value'))


def register_sidebar(app,*outputs):
    links={f'{sport}:{kind}:{active}':sport_page_navigation(page,sport,kind)[0]
           for sport in SOURCES for kind in ('team','player')
           for active,page in enumerate(('market','historical'))}
    app.clientside_callback('''function(page,sport,kind,saved){
        const links='''+to_json(links)+''';
        const active=value=>'sport-page-link'+(page===value?' active':'');
        const entry=saved?.v===2?saved.entries?.['market:'+sport]:saved?.[sport], remembered=entry&&new RegExp('^#'+sport.toLowerCase()+'-game-[0-9]+$').test(entry.route||'');
        const history=['historical','in-game'].includes(page);
        return [links[[sport,kind||'team',Number(page==='historical')].join(':')]||[],{display:['NBA','NFL','NCAAF'].includes(sport)?'block':'none'},
          history?'active':'',active('market'),page==='backtesting'?'active':'',remembered?entry.route:'#'+sport.toLowerCase()+'-games'];
    }''',*outputs,Input('workspace-page','value'),Input('sport','value'),Input('entity-type','value'),Input('market-return','data'))

    # Keep the Backtesting menu mounted when navigating within a sport.
    menus=to_json({sport:backtesting_navigation(sport) for sport in SOURCES})
    app.clientside_callback('function(sport){const menus='+menus+';return menus[sport]||[];}',
                            Output('backtesting-navigation','children'),Input('sport','value'))


def register_visibility(app,function,*outputs):
    views=[];lookup={}
    for page in PAGES:
        for sport in ('NBA','NFL','NCAAF','RESEARCH','ODDS_API','PNL'):
            value=function(page,sport)
            if value not in views:views.append(value)
            lookup[page+':'+sport]=views.index(value)
    app.clientside_callback('function(page,sport){const views='+json.dumps(views)+',lookup='+json.dumps(lookup)+';'
        'return views[lookup[page+":"+sport]??lookup["historical:"+sport]];}',
        *outputs,Input('workspace-page','value'),Input('sport','value'))


def register_research_visibility(app,*outputs):
    app.clientside_callback('''function(sport,hash){
        const research=sport==='RESEARCH',hidden={display:'none'},
            player=/^#research-player-stats-(?!comparison$)[a-z0-9-]+$/.test(hash||'');
        return [research?hidden:{},research?hidden:{},{display:research?'block':'none'},
            {display:research?'block':'none'},{display:research&&player?'block':'none'}];
    }''',*outputs,Input('sport','value'),Input('market-url','hash'))


def register(app):
    # Stop view polling on hidden pages while the independent global job
    # monitor and worker processes continue. Keep each job's disabled policy.
    for identity in ('backtest-poll','comparison-poll','performance-poll'):
        app.clientside_callback("function(page,sport){return page==='backtesting'||sport==='RESEARCH'?-1:0;}",
            Output(identity,'max_intervals'),Input('workspace-page','value'),Input('sport','value'))
    identities=['nav-'+page+suffix for page in PAGES for suffix in ('','-active')]
    app.clientside_callback('''function(hash,sport,page,...previous){
        const names='''+json.dumps(PAGES)+''', last=previous.pop(),
          active=sport==='RESEARCH'?'backtesting':sport==='ODDS_API'?'odds':sport==='PNL'?'pnl':page,
          key=sport+':'+active, entering=key!==last, no=window.dash_clientside.no_update;
        const values=names.flatMap((name,i)=>{if(name!==active)return [no,no];
            return [0,1].map(offset=>{const before=previous[i*2+offset], value={v:1,sport,page,
                visit:(before?.visit||0)+(entering?1:0)};
              if(!offset)value.hash=hash||'';
              return JSON.stringify(before)===JSON.stringify(value)?no:value;});});
        return [...values,entering?key:no];
    }''',*[Output(identity,'data') for identity in identities],Output('nav-active','data'),
        Input('market-url','hash'),Input('sport','value'),Input('workspace-page','value'),
        *[State(identity,'data') for identity in identities],State('nav-active','data'))



def navigate(page, sport):
    odds = sport == "ODDS_API"
    personal=sport=='PNL'
    research=sport=='RESEARCH'
    market = page == "market" and not odds and not research and not personal
    backtesting = research or (page == 'backtesting' and not odds and not personal)
    in_game = page == 'in-game' and sport in {'NBA','NFL'}
    kalshi = page == 'kalshi' and sport in SOURCES
    polymarket = page == 'polymarket' and sport in SOURCES
    summary = page == 'market-summary' and sport in SOURCES
    filtered = page == 'filtered-results' and sport in SOURCES
    information=page=='information' and sport in {'NBA','NFL'}
    exchange = 'Polymarket' if polymarket else 'Kalshi' if kalshi else None
    return ({"display": "none" if market or odds or backtesting or in_game or exchange or summary or filtered or information or personal else "grid"}, {"display": "block" if market else "none"},
            FANDUEL_LINKS.get(sport, FANDUEL_LINKS["NBA"]), not market,
            {"display": "none" if odds or personal else "grid"}, {"display": "block" if odds else "none"}, not odds,
            {'display':'block' if backtesting else 'none'})


def sport_page_navigation(page,sport,kind,market_return=None):
    visible=sport in SOURCES
    history=page=='historical'
    links=historical_navigation(sport,kind,active=history)
    if sport=='NCAAF' and kind=='player' and history:
        links=[html.A('Team Statistics',href='#historical-team',className='backtesting-model-link',**{'aria-current':'false'})]
        links.append(html.Span('Player Statistics (saved)',className='backtesting-model-link active',**{'aria-current':'page'}))
    remembered=remembered_market(market_return,sport)
    return (links,{'display':'block' if visible else 'none'},
        'active' if page in {'historical','in-game'} else '',
        'sport-page-link'+(' active' if page=='market' else ''),
        'active' if page=='backtesting' else '',remembered['route'] if remembered else f'#{sport.lower()}-games')


def restore_game_route(location_hash,sport=None,page=None):
    def destination(next_sport,next_page):
        # Re-emitting an unchanged sport wakes every sport-dependent page.
        return (no_update if next_sport==sport else next_sport,
                no_update if next_page==page else next_page)
    if location_hash=='#pnl-history':return destination('PNL','pnl')
    if market_bookmaker(location_hash)=='draftkings':
        return destination(location_hash.split('-')[0][1:].upper(),'market')
    if market_summary.route(location_hash):return destination(market_summary.route(location_hash),'market-summary')
    if filtered_results_route(location_hash):return destination(filtered_results_route(location_hash),'filtered-results')
    if information_route(location_hash):return destination(information_route(location_hash)['sport'],'information')
    if kalshi_route(location_hash):return destination(kalshi_route(location_hash)[0],'kalshi')
    if polymarket_view.route(location_hash):return destination(polymarket_view.route(location_hash)[0],'polymarket')
    in_game = re.fullmatch(r'#(nba|nfl)-in-game-data', location_hash or '')
    if in_game:return destination(in_game[1].upper(),'in-game')
    if location_hash=='#research' or research_view.route(location_hash):return destination('RESEARCH','backtesting')
    if historical_route(location_hash):
        target=history_target(location_hash)
        return destination(target['sport'] if target else no_update,'historical')
    summary=backtest_summary_route(location_hash)
    if summary:return destination(summary['sport'] or no_update,'backtesting')
    if location_hash in {'#backtesting',PERFORMANCE_ROUTE} or backtesting_route(location_hash):
        return destination(no_update,'backtesting')
    schedule=re.fullmatch(r'#(nba|nfl|ncaaf)-games',location_hash or '')
    if schedule:return destination(schedule[1].upper(),'market')
    if not market_game_id(location_hash):
        raise PreventUpdate
    return destination(market_game_sport(location_hash), "market")



def exchange_visibility(provider,page, sport, location_hash, frequency, selected, game, category=None):
    prefix=provider.lower()
    view=polymarket_view if provider=='Polymarket' else default_view
    active = page == prefix and sport in {'NBA','NFL','NCAAF'}
    route = view.route(location_hash)
    detail = active and route and route[0] == sport and bool(route[1])
    default_frequency = default_view.DEFAULT_QUOTE_UPDATE_SECONDS[provider]
    frequency = frequency if frequency in {0, 2, 5, 10, 30} else default_frequency
    live = (active and detail and game and game.get('sport') == sport and selected == 'live'
            and frequency > 0 and category not in {FILTER,'Additional Information'})
    return ({'display': 'grid' if active else 'none'}, {} if sport in {'NBA','NFL','NCAAF'} else {'display': 'none'},
            'sport-page-link' + (' active' if active else ''), view.href(sport),
            {'display': 'none' if detail else 'block'}, {'display': 'block' if detail else 'none'}, view.href(sport),
            not active, not bool(live), 1000 * (frequency or default_frequency))



def market_detail_labels(location_hash):
    return sportsbook_labels(market_game_sport(location_hash) or "NFL", market_bookmaker(location_hash))


def sportsbook_labels(sport, book):
    if book == 'draftkings':
        return f"#{sport.lower()}-draftkings-market", "DraftKings · Moneyline, spread and total · 0 API credits"
    package = {'NBA': NBA_MARKETS, 'NFL': NFL_MARKETS, 'NCAAF': NCAAF_MARKETS}[sport]
    return f"#{sport.lower()}-games", f"{SPORTSBOOK_NAMES[book]} only · Up to {len(package)} credits per new pull"


def full_market_label(sport):
    package = {'NBA': NBA_MARKETS, 'NFL': NFL_MARKETS, 'NCAAF': NCAAF_MARKETS}[sport]
    return f"Full markets · Up to {len(sportsbook_markets(package))} API credits"



def forecast_methods(location_hash, previous):
    from app.sections.markets.quick_methods import game_methods,game_options
    sport=market_game_sport(location_hash)
    return game_options(sport),previous if previous in game_methods(sport) else 'PPP'



def research_visibility(sport,location_hash):
    research=sport=='RESEARCH';hidden={'display':'none'}
    route=research_view.route(location_hash)
    return (hidden if research else {},hidden if research else {},
            {'display':'block' if research else 'none'},{'display':'block' if research else 'none'},
            {'display':'block' if research and route and route[0]=='player-stats' and route[1]!='comparison' else 'none'})



def in_game_visibility(page, sport):
    supported = sport in {'NBA', 'NFL'}
    nba, nfl = ({}, {'display': 'none'}) if sport == 'NBA' else ({'display': 'none'}, {})
    return ({'display': 'grid' if supported and page == 'in-game' else 'none'},
            {} if supported else {'display': 'none'}, f'#{sport.lower()}-in-game-data',
            'sport-page-link' + (' active' if page == 'in-game' else ''), nba, nba, nfl, nfl,
            {} if sport == 'NFL' else {'display': 'none'})



def summary_visibility(page,sport):
    active=page=='market-summary' and sport in SOURCES
    package={'NBA':NBA_MARKETS,'NFL':NFL_MARKETS,'NCAAF':NCAAF_MARKETS}.get(sport,{})
    credits=len(package)+(len(sportsbook_markets(package)) if package else 0)
    return ({'display':'grid' if active else 'none'},{} if sport in SOURCES else {'display':'none'},
            'sidebar-group'+(' active' if page in {'market','kalshi','polymarket','market-summary','filtered-results'} else ''),
            f'#{sport.lower()}-market-summary','sport-page-link'+(' active' if active else ''),
            f'Up to {credits} Odds API credits for FanDuel and BetMGM combined. DraftKings game lines, Kalshi and Polymarket are free.')



def filtered_visibility(page,sport):
    active=page=='filtered-results' and sport in SOURCES
    return ({'display':'grid' if active else 'none'},f'#{sport.lower()}-filtered-results',
        'sport-page-link'+(' active' if active else ''),not active)


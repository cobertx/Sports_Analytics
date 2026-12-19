"""Shared Quick Filtering settings for market types and individual prompts."""
import json
import math
from collections import Counter, defaultdict
from functools import lru_cache

from dash import ALL, Input, Output, State, dcc, html
from dash.exceptions import PreventUpdate

from app.sections.markets.market_view import MARKET_NAMES, NBA_COMBO_ORDER
from sports_analytics.nba_markets import NBA_MARKETS
from sports_analytics.nfl_markets import NFL_MARKETS

INHERIT='__default__'
GAME_METHODS=('PPP','EPA','ELO')
PLAYER_METHODS=('WHP','UO','OAM','PGE')
GAME_LABELS={'ELO':'ELO / Power Rating','PACE':'Pace & Possession (PACE)',
             'AODE':'Adjusted Offensive & Defensive Efficiency (AODE)','FF':'Four Factors (FF)'}
PLAYER_LABELS={'WHP':'Weighted Historical Performance (WHP)','UO':'Usage & Opportunity (UO)',
               'OAM':'Opponent-Adjusted Matchup (OAM)','PGE':'Pace & Game Environment (PGE)',
               'PTR':'Playing-Time Rotation (PTR)','ILA':'Injury & Lineup Adjustment (ILA)'}
MARKET_TYPES={'winner':'Game winner','spread':'Spreads','total':'Total points','team_totals':'Team totals',
              'player_combos':'Combos','player_anytime_td':'Anytime touchdown scorer',
              'player_1st_td':'First touchdown scorer','player_last_td':'Last touchdown scorer'}
METRICS={'probability':('Probability (%)',0,100),'edge':('Edge (pp)',-100,100)}


def game_methods(sport):
    return (*GAME_METHODS,'PACE','AODE','FF') if sport=='NBA' else GAME_METHODS


def game_options(sport=None):
    return [dict(label=GAME_LABELS.get(method,method),value=method) for method in game_methods(sport)]


def player_methods(sport):
    return (*PLAYER_METHODS,'PTR','ILA') if sport=='NBA' else PLAYER_METHODS


def player_options(sport=None, *, detailed=False):
    return [dict(label=PLAYER_LABELS[method] if detailed or method not in PLAYER_METHODS else method,value=method)
            for method in player_methods(sport)]


def register_controls(app, prefix, *, single=None, player_single=None):
    def quick_market_types(sport):
        if sport not in ('NBA', 'NFL', 'NCAAF'):
            raise PreventUpdate
        return market_controls(prefix, sport)

    page = 'market-summary' if prefix == 'summary' else prefix
    sport_store = prefix + '-quick-market-sport'
    # Keep the controls mounted on same-sport returns, including returns from history.
    app.clientside_callback('''function(context, previous) {
        const sport = context?.sport;
        return context?.v === 1 && ['NBA', 'NFL', 'NCAAF'].includes(sport) && sport !== previous
            ? sport : window.dash_clientside.no_update;
    }''', Output(sport_store, 'data'), Input('nav-' + page + '-active', 'data'),
        State(sport_store, 'data'), prevent_initial_call=True)

    quick_market_types.__name__ = prefix + '_quick_market_types'
    app.callback(Output(prefix + '-quick-market-types', 'children'), Input(sport_store, 'data'),
                 prevent_initial_call=True)(quick_market_types)

    def start(options, **settings):
        return '''function(sport,previous){
            const no=window.dash_clientside.no_update;
            if(!['NBA','NFL','NCAAF'].includes(sport))return [no,no];
            const options=sport==='NBA'?'''+json.dumps(options('NBA',**settings))+':'+json.dumps(options(**settings))+''';
            const supported=options.map(option=>option.value);
        '''

    for kind, options, common, control, default in [
        ('game',game_options,GAME_METHODS,single,'PPP'),
        ('player',player_options,PLAYER_METHODS,player_single,'WHP'),
    ]:
        options_id=prefix+'-quick-'+kind+'-methods'
        labels={'detailed':True} if kind=='player' and prefix!='summary' else {}
        app.clientside_callback(start(options,**labels)+'''
            const common='''+json.dumps(common)+''';
            const all=!Array.isArray(previous)||common.every(method=>previous.includes(method));
            const retained=all?supported:previous.filter(method=>supported.includes(method));
            return [options,retained.length?retained:supported];
        }''',Output(options_id,'options'),Output(options_id,'value'),Input('sport','value'),State(options_id,'value'))
        if control:
            single_start=start(options,detailed=True) if kind=='player' else start(options)
            app.clientside_callback(single_start+'''
                return [options,supported.includes(previous)?no:'''+json.dumps(default)+'''];
            }''',Output(control,'options'),Output(control,'value'),Input('sport','value'),State(control,'value'))


def scope(prefix,sport,game_id):
    return json.dumps([prefix,sport,str(game_id)],separators=(',',':'))


def market_scope(prefix,sport):
    return scope(prefix,sport,'')


def pattern_fields(prefix):
    return (dict(type=prefix+'-quick-prompt-method',scope=ALL,prompt=ALL),
            dict(type=prefix+'-quick-prompt-threshold',scope=ALL,prompt=ALL,metric=ALL))


def prompt_key(row):
    key=row['market_key'].removesuffix('_alternate')
    if key=='alternate_spreads':key='winner' if row.get('line')==0 else 'spread'
    elif key=='alternate_totals':key='total'
    subject=row.get('subject','') if key.startswith('player_') or key in {'winner','spread','team_totals'} else ''
    return _encode_prompt(key,subject)


@lru_cache(maxsize=4096)
def _encode_prompt(key,subject):
    # Lines, sides and methods share this label. Never cache a quote or a
    # user's settings here, only the deterministic JSON for two strings.
    return json.dumps([key,subject],ensure_ascii=False,separators=(',',':'))


@lru_cache(maxsize=4096)
def market_key(prompt):
    kind,_=json.loads(prompt)
    if kind in NBA_COMBO_ORDER:
        kind='player_combos'
    kind={'h2h':'winner','moneyline':'winner','spreads':'spread','totals':'total',
          'alternate_team_totals':'team_totals'}.get(kind,kind)
    return json.dumps([kind,None],separators=(',',':'))


def catalog(rows):
    prompts={}
    for row in rows:
        key=prompt_key(row)
        if key in prompts:continue
        kind,subject=json.loads(key)
        label=({'winner':'Game winner','spread':'Spread','total':'Total points','team_totals':'Team total'}.get(kind)
               or MARKET_NAMES.get(row['market_key'],MARKET_NAMES.get(kind+'_alternate',(row.get('market') or kind,)))[0])
        prompts[key]=dict(label=(subject+' — ' if subject else '')+label,player=kind.startswith('player_'))
    return dict(sorted(prompts.items(),key=lambda item:(item[1]['player'],item[1]['label'].casefold())))


def market_controls(prefix,sport):
    game=['winner','spread','total','team_totals']
    player_keys=(NBA_MARKETS if sport=='NBA' else NFL_MARKETS)
    players=dict.fromkeys(market_key(prompt_key(dict(market_key=key))) for key in player_keys if key.startswith('player_'))
    prompts={json.dumps([kind,None],separators=(',',':')):dict(label=MARKET_TYPES[kind],player=False) for kind in game}
    for key in players:
        kind,_=json.loads(key)
        label=MARKET_TYPES.get(kind) or MARKET_NAMES.get(kind+'_alternate',MARKET_NAMES.get(kind,(kind,kind)))[1]
        prompts[key]=dict(label=label,player=True)
    return prompt_controls(prefix,prompts,market_scope(prefix,sport),inherit='Use default methods')


def controls(prefix,rows,current_scope):
    prompts=catalog(rows)
    if not prompts:return html.P('No saved prompts are available for this game.',className='saved-market-empty')
    return prompt_controls(prefix,prompts,current_scope,inherit='Use market methods')


def prompt_controls(prefix,prompts,current_scope,*,inherit):
    sport=json.loads(current_scope)[1]

    def field(label,control):
        return html.Div([html.Label(label,htmlFor=json.dumps(control.id,sort_keys=True,ensure_ascii=False,
                       separators=(',',':'))),control],className='field')

    def card(key,prompt):
        identity=dict(scope=current_scope,prompt=key)
        methods=dcc.Dropdown(id=dict(type=prefix+'-quick-prompt-method',**identity),
            options=[dict(label=inherit,value=INHERIT),*(player_options(sport) if prompt['player'] else game_options(sport))],
            value=[INHERIT],multi=True,clearable=True,placeholder='Skipped',persistence=True,persistence_type='session')
        return html.Fieldset([html.Legend(prompt['label']),field('Methods',methods),threshold_fields(identity)],
                             className='quick-prompt-method')

    def threshold_fields(identity):
        return html.Div([field(label,dcc.Input(id=dict(type=prefix+'-quick-prompt-threshold',metric=metric,**identity),
            type='number',step='any',placeholder='Inherit',
            persistence=True,persistence_type='session')) for metric,(label,_,_) in METRICS.items()],
            className='quick-prompt-thresholds')

    return html.Div([card(key,prompt) for key,prompt in prompts.items()],className='quick-prompt-grid')


def market_panel(prefix):
    return html.Details([html.Summary('Settings by market type'),
        html.P('Specific methods replace the defaults for that market. Blank thresholds inherit the defaults below. '
               'Clear a method list to skip that market type.',
               className='ppp-comparison-note'),
        dcc.Store(id=prefix+'-quick-market-sport'),
        html.Div(id=prefix+'-quick-market-types')],className='quick-prompt-panel')


def prompt_inputs(values,identities,current_scope,*,ignore_stale):
    if values is None and identities is None:return
    if not isinstance(values,list) or not isinstance(identities,list) or len(values)!=len(identities):
        raise ValueError('Wait for the prompt settings to finish loading.')
    prefix,sport,_=json.loads(current_scope)
    global_scope=market_scope(prefix,sport)
    for value,identity in zip(values,identities):
        if not isinstance(identity,dict):raise ValueError('Choose a valid game or player prompt.')
        key=identity.get('prompt')
        try:kind,subject=json.loads(key)
        except (ValueError,TypeError):raise ValueError('Choose a valid game or player prompt.') from None
        if not isinstance(kind,str) or (subject is not None and not isinstance(subject,str)):
            raise ValueError('Choose a valid game or player prompt.')
        if identity.get('scope')!=(global_scope if subject is None else current_scope):
            if ignore_stale and subject is not None:continue
            raise ValueError('Prompt settings belong to another game or sport. Wait for this view to finish loading.')
        yield key,kind,identity,value


def choices(values,identities,current_scope,*,ignore_stale=False):
    result={}
    sport=json.loads(current_scope)[1]
    for key,kind,_,value in prompt_inputs(values,identities,current_scope,ignore_stale=ignore_stale):
        supported=player_methods(sport) if kind.startswith('player_') else game_methods(sport)
        if not isinstance(value,list) or any(method not in (*supported,INHERIT) for method in value):
            raise ValueError('Choose supported methods for each game or player prompt.')
        methods=[method for method in supported if method in value]
        if methods or INHERIT not in value:result[key]=methods  # Empty explicitly skips the prompt.
    return dict(sorted(result.items()))


def settings(values,identities,thresholds,threshold_ids,use_defaults,current_scope,*,ignore_stale=False):
    if 'all' in (use_defaults or ()):return {}
    methods=choices(values,identities,current_scope,ignore_stale=ignore_stale)
    criteria={}
    for key,_,identity,value in prompt_inputs(thresholds,threshold_ids,current_scope,ignore_stale=ignore_stale):
        if value is None:continue
        metric=identity.get('metric')
        if metric not in METRICS or not valid_threshold(metric,value):
            raise ValueError('Enter prompt probabilities from 0 to 100 and edge thresholds from -100 to 100.')
        criteria.setdefault(key,{})[metric]=value/100
    return {key:value for key,value in (('prompt_methods',methods),('prompt_criteria',criteria)) if value}


def valid_threshold(metric,value):
    _,low,high=METRICS[metric]
    return (isinstance(value,(int,float)) and not isinstance(value,bool) and math.isfinite(value) and low<=value<=high)


def methods_for(prompt,defaults,overrides):
    return overrides.get(prompt,overrides.get(market_key(prompt),defaults))


def criteria_for(prompt,default,overrides):
    return {**default,**overrides.get(market_key(prompt),{}),**overrides.get(prompt,{})}


def referenced_methods(games,players,overrides):
    return list(dict.fromkeys([*games,*players,*(method for values in overrides.values() for method in values)]))


def plan(rows,game_methods,player_methods,overrides=None):
    return {key:list(methods_for(key,player_methods if entry['player'] else game_methods,overrides or {}))
            for key,entry in catalog(rows).items()}


def reduces_methods(methods,players,overrides,previous_methods,previous_players,previous_overrides):
    """Check inherited and explicit prompt selections for a strict reduction."""
    defaults=(set(methods),set(players))
    previous_defaults=(set(previous_methods),set(previous_players))
    selections=list(zip(defaults,previous_defaults))
    for prompt in overrides.keys() | previous_overrides.keys():
        is_player=json.loads(prompt)[0].startswith('player_')
        selections.append((set(methods_for(prompt,defaults[is_player],overrides)),
                           set(methods_for(prompt,previous_defaults[is_player],previous_overrides))))
    return all(current <= previous for current,previous in selections) and any(
        current < previous for current,previous in selections)


def consensus(rankings,assignments,rows,criteria,selection_key,combine,*,prompt=prompt_key,sides=1,prompt_criteria=None):
    """Reuse each fitted method; intersect only the methods assigned to each prompt."""
    # A scan usually shares each quote object across all methods. Cached
    # rankings can have their own rows, so resolve those by value as before.
    counts=Counter()
    prompts={}
    for row in rows:
        key=prompt(row)
        counts[key]+=1
        prompts[id(row)]=key
    indexed={method:{} for method in rankings}
    for method,ranked in rankings.items():
        by_prompt=indexed[method]
        for item in ranked['matches']:
            row=item['row']
            key=prompts.get(id(row))
            if key is None:
                key=prompts[id(row)]=prompt(row)
            by_prompt.setdefault(key,[]).append(item)
    groups=defaultdict(list);excluded=0
    for key,methods in assignments.items():
        total=counts[key]*sides
        if not methods:excluded+=total;continue
        group=[]
        for method in methods:
            matches=indexed.get(method,{}).get(key,[])
            group.append((method,dict(matches=matches,evaluated=len(matches),unavailable=max(0,total-len(matches)))))
        active=criteria_for(key,criteria,prompt_criteria or {})
        groups[active['probability'],active['edge']].append(group)
    result=dict(matches=[],evaluated=0,unavailable=0,consensus=True,excluded=excluded,
                custom_criteria=any(key!=(criteria['probability'],criteria['edge']) for key in groups))
    for (probability,edge),group in groups.items():
        record=combine(group,dict(probability=probability,edge=edge),selection_key)
        result['matches'].extend(record['matches'])
        for key in ('evaluated','unavailable'):result[key]+=record[key]
    if len(groups)>1:
        result['matches'].sort(key=lambda item:(-item['edge'],-item['probability'],selection_key(item)))
    return result

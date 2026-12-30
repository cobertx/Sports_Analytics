"""Sport-scoped saved Quick Filtering selections, sorted by probability then edge."""
from app.components.presentation import table_cell, table_header
import sqlite3
from app.shell.navigation import scoped_callback,register_visibility,filtered_visibility

from dash import Input,Output,dash_table,dcc,html,no_update
from dash.exceptions import PreventUpdate

from sports_analytics.display_time import format_eastern
from sports_analytics.filtered_results import SPORTS
from sports_analytics import injury_history, nba_quick_probability
from app.sections.markets.market_view import criteria_match
from app.sections.markets.mispricing import prior_band_text
from app.sections.information.availability_view import HISTORY_NOTE, effect_details, history_text, impact_text


def layout():
    columns = [('open','Game markets'),('matchup','Game'),('selection','Selection'),
        ('minimum','Lowest forecast'),('implied','Market implied'),('probability','Filter probability'),('edge','Filter edge (pp)'),
        ('method','Methods'),('provider','Source'),('impact','Injury impact at scan'),
        ('splits','History · with → without'),('odds','Market odds'),
        ('history','Prior hit rate'),('criteria','Saved scan defaults'),
        ('start','Scheduled start'),('category','Category'),('market','Market'),('weighting','Weighting'),
        ('quote_time','Quote snapshot'),('saved_at','Filtered at')]
    return html.Section([
        html.Div(
            html.Div([
                html.Div('MARKET DATA',className='eyebrow accent'),
                html.H2('Filtered Results',id='filtered-results-title'),
                html.P('Qualifying selections saved by Quick Filtering across upcoming games. '
                       'Sorted by filter probability, then filter edge, highest first.'),
            ]),
            className='panel market-heading',
        ),
        html.Section([
            html.Div([
                html.Div([html.Label('Saved runs',htmlFor='filtered-results-scope'),dcc.Dropdown(id='filtered-results-scope',
                    options=[dict(label='Latest run per game and source',value='latest'),dict(label='All saved runs (including earlier weighting)',value='all')],
                    value='latest',clearable=False)],className='field'),
                html.Button('Refresh saved results',id='filtered-results-refresh',n_clicks=0,className='export-button'),
                dcc.Checklist(id='filtered-results-strict', options=[
                    dict(label=' Only show probability > 80% and edge > 1 pp', value='strict'),
                    dict(label=' Only injury-related lines at scan time', value='injuries'),
                    dict(label=' Highest probability per game and source', value='one')],
                    value=[], labelStyle={'display':'block','color':'var(--text)'}, persistence=True, persistence_type='session'),
            ],className='market-controls'),
            html.P(id='filtered-results-status',className='load-status',role='status'),
            html.P('New scans use the lowest selected forecast as the filter probability. Older runs marked “Midpoint” retain their original blend with the FanDuel price. '
                   'Filter edge equals filter probability minus market implied. Hover over Lowest forecast for each method’s estimate.',className='ppp-comparison-note'),
            html.P('Select a row to see all injury comparisons. '+HISTORY_NOTE,className='ppp-comparison-note'),
            html.Div(id='filtered-injury-history',role='status'),
            html.Div(
                dash_table.DataTable(id='filtered-results-table',data=[],columns=[dict(id=key,name=label,
                    **({'presentation':'markdown'} if key=='open' else {'type':'numeric','format':{'specifier':'.2%'}}
                       if key in {'minimum','probability','implied'} else {'type':'numeric','format':{'specifier':'+.2f'}}
                       if key=='edge' else {'type':'numeric','format':{'specifier':'+.0f'}} if key=='odds' else {})) for key,label in columns],
                    markdown_options={'link_target':'_self'},cell_selectable=True,page_size=25,filter_action='native',
                    style_cell_conditional=[{'if':{'column_id':'splits'},'minWidth':'250px','textAlign':'left'}],
                    sort_action='native',sort_mode='multi',sort_by=[dict(column_id='probability',direction='desc'),dict(column_id='edge',direction='desc')],
                    tooltip_duration=None,style_data_conditional=[
                        {'if':{'column_id':'probability','filter_query':'{probability} < {minimum}'},
                         'color':'var(--warning)','fontWeight':600}],
                    style_cell=table_cell(minWidth='110px', maxWidth='290px', whiteSpace='normal', height='auto'),style_header=table_header()),
                className='filtered-results-table-region',role='region',tabIndex=0,
                **{'aria-label':'Filtered results table'},
            ),
            html.P('Latest runs use current-season weighting. All saved runs includes earlier weighting. '
                   'NBA hit rates use earlier lines from the same source, method set and probability range. Injury notes reflect the saved scan. '
                   'This page reads local results only and hides games at their scheduled start.',className='ppp-comparison-note'),
        ],className='panel filtered-results-body'),
        dcc.Interval(id='filtered-results-clock',interval=30000,disabled=True),
    ],id='filtered-results-page',className='filtered-results',style={'display':'none'},
        **{'aria-labelledby':'filtered-results-title'})


def selection_label(row):
    selection = row['selection']
    direction = row.get('direction')
    if row['provider'] == 'Kalshi':
        title, separator, label = selection.rpartition(' — ')
        if separator and label.casefold() in {'yes','no'} and (not direction or label.casefold()==direction.casefold()):
            selection = title
            direction = direction or label.title()
        return f'{direction or "Side unavailable"} · {selection}'
    if row['provider'] == 'Polymarket' and direction:
        return f'{direction} · {selection}'
    if row['provider'] in {'FanDuel','DraftKings','BetMGM'} and direction in {'Yes','No'} and not selection.endswith(f' · {direction}'):
        return f'{direction} · {selection}'
    return selection


def rows(records):
    data=[];tooltips=[]
    for row in records:
        criteria=row['criteria']
        band = row.get('prior_band')
        minimum=row.get('raw_probability',min((v['probability'] for v in row['estimates']),default=row['probability']))
        adjusted=minimum!=row['probability'] and bool(row.get('probability_policy'))
        splits=row.get('injury_history')
        summary=history_text(splits[0],compact=True) if splits else 'Insufficient history' if splits==[] else '—'
        data.append({**{key:row[key] for key in ('id','matchup','provider','category','market','method','probability','implied','odds')},
            'provider':row['provider']+(' · Summary' if row.get('channel')=='Market Summary' else ''),
            'minimum':minimum,'impact':' · '.join(filter(None,[row.get('role_context'),impact_text(row.get('injury_impact'))])) or '—',
            'splits':summary,'comparison': '\n'.join(history_text(split) for split in splits or []),
            'selection':selection_label(row),'open':f'[Open game]({row["href"]})','edge':100*row['edge'],
            'history':(f"{band['per_game']:.1%} · {band['games']} game{'s' if band['games'] != 1 else ''}"
                       if band else '—'),
            'start':format_eastern(row['start']),'quote_time':format_eastern(row['quote_time']) if row['quote_time'] else 'Unavailable',
            'saved_at':format_eastern(row['saved_at']),
            'weighting':row.get('weighting','Earlier weighting; rerun Quick Filtering'),
            'criteria':f"Probability > {100*criteria['probability']:g}%; edge > {100*criteria['edge']:g} pp"})
        tooltips.append({'method':dict(type='text',value='\n'.join(
            f"{value['method']}: {100*value['probability']:.2f}% / {100*value['edge']:+.2f} pp" for value in row['estimates']))})
        if row.get('injury_impact') or row.get('role_context'):
            context=row.get('injury_impact') or {}
            tooltips[-1]['impact']=dict(type='text',value='\n'.join([data[-1]['impact'],*effect_details(context)]))
        if band:
            tooltips[-1]['history'] = dict(type='text', value=prior_band_text(band))
        if adjusted and row.get('calibration'):
            fit = row['calibration']
            data[-1]['method'] = 'Calibrated · ' + row['method']
            explanation = (f"Lowest forecast {minimum:.2%} adjusted to {row['probability']:.2%} using "
                           f"{fit['games']} previous games. Both Brier score and log loss improved "
                           f"across {fit['checked']} later games within that history. "
                           "Method estimates and historical bands use the original forecasts.")
            tooltips[-1]['method']['value'] += '\n'+explanation
            tooltips[-1]['probability']=dict(type='text',value=explanation)
        elif adjusted:
            data[-1]['method'] = 'Midpoint · ' + row['method']
            explanation=f"Midpoint of model minimum {minimum:.2%} and market implied {row['implied']:.2%} → {row['probability']:.2%}"
            tooltips[-1]['method']['value'] += '\n'+explanation
            tooltips[-1]['probability']=dict(type='text',value=explanation)
        else:
            tooltips[-1]['probability']=dict(type='text',value='Lowest forecast used directly.')
        tooltips[-1]['minimum']=tooltips[-1]['method']
    return data,tooltips


def register(app,service):
    app.clientside_callback("""function(cell, data, visible) {
        if (!cell || !data || (visible && !visible.includes(cell.row_id))) return '';
        const row = data.find(r => r.id === cell.row_id);
        if (!row) return '';
        return row.selection + ' · ' + row.matchup + '\\n' +
            (row.comparison || (row.splits === '—' ? 'No comparable absence recorded for this selection.' :
                'No eligible games on both sides of this comparison.'));
    }""",Output('filtered-injury-history','children'),Input('filtered-results-table','active_cell'),
        Input('filtered-results-table','data'),Input('filtered-results-table','derived_viewport_row_ids'))
    register_visibility(app,filtered_visibility,Output('filtered-results-page','style'),Output('filtered-results-page-link','href'),
        Output('filtered-results-page-link','className'),Output('filtered-results-clock','disabled'))

    @scoped_callback(app,'filtered-results',Output('filtered-results-table','data'),Output('filtered-results-table','tooltip_data'),
        Output('filtered-results-status','children'),Input('workspace-page','value'),Input('sport','value'),
        Input('filtered-results-scope','value'),Input('filtered-results-refresh','n_clicks'),Input('filtered-results-clock','n_intervals'),
        Input('filtered-results-strict','value'))
    def show_filtered_results(page,sport,scope,refresh,tick,strict=None):
        if page!='filtered-results' or sport not in SPORTS:raise PreventUpdate
        try:
            records=service.upcoming(sport,scope)
            saved_count = len(records)
            defaults = {row['criteria']['probability'] for row in records}
            if 'strict' in (strict or []):
                thresholds = dict(probability=.8, edge=.01)
                records = [row for row in records if criteria_match(row['probability'],row['edge'],thresholds)]
            if 'injuries' in (strict or []):
                records = [row for row in records if row.get('injury_impact')]
            qualifying_count = len(records)
            if 'one' in (strict or []):
                # upcoming() returns probability first, with edge breaking ties.
                best = {}
                for row in records:
                    best.setdefault((row['provider'],row['game_id']), row)
                records = list(best.values())
            if hasattr(service,'history_path'):
                injury_history.attach(records, service.history_path)
            data,tooltips=rows(records)
        except (OSError,ValueError,sqlite3.Error):
            return no_update,no_update,'Saved results could not be read. Refresh to retry.'
        status=(f'{len(data):,} qualifying selections from upcoming {sport} games.' if data else
                f'No saved qualifying selections for upcoming {sport} games. Run Quick Filtering in a game’s Mispricing Filter to add results.')
        if saved_count and 'injuries' in (strict or []):
            status = f'{qualifying_count:,} of {saved_count:,} saved selections have injury context'
            status += ' and exceed 80% probability and 1 pp edge.' if 'strict' in strict else '.'
        elif saved_count and 'strict' in (strict or []):
            status = f'{qualifying_count:,} of {saved_count:,} saved selections exceed 80% probability and 1 pp edge.'
        elif len(defaults) > 1:
            levels = ', '.join(f'{value*100:g}%' for value in sorted(defaults))
            status += f' These scans used different probability thresholds ({levels}).'
        if 'one' in (strict or []) and saved_count:
            status += f' Showing {len(data):,} of {qualifying_count:,} lines, one per game and source.'
        if sport == 'NBA' and any(row.get('probability_policy') == nba_quick_probability.POLICY for row in records):
            status += ' Earlier midpoint results are included. Rerun Quick Filtering to use forecast probabilities.'
        return data,tooltips,status

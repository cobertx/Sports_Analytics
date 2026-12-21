"""Sport-scoped saved Quick Filtering selections, sorted by probability then edge."""
from app.components.presentation import table_cell, table_header
import sqlite3
from app.shell.navigation import scoped_callback,register_visibility,filtered_visibility

from dash import Input,Output,dash_table,dcc,html,no_update
from dash.exceptions import PreventUpdate

from sports_analytics.display_time import format_eastern
from sports_analytics.filtered_results import SPORTS
from app.sections.markets.market_view import criteria_match
from app.sections.markets.mispricing import prior_band_text


def layout():
    columns = [('open','Game markets'),('matchup','Game'),('selection','Selection'),
        ('probability','Calculated probability'),('edge','Edge (pp)'),('history','Prior hit rate'),('criteria','Saved scan defaults'),
        ('provider','Source'),('odds','Market odds'),('implied','Market implied'),('start','Scheduled start'),
        ('category','Category'),('market','Market'),('method','Methods'),('weighting','Weighting'),
        ('quote_time','Quote snapshot'),('saved_at','Filtered at')]
    return html.Section([
        html.Div(
            html.Div([
                html.Div('MARKET DATA',className='eyebrow accent'),
                html.H2('Filtered Results',id='filtered-results-title'),
                html.P('Qualifying selections saved by Quick Filtering across upcoming games. '
                       'Sorted by calculated probability, then edge, highest first.'),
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
                    dict(label=' Highest probability per game and source', value='one')],
                    value=[], labelStyle={'display':'block'}, persistence=True, persistence_type='session'),
            ],className='market-controls'),
            html.P(id='filtered-results-status',className='load-status',role='status'),
            html.P('Results retain the quotes, criteria and methods used when filtering. '
                   'The latest-run view shows current-season weighting only. Earlier estimates remain labeled in All saved runs; rerun Quick Filtering to update them. '
                   'NBA FanDuel rows marked Adjusted use a price-adjusted estimate. Hover over Methods for raw values. '
                   'NBA FanDuel prior hit rates use earlier games in the same probability range. Hover for details. '
                   'Games disappear from this view at their scheduled start. Opening this page reads local results only.',className='ppp-comparison-note'),
            html.Div(
                dash_table.DataTable(id='filtered-results-table',data=[],columns=[dict(id=key,name=label,
                    **({'presentation':'markdown'} if key=='open' else {'type':'numeric','format':{'specifier':'.2%'}}
                       if key in {'probability','implied'} else {'type':'numeric','format':{'specifier':'+.2f'}}
                       if key=='edge' else {'type':'numeric','format':{'specifier':'+.0f'}} if key=='odds' else {})) for key,label in columns],
                    markdown_options={'link_target':'_self'},cell_selectable=False,page_size=25,filter_action='native',
                    sort_action='native',sort_mode='multi',sort_by=[dict(column_id='probability',direction='desc'),dict(column_id='edge',direction='desc')],
                    tooltip_duration=None,
                    style_cell=table_cell(minWidth='110px', maxWidth='290px', whiteSpace='normal', height='auto'),style_header=table_header()),
                className='filtered-results-table-region',role='region',tabIndex=0,
                **{'aria-label':'Filtered results table'},
            ),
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
    if row['provider'] in {'FanDuel','DraftKings'} and direction in {'Yes','No'} and not selection.endswith(f' · {direction}'):
        return f'{direction} · {selection}'
    return selection


def rows(records):
    data=[];tooltips=[]
    for row in records:
        criteria=row['criteria']
        band = row.get('prior_band')
        data.append({**{key:row[key] for key in ('id','matchup','provider','category','market','method','probability','implied','odds')},
            'selection':selection_label(row),'open':f'[Open game]({row["href"]})','edge':100*row['edge'],
            'history':(f"{band['per_game']:.1%} · {band['games']} game{'s' if band['games'] != 1 else ''}"
                       if band else '—'),
            'start':format_eastern(row['start']),'quote_time':format_eastern(row['quote_time']) if row['quote_time'] else 'Unavailable',
            'saved_at':format_eastern(row['saved_at']),
            'weighting':row.get('weighting','Earlier weighting; rerun Quick Filtering'),
            'criteria':f"Probability > {100*criteria['probability']:g}%; edge > {100*criteria['edge']:g} pp"})
        tooltips.append({'method':dict(type='text',value='\n'.join(
            f"{value['method']}: {100*value['probability']:.2f}% / {100*value['edge']:+.2f} pp" for value in row['estimates']))})
        if band:
            tooltips[-1]['history'] = dict(type='text', value=prior_band_text(band))
        if row['sport'] == 'NBA' and row['provider'] == 'FanDuel':
            adjusted = row.get('probability_policy')
            data[-1]['method'] = ('Adjusted · ' if adjusted else 'Original · ') + row['method']
            if adjusted:
                tooltips[-1]['method']['value'] += (
                    f"\nModel minimum {row['raw_probability']:.2%} · filter {row['probability']:.2%}")
    return data,tooltips


def register(app,service):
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
            qualifying_count = len(records)
            if 'one' in (strict or []):
                # upcoming() returns probability first, with edge breaking ties.
                best = {}
                for row in records:
                    best.setdefault((row['provider'],row['game_id']), row)
                records = list(best.values())
            data,tooltips=rows(records)
        except (OSError,ValueError,sqlite3.Error):
            return no_update,no_update,'Saved results could not be read. Refresh to retry.'
        status=(f'{len(data):,} qualifying selections from upcoming {sport} games.' if data else
                f'No saved qualifying selections for upcoming {sport} games. Run Quick Filtering in a game’s Mispricing Filter to add results.')
        if saved_count and 'strict' in (strict or []):
            status = f'{qualifying_count:,} of {saved_count:,} saved selections exceed 80% probability and 1 pp edge.'
        elif len(defaults) > 1:
            levels = ', '.join(f'{value*100:g}%' for value in sorted(defaults))
            status += f' These scans used different probability thresholds ({levels}).'
        if 'one' in (strict or []) and saved_count:
            status += f' Showing {len(data):,} of {qualifying_count:,} lines, one per game and source.'
        if sport == 'NBA' and any(row['provider']=='FanDuel' and not row.get('probability_policy')
                                  for row in records):
            status += ' Original FanDuel estimates are included. Rerun Quick Filtering for the current adjustment.'
        return data,tooltips,status

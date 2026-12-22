"""Saved sport markets, presented as category tabs and player odds ladders."""

from collections import OrderedDict
from app.shell.loading import indicator
from datetime import date, datetime, timedelta, timezone
from hashlib import sha256
import math
from app.paths import APP_DIRECTORY
from urllib.parse import quote

from dash import dcc, html
from app.components.presentation import (PALETTE, PROBABILITY_FILLS, SPORTSBOOK_PROBABILITY_COLOR, TEMPLATE,
                                         probability_comparison_layout, signed_state)

from models.Game_Outcome.PPP.PPP import PPPError, implied_probability
from sports_analytics.display_time import eastern_datetime, format_eastern
from sports_analytics.nfl_markets import NFL_TEAM_CODES, SPORTSBOOK_NAMES
from sports_analytics.nba_markets import NBA_TEAM_CODES
from sports_analytics.parlay import quote_key
from sports_analytics.historical_links import history_href
from app.sections.markets.prompt_history import button as history_button
from app.sections.market_structure.market_structure_link import line_actions
from app.sections.markets import prop_probability
from app.sections.information.availability_view import panel as availability_panel
from app.sections.markets.lazy_markets import markets as lazy_markets

COMPARISON_TEMPLATE = TEMPLATE.to_plotly_json()

NFL_LOGO_DIRECTORY = APP_DIRECTORY / "images" / "NFL" / "Team Logos"
NFL_LOGO_FILES = {path.stem.casefold(): path.name for path in NFL_LOGO_DIRECTORY.glob("*.png")}
NBA_LOGO_DIRECTORY = APP_DIRECTORY / "images" / "NBA" / "Team Logos"
NBA_LOGO_FILES = {path.stem.casefold(): path.name for path in NBA_LOGO_DIRECTORY.glob("*.png")}
if "los angeles clippers" in NBA_LOGO_FILES:
    NBA_LOGO_FILES["la clippers"] = NBA_LOGO_FILES["los angeles clippers"]
NCAAF_LOGO_DIRECTORY = APP_DIRECTORY / "images" / "NCAAF" / "Team Logos"
NCAAF_LOGO_FILES = {path.stem.casefold(): path.name for path in NCAAF_LOGO_DIRECTORY.glob("*.png")}


CATEGORIES = [("Game", "Game Lines"), ("Passing", "Passing Props"), ("Receiving", "Receiving Props"),
              ("Rushing", "Rushing Props"), ("Touchdowns", "TD Scorer Props")]
MARKET_NAMES = {
    "player_points_alternate": ("Alt Points", "Points"),
    "player_rebounds_alternate": ("Alt Rebounds", "Rebounds"),
    "player_assists_alternate": ("Alt Assists", "Assists"),
    "player_threes_alternate": ("Alt Threes", "Threes"),
    "player_blocks_alternate": ("Alt Blocks", "Blocks"),
    "player_steals_alternate": ("Alt Steals", "Steals"),
    "player_turnovers_alternate": ("Alt Turnovers", "Turnovers"),
    "player_points_assists_alternate": ("Alt Points + Assists", "Points + Assists"),
    "player_points_rebounds_alternate": ("Alt Points + Rebounds", "Points + Rebounds"),
    "player_rebounds_assists_alternate": ("Alt Rebounds + Assists", "Rebounds + Assists"),
    "player_points_rebounds_assists_alternate": ("Alt Points + Rebounds + Assists", "Points + Rebounds + Assists"),
    "player_pass_yds_alternate": ("Alt Passing Yds", "Passing Yards"),
    "player_pass_tds_alternate": ("Alt Passing TDs", "Passing TDs"),
    "player_pass_attempts_alternate": ("Alt Pass Attempts", "Pass Attempts"),
    "player_pass_completions_alternate": ("Alt Completions", "Completions"),
    "player_pass_interceptions_alternate": ("Alt Interceptions", "Interceptions"),
    "player_rush_yds_alternate": ("Alt Rushing Yds", "Rushing Yards"),
    "player_rush_attempts_alternate": ("Alt Rush Attempts", "Rush Attempts"),
    "player_rush_tds_alternate": ("Alt Rushing TDs", "Rushing TDs"),
    "player_reception_yds_alternate": ("Alt Receiving Yds", "Receiving Yards"),
    "player_receptions_alternate": ("Alt Receptions", "Receptions"),
    "player_reception_tds_alternate": ("Alt Receiving TDs", "Receiving TDs"),
    "player_tds": ("Total Touchdowns", "TDs"),
}
NBA_COMBO_ORDER = {key: index for index, key in enumerate((
    "player_points_rebounds", "player_points_assists", "player_rebounds_assists", "player_points_rebounds_assists",
))}


def market_provider_heading(provider, href, *, link_id=None, class_name=""):
    icons = {"DraftKings": "png", "FanDuel": "ico", "Kalshi": "ico", "Polymarket": "ico"}
    link = html.A(f"Open {provider} ↗", href=href, target="_blank", rel="noopener noreferrer",
                  className="market-link")
    if link_id is not None:
        link.id = link_id
    return html.Div([
        html.Div([
            *([html.Img(src=f"/assets/providers/{provider.lower()}.{icons[provider]}", alt="", width=28, height=28)]
              if provider in icons else []),
            html.H2(f"{provider} Market"),
        ], className="market-provider-brand"),
        link,
    ], className=f"panel market-provider-heading {class_name}".rstrip())


def latest_pull_text(snapshot):
    if not snapshot:
        return "Latest data: Not pulled yet"
    return "Latest data: " + format_eastern(snapshot["pulled_at"])


def recent_market_data(snapshot, now=None):
    if not snapshot:
        return False
    try:
        age = eastern_datetime(now or datetime.now(timezone.utc)) - eastern_datetime(snapshot["pulled_at"])
        return timedelta(0) <= age < timedelta(hours=24)
    except (KeyError, TypeError, ValueError, AttributeError, OverflowError):
        return False


def latest_pull_status(snapshot, now=None):
    recent = recent_market_data(snapshot, now)
    return html.Span([
        html.Span("Latest data:", className="latest-pull-label"),
        html.Strong(format_eastern(snapshot["pulled_at"]) if snapshot else "Not pulled yet", className="latest-pull-timestamp"),
    ], className="market-data-recent" if recent else "market-data-old",
        title="Market data pulled within the last 24 hours" if recent else
              "Market data is at least 24 hours old" if snapshot else "No saved market data")


def logo_badge(name, abbreviation, sport="NFL"):
    files = {"NBA": NBA_LOGO_FILES, "NFL": NFL_LOGO_FILES, "NCAAF": NCAAF_LOGO_FILES}.get(sport, {})
    filename = files.get(name.casefold())
    url = f"/images/{sport.lower()}/team-logos/" + quote(filename) if filename else None
    return html.Span(html.Img(src=url, alt=name + " logo", className="team-logo")
                     if url else abbreviation, className="team-badge team-badge-logo" if url else "team-badge")


def market_section_id(snapshot,market_key,player):
    identity='\0'.join(str(value) for value in [snapshot.get('bookmaker','fanduel'),snapshot.get('sport','NFL'),snapshot.get('game_id',snapshot.get('event_id','')),
                        snapshot.get('pulled_at',''),market_key,player])
    return 'market-section-'+sha256(identity.encode()).hexdigest()[:24]


def game_header(game, snapshot=None, sport="NFL", provider="FanDuel"):
    if not game and snapshot:
        game = snapshot.get("game") or {"start": snapshot["commence_time"],
            "away": {"name": snapshot["away_team"], "abbreviation": snapshot.get("away_abbreviation", "AWAY")},
            "home": {"name": snapshot["home_team"], "abbreviation": snapshot.get("home_abbreviation", "HOME")}}
    if not game:
        return html.H2("Saved game markets")
    def team(side):
        item = game[side]
        return html.Div([logo_badge(item["name"], item["abbreviation"], sport), html.Strong(item["abbreviation"]),
                         html.Small(html.A(item["name"], href=history_href(sport, "team", item["name"], snapshot=snapshot or {"game": game}),
                                           className="market-history-link", title=f"View {item['name']} historical team statistics"))], className="matchup-team")
    return html.Div([team("away"), html.Div([html.Strong(format_eastern(game["start"]) if not game.get("time_tbd") else
                                                       format_eastern(game["start"])[:10] + " EDT"),
                                           html.Span("Time TBD") if game.get("time_tbd") else None,
                                           html.Small(f"{sport} · {provider}")], className="matchup-start"),
                     team("home")], className="matchup-banner")


def selection_text(row):
    subject, selection, line = row["subject"], row["selection"], row["line"]
    key = row["market_key"]
    if row.get('market')=='Moneyline':
        return selection+' moneyline'
    if key in MARKET_NAMES:
        unit = MARKET_NAMES[key][1]
        if line is not None and selection == "Over" and line >= 0 and line % 1 == .5:
            return f"{subject} {math.floor(line) + 1}+ {unit}"
        if line is not None:
            return f"{subject} {selection} {line:g} {unit}"
        return f"{subject} {selection} {unit}"
    if key == "alternate_spreads":
        return f"{subject} {line:+g}" if line is not None else subject
    if key == "alternate_totals":
        return f"{selection} {line:g} Points" if line is not None else selection
    if key == "team_totals":
        return f"{subject} {selection} {line:g} Points" if line is not None else f"{subject} {selection}"
    suffix = {"player_anytime_td": "Anytime TD", "player_1st_td": "First TD", "player_last_td": "Last TD"}.get(key, "")
    return f"{subject} · {suffix}" + (" · No" if selection == "No" else "")


def _market_probability(row, forecast):
    if forecast is not None and hasattr(forecast, "selection"):
        return forecast.selection(row)
    if forecast is None or row["line"] is None:
        return None
    if row["market_key"] == "alternate_totals":
        return forecast.total(row["line"], row["selection"])
    if row["market_key"] == "alternate_spreads":
        team = forecast.diagnostics.get('team_aliases',{}).get(row['subject']) or {**NFL_TEAM_CODES, **NBA_TEAM_CODES}.get(row["subject"])
        return forecast.spread(team, row["line"])
    if row["market_key"] == "team_totals":
        team = forecast.diagnostics.get('team_aliases',{}).get(row['subject']) or {**NFL_TEAM_CODES, **NBA_TEAM_CODES}.get(row['subject']) or row['subject']
        return forecast.team_total(team, row['line'], row['selection'])
    return None


def probability_text(value):
    return f"{100 * value:.2f}%" if value is not None else "—"


def criteria_match(probability, edge, criteria):
    if probability is None or edge is None or not isinstance(criteria, dict):
        return False
    thresholds = (criteria.get("probability"), criteria.get("edge"))
    if not all(isinstance(value, (int, float)) and math.isfinite(value) for value in thresholds):
        return False
    # Avoid treating floating-point subtraction at an exact threshold as higher.
    return all(value > threshold and not math.isclose(value, threshold, rel_tol=0, abs_tol=1e-12)
               for value, threshold in zip((probability, edge), thresholds))


def _line_values(row, forecast):
    try:
        implied = implied_probability(row["odds"])
    except PPPError:
        implied = None
    try:
        estimate = _market_probability(row, forecast)
    except ValueError:
        estimate = None
    probability = estimate.probability if estimate else None
    edge = probability - implied if probability is not None and implied is not None else None
    return implied, estimate, edge


def player_probability_chart(snapshot, key, forecasts, *, waiting=False):
    provider = SPORTSBOOK_NAMES.get(str(snapshot.get('bookmaker', '')).casefold(), 'FanDuel')
    quotes = []
    for row in snapshot['rows']:
        line = prop_probability.sportsbook_line(row)
        if not prop_probability.matching_side(key, line):
            continue
        market = MARKET_NAMES.get(row['market_key'], (row['market'],))[-1]
        outcome = dict(key=line, group=f"{row['subject']} · {market}")
        for method, forecast in forecasts.items():
            implied, estimate, _ = _line_values(row, forecast)
            quotes.append(dict(comparison=outcome, provider=provider, method=method, implied=implied,
                               odds=row['odds'], probability=estimate.probability if estimate else None))
    return prop_probability.chart(key, quotes, waiting=waiting, fits=forecasts, ladder_provider=provider)


def _comparison_figure(snapshot, forecast, market_key, group, method="PPP", criteria=None, curve=None):
    spreads = market_key == "alternate_spreads"
    selected = sorted([row for row in snapshot["rows"] if row["market_key"] == market_key and row["line"] is not None
                       and (row["subject"] if spreads else row["selection"]) == group], key=lambda row: row["line"])
    if not selected and curve is None:
        return None
    lines = [row["line"] for row in selected]
    city = group.rsplit(" ", 1)[0] if spreads else group
    labels = [f"{city} {'-' if line < 0 else '+'} {abs(line):g}" if spreads else f"{group} {line:g}" for line in lines]
    labels = [f"{city} moneyline" if row.get('market')=='Moneyline' else label
              for row,label in zip(selected,labels)]
    values = [_line_values(row, forecast) for row in selected]
    model_probabilities = [estimate.probability if estimate else None for _, estimate, _ in values]
    market_probabilities = [implied for implied, _, _ in values]
    traces = []
    if forecast and selected:
        traces.append(dict(type="scatter", x=lines, y=model_probabilities, name=f"{method} probability", mode="lines+markers",
                           line={"color": PALETTE['accent'], "width": 2.5}, marker={"size": 4},
                           fill="tozeroy", fillcolor=PROBABILITY_FILLS['forecast'], connectgaps=False,
                           customdata=labels,
                           hovertemplate=f"%{{customdata}}<br>{method} %{{y:.2%}}<extra>%{{fullData.name}}</extra>"))
    if selected:
        traces.append(dict(type="scatter", x=lines, y=market_probabilities, name="Market implied probability",
                           mode="markers" if curve else "lines+markers",
                           line={"color": SPORTSBOOK_PROBABILITY_COLOR, "width": 2.5}, marker={"symbol": "diamond", "size": 5},
                           fill="tozeroy", fillcolor=PROBABILITY_FILLS['sportsbook'], connectgaps=False,
                           customdata=[[label, f"{row['odds']:+g}" if row["odds"] is not None else "Unreported"]
                                       for label, row in zip(labels, selected)],
                           hovertemplate="%{customdata[0]}<br>Market %{y:.2%}<br>Odds %{customdata[1]}<extra>%{fullData.name}</extra>"))
    matches = [criteria_match(probability, edge, criteria)
               for probability, (_, _, edge) in zip(model_probabilities, values)]
    if any(matches):
        # Keep nonmatches as gaps: a gold line must never bridge unqualified quotes.
        traces.append(dict(
            type="scatter", x=lines, y=[p if match else None for p, match in zip(model_probabilities, matches)],
            name="Meets criteria", mode="lines+markers", connectgaps=False,
            line={"color": PALETTE['warning'], "width": 4},
            marker={"color": PALETTE['warning'], "size": 9, "symbol": "circle", "line": {"color": PALETTE['panel'], "width": 1}},
            fill="tozeroy", fillcolor=PROBABILITY_FILLS['edge'],
            customdata=[[label, probability_text(implied), f"{edge*100:+.2f} pp" if edge is not None else "—"]
                        for label, (implied, _, edge) in zip(labels, values)],
            hovertemplate=(f"%{{customdata[0]}}<br>{method} %{{y:.2%}}<br>Market %{{customdata[1]}}"
                           "<br>Edge %{customdata[2]}<extra>Meets criteria</extra>")))
    if curve:
        traces.append(dict(type="scatter", x=curve[0], y=curve[1], name=f'{method} calculated distribution',
                           mode='lines', line=dict(color=PALETTE['accent'], width=2.5, shape='hvh'),
                           hovertemplate='%{x:g}<br>%{y:.2%}<extra>%{fullData.name}</extra>'))
    # Dash accepts a figure specification directly. All axes and trace types
    # are known here, so each update can reuse the same template data.
    layout = probability_comparison_layout("Team handicap" if spreads else "Game total line (points)",
        template=COMPARISON_TEMPLATE, height=420, margin={"l": 55, "r": 20, "t": 65, "b": 115},
        legend={"orientation": "h", "y": 1.18, "font": {"size": 11}})
    ticks = list(range(0, len(lines), max(1, math.ceil(len(lines) / 6))))
    if ticks and ticks[-1] != len(lines) - 1:
        ticks.append(len(lines) - 1)
    if not curve:
        layout["xaxis"].update(tickmode="array", tickvals=[lines[index] for index in ticks],
                               ticktext=[labels[index] for index in ticks], tickangle=-35)
    annotation = None
    if not forecast:
        annotation = f"{method} estimate unavailable; market probabilities shown"
    elif not any(value is not None for value in market_probabilities):
        annotation = "No comparable market prices for this side"
    if annotation:
        layout["annotations"] = [dict(text=annotation, x=.5, y=1.02, xref="paper", yref="paper", showarrow=False)]
    return dict(data=traces, layout=layout)


def ppp_comparison(snapshot, forecast=None, error=None, method="PPP", criteria=None):
    from app.sections.markets import game_distribution
    details = forecast.diagnostics if forecast else {}
    if forecast:
        last_date = date.fromisoformat(details["last_game_date"]).strftime("%m/%d/%Y") if details.get("last_game_date") else "—"
        status = (f"{method} forecast: {forecast.away_team} {forecast.away_mean:.1f} · {forecast.home_team} {forecast.home_mean:.1f} · "
                  f"Total {forecast.total_mean:.1f} · Home margin {forecast.margin_mean:+.1f}. "
                  f"{details.get('training_games', '—')} training games; {details.get('validation_games', '—')} held-out games. "
                  f"As of {format_eastern(details.get('as_of') or snapshot.get('pulled_at'))}. Last training game {last_date}.")
        if details.get("snapshot_after_kickoff"):
            status += " Pregame estimate; this market snapshot was captured after kickoff."
        if details.get("source_notices"):
            status += " " + " ".join(details["source_notices"])
    else:
        status = error or f"{method} estimate unavailable."
    methodology = ("The EPA model uses the PDF's fitted scoring bridge and normal score-error baseline; key-number probabilities are approximate. "
                   "The base model has no drive-state simulator or weather adjustment.") if method == "EPA" else (
                   "The PPP model uses the PDF's normal baseline with historical forecast errors; key-number probabilities are approximate. The base model has no weather adjustment.")
    if snapshot.get("sport") == "NBA":
        methodology = ("NBA EPA uses reconciled events, pre-action EPV and signed possession residual ratings with chronological normal score-error calibration. "
                       "This is an event-based research baseline; tracking, projected lineups and an explicit overtime simulator are not modeled.") if method == "EPA" else (
                       "NBA PPP uses estimated possessions, opponent-adjusted efficiency and chronological score-error calibration. Overtime is included. Availability adjustments are shown separately when supported.")
    if method == "ELO":
        methodology = ("ELO uses sequential neutral ratings, opponent-adjusted ridge power margins and a separate positive offense/defense "
                       "scoring/pace model for totals. Elo calibration and the margin blend are fitted on chronological forecast records. "
                       "This is a normal research baseline; weather and explicit drive/possession/overtime simulation are not modeled. Availability adjustments are shown separately when supported.")
    if method == "PACE":
        methodology = ("PACE fits shared regulation possessions and opponent-adjusted scoring rates, then simulates both teams’ "
                       "integer scores together with overtime. Availability adjustments are shown separately when supported.")
        if forecast:
            pace = forecast.diagnostics.get("projected_possessions")
            if pace is not None:
                status += f" Projected regulation pace {pace:.1f} possessions per team."
    if method == "AODE":
        methodology = ("AODE fits each team’s offensive strength and defensive suppression jointly, then uses "
                       "shared pace and correlated scoring rates to simulate full-game scores including overtime.")
    if method == "FF":
        methodology = ("Four Factors reconstructs scoring efficiency from opponent-adjusted shooting, turnovers, "
                       "offensive rebounds and free throws. It simulates shared pace, paired factor errors and overtime.")
    if snapshot.get("sport") == "NCAAF":
        methodology = (f"NCAAF {method} uses selected-school CFBD CSV history and college-only chronological score-error calibration. "
                       "PPP models total scoring per play; EPA uses signed provider PPA with a fitted scoring bridge; ELO combines ratings/power with scoring. "
                       "This scoped cohort is not a full FBS conference model; roster and explicit overtime adjustments are not connected.")
    children = [html.Div(status, className="load-status ppp-status", role="status"), availability_panel(forecast),
                html.P(f"Market probabilities include the bookmaker margin. {method} probabilities and fair odds exclude pushes; hover a model value to see its win, loss and push probabilities. "
                       + methodology,
                       className="ppp-comparison-note")]
    charts = []
    try:
        distributions,_=game_distribution.distributions(forecast,snapshot,method) if forecast else ({},[])
    except (AttributeError,ValueError,TypeError,OverflowError):
        distributions={}
    for key, group, title in [
            ("alternate_spreads", snapshot["home_team"], "Spread probabilities by handicap"),
            ("alternate_spreads", snapshot["away_team"], "Spread probabilities by handicap"),
            ("alternate_totals", "Over", "Total points probabilities by line"),
            ("alternate_totals", "Under", "Total points probabilities by line")]:
        curve=game_distribution.curve(distributions,key,'gt' if group=='Over' else 'lt',home=group==snapshot['home_team'])
        figure = _comparison_figure(snapshot, forecast, key, group, method, criteria, curve)
        if figure:
            charts.append(html.Section([html.Div(html.H2(f"{title} · {group}"), className="panel-heading"),
                                        dcc.Graph(figure=figure, config={"displaylogo": False})], className="panel ppp-chart",
                                       role='group', **{'aria-label':f'{title} · {group} probability comparison'}))
    children.append(html.Div(charts, className="ppp-comparison-grid"))
    children.append(html.P("The calculated curves show cover and total probabilities across outcomes. Market points are from the selected "
                           "snapshot and include bookmaker margin. Forecasts at whole-point quotes exclude pushes.", className="ppp-comparison-note"))
    if criteria:
        children.append(html.P("Gold segments and markers meet both applied criteria using the selected forecast method.",
                               className="ppp-comparison-note"))
    if not charts:children.append(html.P('No comparable spread or total quotes are available.',className='chart-note'))
    return html.Section([html.H2('Game outcome distributions'),*children],
                        className="ppp-comparison"+(" market-quotes-only" if not forecast else ""))


def market_sections(snapshot, category, forecast=None, model_error=None, criteria=None, method="PPP", *,
                    loading=False,lazy=True,prop_context=None):
    player_method = method in {"WHP", "UO", "OAM", "PGE", "PTR", "ILA"}
    sport = snapshot.get("sport", "NFL")
    provider = SPORTSBOOK_NAMES.get(snapshot.get("bookmaker"), "FanDuel")
    group_combos = sport == "NBA" and category == "Combos"
    groups = OrderedDict()
    row_indices = {id(row):index for index,row in enumerate(snapshot['rows'])}
    for row in snapshot["rows"]:
        if row["group"] != category:
            continue
        player = row["subject"] if row["market_key"].startswith("player_") else ""
        # A two-way moneyline is priced as a zero spread but gets its own table.
        key = "moneyline" if row.get("market")=="Moneyline" else row["market_key"]
        groups.setdefault((key, player), []).append(row)
    sections = []
    view=lazy_markets.view() if lazy else None
    prop_view = prop_panel = None
    if any(player and any(prop_probability.sportsbook_line(row) for row in rows) for (_, player), rows in groups.items()):
        if prop_context:
            prop_view='market'
        else:
            prop_view, prop_panel = prop_probability.mount(
                lambda selected, _: player_probability_chart(snapshot, selected, {method: forecast}, waiting=loading))
    prop_action_context={'context':prop_context} if prop_context else {}
    evaluated = 0
    matched_counts = {"moneyline": 0, "alternate_spreads": 0, "alternate_totals": 0}
    combo_sections = {}
    def combo_order(group):
        market, player = group
        combo = market.removesuffix('_alternate')
        return NBA_COMBO_ORDER.get(combo, len(NBA_COMBO_ORDER)), combo, player.casefold()

    ordered_groups = sorted(groups, key=combo_order) if group_combos else groups
    for index, (key, player) in enumerate(ordered_groups):
        rows = groups[key, player]
        rows = sorted(rows, key=lambda row: (row["subject"].casefold() if not player else "",
                                            0 if row["selection"] == "Over" else 1,
                                            row["line"] if row["line"] is not None else 0))
        if player:
            # A ladder header opens the first displayed selection. Each row's
            # Historical Data button continues to carry its own exact threshold.
            prompt_link=history_button(snapshot,rows[0],provider)
            link=html.A('Player history',href=getattr(prompt_link,'href',None) or history_href(sport,'player',player,key,snapshot),
                        className='market-history-link',
                        title=f"View {player} history for {selection_text(rows[0])}; use a row's Historical Data button for another line")
            label = MARKET_NAMES.get(key,(rows[0]['market'],''))[0]
            if provider == "DraftKings" and key in MARKET_NAMES:
                label = MARKET_NAMES[key][1]
            title=[player,' ',link] if group_combos else [player,' - ',label,' ',link]
        elif provider == "DraftKings":
            title = {"alternate_spreads":"Spreads", "alternate_totals":"Game totals"}.get(key, rows[0]["market"])
        else:title=rows[0]['market']
        comparison = key in {"alternate_spreads", "alternate_totals"} or (
            key=="moneyline" and rows[0]["market_key"]=="alternate_spreads") or (player_method and key.startswith("player_"))
        values = {id(row): _line_values(row, forecast) for row in rows} if comparison else {}
        matches = {identity: criteria_match(estimate.probability if estimate else None, edge, criteria)
                   for identity, (_, estimate, edge) in values.items()}
        match_count = sum(matches.values())
        group_evaluated = sum(estimate is not None and estimate.probability is not None and edge is not None
                              for _, estimate, edge in values.values())
        no_match = bool(comparison and criteria and group_evaluated and not match_count)
        missing_estimates = comparison and not loading and not any(estimate is not None and estimate.probability is not None
                                                   for _, estimate, _ in values.values())
        unavailable_reason = None
        if missing_estimates:
            unavailable_reason = model_error
            if not unavailable_reason and forecast is not None and hasattr(forecast, 'detail'):
                unavailable_reason = forecast.detail(rows[0])
            unavailable_reason = unavailable_reason or f'{method} needs more complete historical inputs for this market.'
        if comparison:
            evaluated += group_evaluated
            matched_counts[key] = matched_counts.get(key, 0) + match_count
        def outcome(row,comparison=comparison,values=values,matches=matches):
            initials = "".join(part[0] for part in row["subject"].split()[:2])
            price = f"{row['odds']:+g}" if row["odds"] is not None else "—"
            try:
                valid_price = implied_probability(row['odds']) is not None
            except (TypeError,ValueError):
                valid_price = False
            price_button = html.Button(price,id={'type':'parlay-add','key':quote_key(snapshot,row,row_indices[id(row)])},
                n_clicks=0,className='market-price market-price-button',disabled=not valid_price,
                title='Add or remove this saved selection in the parlay slip',
                **{'aria-label':f"Add {selection_text(row)} at {price} to parlay",'aria-pressed':'false'})
            selection = selection_text(row)
            label, action = prop_probability.row_action(selection, prop_probability.sportsbook_line(row), prop_view,
                                                       **prop_action_context)
            actions = line_actions(snapshot, row, provider, grouped=not row['market_key'].startswith('player_'))
            description = html.Div([label, *actions], className='market-selection market-prompt')
            if comparison:
                implied, estimate, edge = values[id(row)]
                detail = (f"Win {probability_text(estimate.win)} · Loss {probability_text(estimate.loss)} · "
                          f"Push {probability_text(estimate.push)}; refunds excluded from fair-price probability") if estimate else model_error or f"{method} unavailable"
                if loading:detail='Calculating the selected forecast in the background.'
                if forecast is not None and hasattr(forecast, "detail"):
                    detail += " " + forecast.detail(row)
                fair = f"{estimate.odds:+.0f}" if estimate and estimate.odds is not None else "—"
                return html.Div([
                    description,
                    price_button,
                    html.Span(probability_text(implied), className="market-probability", title="Raw break-even probability; includes bookmaker margin"),
                    html.Span(probability_text(estimate.probability) if estimate else "—", className="ppp-probability", title=detail),
                    html.Span(fair, className="ppp-fair-odds", title=detail),
                    html.Span(f"{100 * edge:+.2f} pp" if edge is not None else "—", className="market-edge",
                              **{'data-sign': signed_state(edge)},
                              title=f"{method} probability minus market implied probability, in percentage points"),
                ], className="market-outcome market-line-comparison" + (" market-criteria-match" if matches[id(row)] else ""), **action)
            return html.Div([
                html.Span(initials, className="player-marker", **{"aria-hidden": "true"}),
                description,
                price_button,
            ], className="market-outcome", **action)
        def body(count,rows=rows,outcome=outcome):
            return html.Div([outcome(row) for row in rows[:count]],className='market-outcomes')
        prop_key=next((line for row in rows if (line:=prop_probability.sportsbook_line(row)) is not None),None) if player else None
        expanded = index < 2 or (provider == "DraftKings" and category == "Game")
        if provider == "DraftKings":
            count_label = f"{len(rows)} selection" + ("" if len(rows)==1 else "s")
            title = [*(title if isinstance(title, list) else [title]), html.Small(count_label, className="market-selection-count")]
        section = html.Details([
            html.Summary([html.Strong(title),
                          html.Span(f"{match_count} matches", className="criteria-match-count") if match_count else
                          html.Span("no match", className="criteria-no-match-count") if no_match else None,
                          html.Span("⌄", className="market-chevron", **{"aria-hidden": "true"})],
                         **prop_probability.block_action(prop_key,prop_view,**prop_action_context)),
            html.Div([html.Span(label) for label in ["Selection", "Market odds", "Market implied", f"{method} probability", f"{method} fair odds", "Edge"]],
                     className="market-comparison-heading market-line-comparison") if comparison else None,
            html.P('Calculated probability unavailable: '+unavailable_reason, className='mispricing-error', role='status')
                if unavailable_reason else None,
            lazy_markets.panel(view,index,body,len(rows),initial=expanded) if lazy else body(len(rows)),
        ], id=market_section_id(snapshot,key,player),key=f"{snapshot.get('game_id', snapshot.get('event_id', ''))}:{snapshot.get('pulled_at', '')}:{key}:{player}",
           open=expanded, className="sportsbook-market" + (
            " market-criteria-group" if match_count else " market-criteria-no-match" if no_match else ""))
        if group_combos:
            combo = key.removesuffix('_alternate')
            label = MARKET_NAMES.get(combo+'_alternate', (rows[0]['market'],))[-1]
            combo_sections.setdefault(label, []).append(section)
        else:
            sections.append(section)
    sections.extend(html.Section([html.H3(label), *players], className='market-combo-group', key=label)
                    for label, players in combo_sections.items())
    if not loading and (category == "Game" or player_method) and isinstance(criteria, dict) and criteria:
        matched = sum(matched_counts.values())
        description = (f"{matched_counts['moneyline']} moneylines, " if ('moneyline','') in groups else '')
        description += f"{matched_counts['alternate_spreads']} spreads and {matched_counts['alternate_totals']} totals."
        message = (f"{matched} qualifying selections: {description}"
                   if matched else f"No markets match these criteria. {evaluated} game selections evaluated."
                   if evaluated else "Criteria could not be evaluated: model estimates or market prices are unavailable.")
        if player_method:
            message = (f"{matched} qualifying {method} player selections; {evaluated} evaluated." if matched else
                       f"No markets match these criteria. {evaluated} {method} player selections evaluated." if evaluated else
                       "Criteria could not be evaluated: player history or market prices are unavailable.")
        sections.insert(0, html.Div([html.Strong(message),
            html.Span(f" {method} probability > {100*criteria.get('probability',0):g}% and Edge > {100*criteria.get('edge',0):g} pp. Both thresholds must be exceeded.")],
            className="criteria-evaluation" + (" criteria-evaluation-no-match" if evaluated and not matched else ""),
            role="status", **{"aria-live": "polite"}))
    if player_method:
        note = ("ILA conditions NBA minutes, opportunities, and shooting on saved pregame injury reports and lineup scenarios. Prop probabilities are conditional on playing."
                if method == "ILA" else
                "PTR simulates 240-minute team rotations from saved NBA box scores. Prop probabilities are conditional on playing. Hover over a calculated value to see projected minutes and participation."
                if method == "PTR" else
                "PGE forecasts regulation pace from lagged own/opponent volume, then draws shared game scripts and overtime before player participation, allocation and efficiency. Hover for projected game volume, usage-only baseline, opportunities, intervals and EV. Uses saved boxes and available NFL play-by-play; no market lines enter the forecast. NFL TD/order props remain unavailable."
                if method == "PGE" else
                "OAM neutralizes past matchup effects and adjusts opportunity/efficiency using schedule-adjusted, recency-weighted defensive factors with small-sample shrinkage. Hover for neutral and adjusted means, opponent multiplier, uncertainty and EV. The base simulation uses saved box scores; the availability overlay is shown separately. Live tactical, route and tracking feeds are not connected. NFL TD/order props remain unavailable."
                if method == "OAM" else
                "UO simulates historical team volume, player participation/allocation and conversion efficiency jointly. Hover for opportunities, distribution intervals, simulation error and EV. The base simulation uses saved box scores; the availability overlay is shown separately. Tracking, route and red-zone feeds are not connected. NFL TD/order props remain unavailable. Research defaults have not been validated for betting accuracy."
                if method == "UO" else
                "WHP uses saved player appearances, recency weighting and walk-forward predictive dispersion. Hover a model value for sample size, mean, uncertainty and availability. Fair probabilities exclude pushes; market implied probabilities include the bookmaker margin. First/last scorer and props without sufficient history remain unavailable.")
        sections.insert(0, html.P(model_error or
            note + (' NBA forecasts can use the current season and two prior seasons, including returning players’ earlier appearances.'
                    if snapshot.get('sport') == 'NBA' else ''),
            className="ppp-comparison-note"))
        if not loading and forecast is not None:
            sections.insert(0,availability_panel(forecast))
    if loading:
        sections.insert(0,indicator('Quotes are ready. Calculating the selected forecast in the background…'))
    # Quote rows can paint before Plotly constructs the comparison figures.
    if category == "Game" and not loading:
        sections.append(ppp_comparison(snapshot, forecast, model_error, method, criteria))
    if prop_panel is not None:
        sections.append(prop_panel)
    return sections or [html.P("No saved selections in this category.", className="saved-market-empty")]

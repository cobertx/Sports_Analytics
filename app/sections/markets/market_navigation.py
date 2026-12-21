"""Validate browser-session market locations before restoring local routes."""
import re


def market_bookmaker(location_hash):
    """Keep the sportsbook in the URL, independent of the selected sport or game."""
    if re.fullmatch(r'#(?:nba|nfl|ncaaf)-draftkings-(?:market|game-\d+)', location_hash or ''):
        return 'draftkings'
    return 'fanduel'


def market_prefix(sport, bookmaker):
    return sport.lower() + ('-draftkings' if bookmaker=='draftkings' else '')


def remembered_market(saved,sport,location_hash=None,provider='market'):
    if sport not in {'NBA','NFL','NCAAF'} or not isinstance(saved,dict):return None
    if provider=='market' and market_bookmaker(location_hash)=='draftkings':
        provider='draftkings'
    if provider not in {'market','draftkings','kalshi','polymarket'}:return None
    entries=saved.get('entries') if saved.get('v')==2 else None
    entry=entries.get(provider+':'+sport) if isinstance(entries,dict) else saved.get(sport) if provider=='market' else None
    if not isinstance(entry,dict):return None
    route=entry.get('route')
    pattern='#'+sport.lower()+ (r'-game-\d+' if provider=='market' else
        fr'-{provider}-game-\d+' if provider in {'draftkings','polymarket'} else r'-kalshi-game-KX'+sport+r'GAME-[A-Z0-9_.-]{1,190}')
    if not isinstance(route,str) or not re.fullmatch(pattern,route):return None
    if location_hash is not None and route!=location_hash:return None
    return entry


def market_game_id(location_hash):
    match = re.fullmatch(r"#(?:nfl|nba|ncaaf)-(?:draftkings-)?game-(\d+)", location_hash or "")
    return match[1] if match else None

def market_game_sport(location_hash):
    return location_hash[1:].split("-", 1)[0].upper() if market_game_id(location_hash) else None

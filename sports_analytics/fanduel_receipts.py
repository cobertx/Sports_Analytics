"""Local extraction of reviewable drafts from FanDuel My Bets screenshots."""

import base64
from binascii import Error as Base64Error
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from hashlib import sha256
import json
from io import BytesIO
import os
from pathlib import Path
import re
import subprocess
from tempfile import TemporaryDirectory

import numpy as np
from PIL import Image, ImageOps

from sports_analytics import pnl
from sports_analytics.nba_markets import NBA_TEAM_CODES
from sports_analytics.nfl_markets import NFL_TEAM_CODES


MAX_BYTES = 8 * 1024 * 1024
MAX_IMAGES = 5
MAX_TICKETS = 40
MONEY = re.compile(r'(?P<sign>[-−]?)\s*\$\s*(?P<amount>\d[\d,]*\.\s*\d{2})\b')
PRICE = re.compile(r'(?<![\d.])([+\-−]\s*\d{3,5})(?![\d.])')
WAGER = re.compile(r'\btotal\s+(?:wager|charged)\b', re.I)
FOOTER = re.compile(r'\b(?:placed|bet\s*[i1l]d)\s*:', re.I)
TICKET_ID = re.compile(r'\bbet\s*[i1l]d\s*:\s*([a-z\d][a-z\d/_.:-]{5,})', re.I)
RECEIPT_TIMESTAMP = re.compile(
    r'\b(placed|settled)\s*:\s*(\d{1,2})\s*/\s*(\d{1,2})\s*/\s*(\d{2}|\d{4})\b'
    r'(?:\s+(\d{1,2})\s*:\s*(\d{2})\s*([AP])\s*M)?', re.I)
RESULTS = {'cashed out': 'cashed_out', 'won on fanduel': 'won', 'returned': 'lost',
           'lost': 'lost', 'voided': 'void', 'pushed': 'push', 'to win': 'open'}
BOILERPLATE = re.compile(r'fanduel|sportsbook|betslip|my bets|bet protect|profit boost|\bincludes\b|\bprotect\b|'
                         r'^sportsboo\w*|^(?:open|settled|finished)$', re.I)
MARKET_LABEL = re.compile(r'\b(?:parlay|spread|moneyline|total points|alt[ .]|yards|rebounds|assists|division winner)\b', re.I)
OCR_DIGITS = str.maketrans({'o':'0', 's':'5', 'i':'1', 'l':'1'})
BASKETBALL_STATS = {
    'pts':'Points', 'points':'Points', 'reb':'Rebounds', 'rebs':'Rebounds', 'rebounds':'Rebounds',
    'ast':'Assists', 'asts':'Assists', 'assists':'Assists',
}
# These substitutions are specific to complete combo captions. A partial
# caption such as "PTS +" does not identify the other stat.
COMBO_STATS = {**BASKETBALL_STATS, 'fts':'Points', 'ptb':'Points', 'red':'Rebounds', 'rcd':'Rebounds'}
GAME_CAPTIONS = (
    (r'(?:alt|alternate)\s+(?:point\s+)?spread', 'Alternate Spread'),
    (r'(?:alt|alternate)\s+team\s+total(?:\s+points)?', 'Alternate Team Total'),
    (r'(?:alt|alternate)\s+total(?:\s+points)?', 'Alternate Total'),
    (r'(?:point\s+)?spread', 'Point Spread'),
    (r'(?:game\s+)?total(?:\s+points)?', 'Total Points'),
    (r'team\s+total(?:\s+points)?', 'Team Total'),
    (r'money\s*line', 'Moneyline'),
)
PROP_CAPTIONS = (
    (r'(?:player\s+)?(?:pts|points)', 'Player Points'),
    (r'(?:player\s+)?(?:reb|rebs|rebounds)', 'Rebounds'),
    (r'(?:player\s+)?(?:ast|asts|assists)', 'Assists'),
    (r'(?:three[ -]pointers(?:\s+made)?|3pt(?:\s+made)?|threes)', 'Three-Pointers Made'),
    (r'(?:passing|rushing|receiving)\s+(?:yards|yds)', None),
    (r'(?:receptions|steals|blocks|turnovers|anytime touchdown)', None),
)


@dataclass(frozen=True)
class Card:
    left: int
    top: int
    right: int
    footer: int
    bottom: int

    @property
    def box(self):
        return self.left, self.top, self.right, self.bottom


def image_bytes(contents):
    if not isinstance(contents, str) or len(contents) > MAX_BYTES * 4 // 3 + 200:
        raise ValueError('Choose a PNG or JPEG screenshot up to 8 MB.')
    kind, _, encoded = contents.partition(',')
    signatures = {'data:image/png;base64': b'\x89PNG\r\n\x1a\n',
                  'data:image/jpeg;base64': b'\xff\xd8\xff'}
    try:
        image = base64.b64decode(encoded, validate=True)
    except Base64Error:
        raise ValueError('This screenshot could not be read.') from None
    if kind not in signatures or not image.startswith(signatures[kind]) or len(image) > MAX_BYTES:
        raise ValueError('Choose a PNG or JPEG screenshot up to 8 MB.')
    return image


def recognize(images):
    if os.name != 'nt':
        raise ValueError('Screenshot reading requires the dashboard to run on Windows with English OCR enabled.')
    engine = Path(os.environ.get('SystemRoot', r'C:\Windows')) / 'System32/WindowsPowerShell/v1.0/powershell.exe'
    script = Path(__file__).with_name('receipt_ocr.ps1')
    try:
        with TemporaryDirectory(prefix='sports-receipt-') as directory:
            for index, image in enumerate(images):
                (Path(directory) / f'{index:03d}.image').write_bytes(image)
            result = subprocess.run([str(engine), '-NoLogo', '-NoProfile', '-NonInteractive', '-File',
                                     str(script), directory], timeout=30, check=True, capture_output=True,
                                    encoding='utf-8', creationflags=subprocess.CREATE_NO_WINDOW)
        return [item['lines'] for item in json.loads(result.stdout)]
    except subprocess.TimeoutExpired:
        raise ValueError('Screenshot reading timed out. Try a smaller crop of the bet slips.') from None
    except (OSError, subprocess.CalledProcessError, ValueError):
        raise ValueError('Windows could not read this screenshot. Verify English OCR is enabled and try a clear PNG or JPEG.') from None


def timestamps(text):
    values = {}
    for match in RECEIPT_TIMESTAMP.finditer(text):
        label, month, day, year, hour, minute, half = match.groups()
        try:
            date = datetime(int(year) + (2000 if len(year) == 2 else 0), int(month), int(day))
            value = date.date().isoformat()
            if hour and 1 <= int(hour) <= 12:
                value = date.replace(hour=int(hour) % 12 + 12 * (half.upper() == 'P'),
                                     minute=int(minute)).isoformat(timespec='minutes')
            values['placed_at' if label.lower() == 'placed' else 'settled_at'] = value
        except ValueError:
            continue
    return values


def dollar_values(text):
    for match in MONEY.finditer(text):
        amount = Decimal(re.sub(r'[,\s]', '', match['amount']))
        yield -amount if match['sign'] else amount


def receipt_label(text):
    value = text.strip(' |•')
    price = PRICE.search(value)
    if price:
        value = (value[:price.start()] + value[price.end():]).strip()
    value = re.sub(r'(?<=[+−-]\d) (?=\d+\.\d)', '', value)
    return value.replace('?', ' ').strip()


def parlay_legs(labels):
    result = []
    player = None
    for label in labels:
        if re.search(r'parlay|\s(?:at|@|vs\.?)\s', label, re.I):
            player = None
        elif re.search(r'\d', label):
            # Some slips put the player's name above the threshold and stat.
            separate_threshold = re.match(r'^(?:over\b|under\b|\d)', label, re.I)
            result.append(f'{player} {label}' if separate_threshold and player else label)
            player = None
        else:
            player = label if re.fullmatch(r"[\w.'’\-]+(?: [\w.'’\-]+){1,3}", label) else None
    return list(dict.fromkeys(result))


def bet_result(text, payout):
    normalized = ' '.join(text.lower().split())
    status = next((value for label, value in RESULTS.items() if re.search(r'\b' + label + r'\b', normalized)), None)
    if status == 'lost' and payout != 0:
        return None  # A nonzero return can be a push, void or special settlement.
    return status


def market_caption(text):
    value = ' '.join(text.casefold().replace('−', '-').split()).strip(' |.:')
    for pattern, market in GAME_CAPTIONS:
        if re.fullmatch(pattern, value):
            return market, 'Game Outcome'

    # Player sublabels can include a threshold or repeat the player name before an ALT stat.
    value = re.sub(r'^\d+(?:\.\d+)?\s*[+•]\s*', '', value)
    value = re.split(r'\s+(?:[·–—-]\s*)?alt(?:ernate)?\s+', value)[-1]
    value = re.sub(r'^(?:alt(?:ernate)?|over\s+\d+(?:\.\d+)?|under\s+\d+(?:\.\d+)?)\s+', '', value)
    terms = re.split(r'\s*[+&•]\s*', value)
    if 2 <= len(terms) <= 3 and all(term in COMBO_STATS for term in terms):
        stats = {COMBO_STATS[term] for term in terms}
        if len(stats) == len(terms):
            return ' + '.join(stat for stat in ('Points','Rebounds','Assists') if stat in stats), 'Player Props'
    for pattern, market in PROP_CAPTIONS:
        if re.fullmatch(pattern, value):
            return market or value.replace('yds', 'yards').title(), 'Player Props'
    return None


def market_for(labels, captions):
    if parlay := next((label for label in labels[:3] if 'parlay' in label.casefold()), None):
        market = 'Same Game Parlay' + ('+' if '+' in parlay else '') if 'same game' in parlay.casefold() else 'Parlay'
        return market, None
    recognized = [market for label in [*captions, *labels[:3]] if (market := market_caption(label)) is not None]
    if recognized:
        # The clearer scan can turn a generic total or a single stat into the exact caption.
        return max(recognized, key=lambda pair: pair[0].startswith('Alternate ') + pair[0].count(' + '))
    fallback = next((label for label in labels[1:3] if MARKET_LABEL.search(label)), '')
    return fallback, None


def make_draft(labels, number, image_key, footer, stake, payout, charged, price, status=None, captions=()):
    description = labels[0][:500] if labels else ''
    market, market_type = market_for(labels, captions)
    legs = parlay_legs(labels[1:]) if 'parlay' in market.casefold() else []
    teams = ' '.join(labels).casefold()
    leagues = [league for league, names in [('NBA', NBA_TEAM_CODES), ('NFL', NFL_TEAM_CODES)]
               if any(name.casefold() in teams for name in names)]
    ticket = TICKET_ID.search(footer)
    return dict(**timestamps(footer), draft_id=f'{image_key}-{number}', ticket_id=ticket[1] if ticket else '',
                description=description, market=market[:200], legs='\n'.join(legs),
                sport=leagues[0] if len(leagues) == 1 else None,
                market_type=market_type,
                stake=str(stake) if stake is not None else None, return_amount=str(payout) if payout is not None else None,
                placement_fees=str(charged - stake) if charged is not None and stake is not None and charged >= stake else None,
                fees=None, status=status, american_odds=re.sub(r'\s', '', price).replace('−', '-') if price else None)


def ticket_rows(lines, image_key):
    """Use each wager and its footer as anchors. Amounts are provisional until reviewed."""
    lines = sorted(lines, key=lambda line: (line['y'], line['x']))
    bets = []
    markers = [i for i, line in enumerate(lines) if WAGER.search(line['text'])]
    start = 0
    for number, marker in enumerate(markers):
        end = markers[number + 1] if number + 1 < len(markers) else len(lines)
        wager = lines[marker]
        # The money band precedes the labels. The footer supplies the card boundary.
        foot = next((i for i in range(marker + 1, end) if FOOTER.search(lines[i]['text'])), None)
        if foot is None:
            continue
        footer_y = lines[foot]['y']
        end = next((i for i in range(foot, end) if lines[i]['y'] > footer_y + 12), end)
        body, tail = lines[start:marker], lines[marker:end]
        start = end
        near_left = max(20, wager['x'] * .12)
        left = wager['x'] - near_left
        # A cropped or zoomed screenshot can move the left edge. The wager label anchors it.
        amounts = [(line, value) for line in body + tail if not WAGER.search(line['text'])
                   for value in dollar_values(line['text']) if line['x'] >= left]
        stake_entry = next(((line, value) for line, value in reversed(amounts)
                            if line['y'] <= wager['y'] and line['x'] <= wager['x'] + near_left), None)
        if not stake_entry:
            continue
        stake_line, stake = stake_entry
        payouts = [value for line, value in amounts if line['x'] > stake_line['x'] + near_left
                   and abs(line['y'] - stake_line['y']) <= max(10, (wager['y'] - stake_line['y']) * .55)]
        if not payouts:
            payouts = list(dollar_values(stake_line['text']))[1:]
        tail_text = '\n'.join(line['text'] for line in tail)
        payout = payouts[-1] if payouts else None
        status = bet_result(tail_text, payout)
        prices = [(line['y'], match) for line in body if line['x'] >= left for match in PRICE.findall(line['text'])]
        title_y = prices[0][0] if prices else None
        ticket_odds = [price for y, price in prices if y <= title_y + 12]
        labels = [receipt_label(line['text']) for line in body if line['y'] < stake_line['y'] and
                  (title_y is None or line['y'] >= title_y - 12) and left <= line['x'] <= wager['x'] + near_left * 3]
        labels = [label for label in labels if label and not BOILERPLATE.search(label)]
        if not labels:
            continue
        text = '\n'.join([*labels, tail_text])
        charged = next(dollar_values(wager['text']), None) if 'charged' in wager['text'].casefold() else None
        bets.append(make_draft(labels, number, image_key, text, stake, payout, charged,
                               ticket_odds[-1] if ticket_odds else None, status))
        if len(bets) >= MAX_TICKETS:
            break
    return bets


def spans(mask):
    edges = np.flatnonzero(np.diff(np.r_[False, mask, False]))
    return [(int(start), int(end)) for start, end in zip(edges[::2], edges[1::2])]


def visual_cards(image):
    """Locate dark FanDuel cards using their wide, lighter wager bands."""
    gray = np.asarray(image.convert('L'))
    footer_tone = (gray >= 39) & (gray <= 49)
    panel_tone = (gray >= 22) & (gray <= 68)
    min_width = max(80, image.width // 5)
    bands = []
    for start, end in spans(footer_tone.sum(axis=1) >= min_width):
        # Some layouts put a one-pixel divider above the bet ID and placement time.
        if bands and start - bands[-1][1] <= 2:
            bands[-1] = (bands[-1][0], end)
        else:
            bands.append((start, end))
    cards = []
    for footer, bottom in bands:
        if bottom - footer < 9:
            continue
        # The result chip changes the tone at the right edge of the wager band.
        # Use the panel above that band to find the full width of the same card.
        columns = footer_tone[footer:bottom].mean(axis=0) >= .55
        core_left, core_right = max(spans(columns), key=lambda span: span[1] - span[0], default=(0, 0))
        anchor = (core_left + core_right) // 2
        panel_rows = panel_tone[max(0, footer-14):footer]
        bounds = (span for row in panel_rows for span in spans(row) if span[0] <= anchor < span[1])
        left, right = max(bounds, key=lambda span: span[1] - span[0], default=(0, 0))
        if right - left < min_width:
            continue
        lower_bound = cards[-1].bottom if cards else 0
        body = panel_tone[lower_bound:footer, left:right].mean(axis=1) >= .68
        body_spans = [(lo, hi) for lo, hi in spans(body) if hi-lo >= 3]
        if not body_spans or len(body) - body_spans[-1][1] > 3:
            continue
        lo, hi = body_spans[-1]
        for start, end in reversed(body_spans[:-1]):
            if lo - end > 3:
                break
            lo = start
        top = lower_bound + lo
        if footer - top >= 23:
            cards.append(Card(left, top, right, footer, bottom))
            if len(cards) >= MAX_TICKETS:
                break
    return cards


def crop_for_ocr(image, card, enlarged):
    crop = image.crop(card.box)
    if enlarged:
        scale = min(2, 1900 / max(crop.size))
        crop = crop.resize(tuple(max(1, round(length * scale)) for length in crop.size), Image.Resampling.BICUBIC)
    output = BytesIO()
    crop.save(output, format='PNG')
    return output.getvalue(), crop.width / (card.right - card.left)


def caption_crops(image, card, scans):
    width = card.right - card.left
    title = next(((line['x'] / scale, line['y'] / scale)
                  for lines, scale in scans for line in sorted(lines, key=lambda row: (row['y'], row['x']))
                  if line['x'] / scale < width * .6
                  and line['y'] / scale < min(card.footer-card.top, width * .2)
                  and re.search(r'[a-z]{2}', line['text'], re.I) and not BOILERPLATE.search(line['text'])), None)
    if title is None:
        return []
    x, y = title
    left = card.left + round(x)
    top = card.top + round(y + .025 * width)
    bottom = min(card.footer, card.top + round(y + .04 * width))
    right = min(card.right, left + round(.26 * width))
    if bottom <= top or right <= left:
        return []
    # The very small caption uses colored subpixel text. Preserve the RGB
    # samples as separate horizontal samples instead of flattening to gray.
    pixels = np.asarray(image.crop((left, top, right, bottom)), dtype=np.int16)
    ink = np.maximum(pixels - np.median(pixels, axis=(0, 1)), 0)
    columns = np.flatnonzero(ink.max(axis=(0, 2)) > 15)
    if not len(columns):
        return []
    ink = ink[:, :columns[-1]+2, :]
    samples = ink.reshape(ink.shape[0], -1)
    crops = []
    for contrast, stretch in ((65,4), (65,6), (110,6)):
        gray = Image.fromarray((255 - np.clip(samples * 255 / contrast, 0, 255)).astype(np.uint8))
        size = (ink.shape[1] * stretch, ink.shape[0] * 7)
        crop = ImageOps.expand(gray.resize(size, Image.Resampling.BICUBIC), border=18, fill=255)
        stream = BytesIO()
        crop.save(stream, format='PNG')
        crops.append(stream.getvalue())
    return crops


def amount_from_band(texts):
    for text in texts:
        if (value := next(dollar_values(text), None)) is not None:
            return value
    # Windows OCR sometimes reads the dollar sign as S and digits as letters.
    # Apply these substitutions only to isolated tokens from the money band.
    for text in texts:
        candidate = re.sub(r'\s', '', text.casefold())
        match = re.fullmatch(r'([$s])([\dso.il,]{3,10})', candidate)
        if not match or not ('.' in candidate or any(c.isdigit() for c in candidate) or len(candidate) == 5):
            continue
        number = match[2].translate(OCR_DIGITS).replace(',', '')
        if re.fullmatch(r'\d+\.\d{2}', number):
            return Decimal(number)
        if number.isdigit() and (match[1] == '$' or len(number) == 4):
            return Decimal(number).scaleb(-2)
    return None


def read_card(card, scans, image_key, number, image, captions=()):
    width = card.right - card.left
    footer_y = card.footer - card.top
    amount_end = footer_y + max(12, .32 * (card.bottom - card.footer))
    bodies, left_money, right_money, footer_parts, prices = [], [], [], [], []
    for lines, scale in scans:
        lines = sorted(lines, key=lambda line: (line['y'], line['x']))
        labels = []
        local_prices = []
        for line in lines:
            x, y, value = line['x'] / scale, line['y'] / scale, line['text']
            if y >= footer_y:
                footer_parts.append(value)
                if y <= amount_end:
                    if x < width * .37:
                        left_money.append(value)
                    elif x > width * .62:
                        right_money.append(value)
                continue
            if x > width * .63:
                local_prices.extend(PRICE.findall(value))
            elif (label := receipt_label(value)) and re.search(r'[a-z]{2}', label, re.I) and not BOILERPLATE.search(label):
                labels.append(label)
        bodies.append(labels)
        prices.append(local_prices)

    # Retain the normal-scale text unless the enlarged version supplies a
    # readable total or line that was missing in the original pass.
    labels = next((body[:] for body in bodies if body), [])
    enhanced = next((body for body in reversed(bodies) if body), [])
    if labels and enhanced:
        normal, large = labels[0], enhanced[0]
        if re.fullmatch(r'(?:over|under) \d+(?:\.\d+)?', large, re.I):
            labels[0] = large
        elif '*' in normal and re.search(r'\+\d', large):
            labels[0] = re.sub(r'\*(?=\d)', '+', normal)
        labels[1:1] = [label for label in enhanced[1:3] if MARKET_LABEL.search(label) and label not in labels]
    stake, payout = amount_from_band(left_money), amount_from_band(right_money)
    if stake is not None and stake <= 0:
        stake = None
    if payout is None:
        payout = next((values[-1] for line in left_money if len(values := list(dollar_values(line))) == 2), None)
    if not labels and stake is None and payout is None:
        return None
    footer = '\n'.join(footer_parts)
    status = bet_result(footer, payout)
    if status is None and payout is not None and payout > 0:
        color = np.asarray(image.crop((card.left + int(width * .68), card.footer, card.right, card.bottom)))
        red, green, blue = (color[:, :, i].astype(np.int16) for i in range(3))
        recognized = re.sub(r'[^a-z]', '', footer.casefold())
        if re.search(r'onf[a-z]{0,5}duel', recognized) and np.any((green > 65) & (green - red > 35) & (green - blue > 35)):
            status = 'won'
    charged = next((amount for line in footer_parts if 'charged' in line.casefold() for amount in dollar_values(line)), None)
    price = next((candidates[-1] for candidates in prices if candidates), None)
    return make_draft(labels, number, image_key, footer, stake, payout, charged, price, status, captions)


def drafts(contents):
    data = image_bytes(contents)
    image_key = sha256(data).hexdigest()[:24]
    try:
        with Image.open(BytesIO(data)) as source:
            if max(source.size) > 8000 or source.width * source.height > 24_000_000:
                raise ValueError('Crop the screenshot to fewer than 24 million pixels.')
            image = source.convert('RGB')
    except (OSError, Image.DecompressionBombError):
        raise ValueError('This screenshot could not be decoded.') from None
    cards = visual_cards(image)
    if cards:
        crops = [crop_for_ocr(image, card, enlarged) for card in cards for enlarged in (False, True)]
        scans = list(zip(recognize([crop for crop, _ in crops]), (scale for _, scale in crops), strict=True))
        pairs = [scans[start:start+2] for start in range(0, len(scans), 2)]
        groups = [caption_crops(image, card, pair) for card, pair in zip(cards, pairs, strict=True)]
        captions = [crop for group in groups for crop in group]
        try:
            results = iter(recognize(captions)) if captions else iter(())
        except ValueError:
            # A failed caption pass still leaves the selections and money bands available for review.
            results = iter(())
        bets = []
        for number, (card, pair, group) in enumerate(zip(cards, pairs, groups, strict=True)):
            lines = [line['text'] for _ in group for line in next(results, ())]
            if (draft := read_card(card, pair, image_key, number, image, lines)) is not None:
                bets.append(draft)
        if bets:
            return bets
    [lines] = recognize([data])
    # Keep the coordinate scale used by the text-only receipt parser.
    return ticket_rows([dict(line, x=2 * line['x'], y=2 * line['y']) for line in lines], image_key)


def import_row(draft, values):
    ticket_id = pnl.text(values.get('ticket_id'), 'FanDuel bet ID', maximum=100)
    if ticket_id and not re.fullmatch(r'[a-zA-Z\d/_.:-]{6,100}', ticket_id):
        raise ValueError('Enter the FanDuel bet ID as shown on the slip.')
    status = values.get('status')
    if status not in pnl.STATUSES:
        raise ValueError('Choose a bet result.')
    placed, settled = values.get('placed_at'), values.get('settled_at')
    notes = 'Reviewed FanDuel My Bets screenshot.'
    if placed and re.fullmatch(r'\d{4}-\d\d-\d\d', placed.strip()):
        notes += ' Execution recorded at date precision.'
    if status != 'open' and settled and re.fullmatch(r'\d{4}-\d\d-\d\d', settled.strip()):
        settled = settled.strip() + 'T23:59:59'
        notes += ' Settlement recorded at end of day in Eastern Time.'
    if status != 'open' and not settled:
        raise ValueError('Enter the settlement date or timestamp.')
    if not placed:
        raise ValueError('Enter the execution date or timestamp.')
    amount = values.get('return_amount')
    if status in {'won', 'cashed_out', 'settled'} and amount in (None, ''):
        raise ValueError('Verify the actual return or cash-out profit.')
    gross = pnl.entered_return(pnl.money(values.get('stake')), status, amount) if status == 'cashed_out' else amount
    result = dict(values, record_type='bet', account='FanDuel', status=status, placed_at=placed,
                  market_type=values.get('market_type'), settled_at=settled if status != 'open' else None,
                  gross_return=gross if status != 'open' else None, fees=values.get('fees') if status != 'open' else 0,
                  external_id='fanduel-ticket-' + (ticket_id.lower() if ticket_id else draft['draft_id']), notes=notes)
    pnl.record(result, importing=True)
    return result

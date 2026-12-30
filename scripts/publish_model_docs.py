"""Build sport-specific strategy and implementation PDFs and mirror them to Google Drive."""

import argparse
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime
from hashlib import sha256
from pathlib import Path
import re
from tempfile import NamedTemporaryFile
import traceback

from reportlab.platypus import HRFlowable, Paragraph, Spacer

from build_model_docs import CONTENT, OUT, ROOT, TEAL, Guide, inline, manuscript, styles


DRIVE = Path('G:/My Drive/Sports Analytics/Strategies')
OUTPUT = OUT / 'Strategies'
BRIEFS = ROOT / 'models/STRATEGY_BRIEFS.md'
SPORTS = ('NBA', 'NFL', 'NCAAF')
PLAYER = 'Player Stats'
GAME = 'Game Outcome'
METHODS = {
    'WHP': (PLAYER, 'Weighted Historical Performance', 'Weighted_Historical_Performance', SPORTS),
    'UO': (PLAYER, 'Usage & Opportunity', 'Usage_Opportunity', SPORTS),
    'OAM': (PLAYER, 'Opponent Adjusted Matchup', 'Opponent_Adjusted_Matchup', SPORTS),
    'PGE': (PLAYER, 'Pace & Game Environment', 'Pace_Game_Environment', SPORTS),
    'PTR': (PLAYER, 'Playing-Time Rotation', 'Playing_Time_Rotation', ('NBA',)),
    'ILA': (PLAYER, 'Injury & Lineup Adjustment', 'Injury_Lineup_Adjusted', ('NBA',)),
    'PPP': (GAME, 'PPP', 'PPP', SPORTS),
    'EPA': (GAME, 'EPA', 'EPA', SPORTS),
    'ELO': (GAME, 'ELO', 'ELO', SPORTS),
    'PACE': (GAME, 'Pace Possession', 'Pace_Possession', ('NBA',)),
    'AODE': (GAME, 'Adjusted Offensive & Defensive Efficiency', 'Adjusted_Offensive_Defensive_Efficiency', ('NBA',)),
    'FF': (GAME, 'Four Factors', 'Four_Factors', ('NBA',)),
}


def chapters(markdown):
    return {title: body.strip() for title, body in
            re.findall(r'^## ([^\n]+)\n(.*?)(?=^## |\Z)', markdown, re.MULTILINE | re.DOTALL)}


def implementation_notes(method, sport, folder):
    source = folder / 'README.md'
    notes = source.read_text(encoding='utf-8')
    sources = [source]
    if sport == 'NCAAF':
        college_players = method in {'UO', 'OAM', 'PGE'}
        source = ROOT / ('docs/NCAAF_PLAYER_METHODS.md' if college_players else 'docs/NCAAF_FORECASTS.md')
        sources = [source, *sources]
        shared = chapters(source.read_text(encoding='utf-8'))
        if college_players:
            body = shared['What distinguishes the methods']
            model = next(part for part in re.split(r'(?m)^(?=\*\*(?:UO|OAM|PGE):\*\*)', body)
                         if part.startswith(f'**{method}:**'))
            excerpts = {name: shared[name] for name in ('Inputs and saved-data reuse', 'College simulation',
                                                        'Lookbacks, new seasons and transfers', 'Persistence and limits')}
            return f'## Model pipeline\n\n{model.strip()}\n\n' + format_chapters(excerpts), sources
        if method == 'WHP':
            return format_chapters({name: shared[name] for name in ('Scope and saved files', 'Player history and coverage')}), sources
        body = shared['Separate college methods']
        paragraphs = body.split('\n\n')
        model = next(part for part in paragraphs if f'/NCAAF_{method}.py`' in part)
        common = '\n\n'.join(part for part in paragraphs if not part.startswith('`models/Game_Outcome/'))
        return format_chapters({'College pipeline': model + '\n\n' + common, 'Scope and saved files': shared['Scope and saved files']}), sources

    excluded = {
        ('UO', 'NBA'): {5}, ('UO', 'NFL'): {4},
        ('PGE', 'NBA'): {6}, ('PGE', 'NFL'): {5},
        ('PPP', 'NBA'): {3, 4, 5, 6}, ('PPP', 'NFL'): {8},
        ('EPA', 'NBA'): {3, 4, 5, 6, 7}, ('EPA', 'NFL'): {9, 10},
    }.get((method, sport), set())
    sections = chapters(notes)
    if not sections:
        # Single-section NBA guides still need the shared sport chapters.
        sections = {'Model details': notes.partition('\n')[2].strip()}
    if method in {'PTR', 'ILA'}:
        sections = {'Model details': notes.partition('\n')[2].split('\n## ', 1)[0].strip(), **sections}
    selected = {heading: text for heading, text in sections.items()
                if not any(heading.startswith(f'{number}. ') for number in excluded)}
    if method == 'EPA' and sport == 'NBA':
        readiness = folder / 'NBA_EPA_SETUP.md'
        sources.append(readiness)
        selected.update(chapters(readiness.read_text(encoding='utf-8')))
    if sport == 'NBA':
        roles = ROOT / 'docs/AVAILABILITY_ADJUSTMENTS.md'
        heading = 'NBA pregame roster check' if METHODS[method][0] == PLAYER else 'Team outcomes'
        selected[heading] = chapters(roles.read_text(encoding='utf-8'))[heading]
        sources.append(roles)
        calibration = ROOT / 'docs/NBA_MARKET_CALIBRATION.md'
        selected.update(chapters(calibration.read_text(encoding='utf-8')))
        sources.append(calibration)
    history = ROOT / 'docs/automatic_history_updates.md'
    coverage = f'{sport} source coverage'
    selected[coverage] = chapters(history.read_text(encoding='utf-8'))[coverage]
    sources.append(history)
    return format_chapters(selected), sources


def format_chapters(sections):
    return '\n\n'.join(f'## {heading}\n\n{text}' for heading, text in sections.items())


def build_pdf(path, title, sport, kind, body, sources, renderer_id):
    source_paths = '\n\n'.join(f'- `{source.relative_to(ROOT).as_posix()}`' for source in sources)
    body += '\n\n## Documentation sources\n\n' + source_paths
    digest = sha256(f'{renderer_id}\0{title}\0{sport}\0{kind}\0{body}'.encode('utf-8'))
    for source in sources:
        # A method or input specification edit should also refresh its published copies.
        digest.update(sha256(source.read_bytes()).digest())
    digest = digest.hexdigest()
    stamp_file = OUT / '.strategy-doc-digests' / path.relative_to(OUTPUT).with_suffix('.sha256')
    if path.is_file() and stamp_file.is_file() and stamp_file.read_text(encoding='utf-8').strip() == digest:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    sheet = styles()
    story = [Paragraph(f'{sport} / {kind.upper()} GUIDE', sheet['kicker']),
             Paragraph(inline(title), sheet['cover']),
             HRFlowable(width=CONTENT, thickness=1, color=TEAL), Spacer(1, 6)]
    story.extend(manuscript(body, sheet, keep_last_section=False))
    with NamedTemporaryFile(dir=path.parent, suffix='.tmp', delete=False) as scratch:
        temporary = Path(scratch.name)
    try:
        guide = Guide(temporary, f'{sport} {title} | {kind} Guide', f'{sport} / {kind.upper()}',
                      footer='Sports Analytics  |  ' + kind + ' Guide', invariant=True)
        guide.build(story)
        temporary.replace(path)
        stamp_file.parent.mkdir(parents=True, exist_ok=True)
        stamp_file.write_text(digest + '\n', encoding='utf-8')
    finally:
        temporary.unlink(missing_ok=True)


def files_for_publication():
    briefs = chapters(BRIEFS.read_text(encoding='utf-8'))
    expected = {f'{method} {sport}' for method, (_, _, _, sports) in METHODS.items() for sport in sports}
    if briefs.keys() != expected:
        raise ValueError(f'Strategy brief coverage mismatch. Missing: {sorted(expected - briefs.keys())}. Extra: {sorted(briefs.keys() - expected)}.')
    renderer = sha256(Path(__file__).read_bytes() + Path(__file__).with_name('build_model_docs.py').read_bytes()).hexdigest()
    result = {}
    for method, (category, name, directory, sports) in METHODS.items():
        folder = ROOT / 'models' / category.replace(' ', '_') / directory
        destination = Path(category, name)
        for pdf in sorted(folder.glob('*_Implementation_Guide.pdf')):
            result[destination / pdf.name] = pdf
        for sport in sports:
            strategy, implementation = briefs[f'{method} {sport}'].split('\n### Implementation\n', 1)
            details, sources = implementation_notes(method, sport, folder)
            input_schema = folder / 'INPUT_SCHEMA.md'
            if input_schema.is_file():
                sources.append(input_schema)
                if sport != 'NCAAF' or method == 'WHP':
                    details += '\n\n## Canonical inputs\n\n' + input_schema.read_text(encoding='utf-8').partition('\n')[2].strip()
            for kind, content, references in (
                ('Strategy', '## Forecasting strategy\n\n' + strategy.strip(), [BRIEFS, *sources]),
                ('Implementation', '## Sport-specific implementation\n\n' + implementation.strip() + '\n\n' + details, sources),
            ):
                relative = destination / sport / f'{sport} {kind} Guide.pdf'
                path = OUTPUT / relative
                build_pdf(path, name, sport, kind, content, references, renderer)
                result[relative] = path
    return result


def publish(destination, files):
    if not destination.is_dir():
        raise FileNotFoundError(f'Google Drive strategy folder is unavailable: {destination}')
    updated = 0
    for relative, source in files.items():
        target = destination / relative
        content = source.read_bytes()
        if target.is_file() and content == target.read_bytes():
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        # Write through Drive for desktop's existing entry to preserve its Drive link.
        target.write_bytes(content)
        if content != target.read_bytes():
            raise OSError(f'Google Drive copy failed verification: {relative}')
        updated += 1
    print(f'Google Drive: {updated} updated, {len(files) - updated} already current.')


def run(destination):
    if destination is not None and not destination.is_dir():
        raise FileNotFoundError(f'Google Drive strategy folder is unavailable: {destination}')
    files = files_for_publication()
    print(f'Built or checked {sum(path.is_relative_to(OUTPUT) for path in files.values())} sport-specific PDFs.')
    if destination is not None:
        publish(destination, files)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--drive', nargs='?', const=DRIVE, type=Path, metavar='STRATEGIES_FOLDER',
                        help='Publish to the mounted Google Drive Strategies folder after building.')
    parser.add_argument('--log', type=Path, help='Record the latest run in this file.')
    args = parser.parse_args()
    if not args.log:
        run(args.drive)
        return 0
    args.log.parent.mkdir(parents=True, exist_ok=True)
    with args.log.open('w', encoding='utf-8') as log, redirect_stdout(log), redirect_stderr(log):
        print(datetime.now().astimezone().isoformat(timespec='seconds'))
        try:
            run(args.drive)
        except Exception:
            traceback.print_exc()
            return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())

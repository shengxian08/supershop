"""One-time, reviewed line-anchor refresh for the 2026-11-07 source changes."""
import re
from pathlib import Path

HERE = Path(__file__).resolve().parent
updates = {
    ('P', 'portfolio/app.py'): {69: 71, 182: 184, 203: 205, 223: 225, 265: 272},
    ('P', 'agent/application/persistent.py'): {69: 71, 129: 136, 182: 189, 407: 422, 419: 436, 649: 665},
    ('P', 'agent/runtime/runtime.py'): {271: 273, 457: 460, 1387: 1390},
    ('P', 'api/routes/sessions.py'): {74: 76, 151: 153, 239: 249},
    ('P', 'tools/executor.py'): {214: 215, 129: 130},
    ('P', 'portfolio/buy_now.py'): {266: 267, 328: 330},
    ('P', 'infrastructure/database/cart_proposals.py'): {237: 239},
    ('P', 'infrastructure/database/session_store.py'): {104: 106, 908: 911, 962: 965},
    ('P', 'bootstrap.py'): {520: 521},
    ('', 'START_HERE.md'): {35: 39, 193: 197, 210: 214},
    ('', 'frontend/package.json'): {15: 21},
}
source_path = HERE / '_build.py'
source = source_path.read_text(encoding='utf-8')
pattern = re.compile(r'(r\((?:(?P<prefix>P|F)\+)?"(?P<path>[^"]+)",\s*)(?P<line>\d+)')
count = 0

def replace(match):
    global count
    changes = updates.get((match.group('prefix') or '', match.group('path')), {})
    previous = int(match.group('line'))
    current = changes.get(previous, previous)
    count += current != previous
    return match.group(1) + str(current)

# Transform the original source in one pass so line mappings cannot cascade.
source_path.write_text(pattern.sub(replace, source), encoding='utf-8')
print(f'Updated {count} source anchor references in the learning generator.')

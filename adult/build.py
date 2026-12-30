#!/usr/bin/env python3
"""Build adult/data.json and adult/catalog.js from adult/entries.json (curated by research scripts).
Japanese adult entries are automatically split out onto japanese-adult/ via scripts/japanese_adult.py
while keeping all card IDs stable.
Run: python3 adult/build.py"""
import json, os, sys, collections, datetime, re, unicodedata

here = os.path.dirname(os.path.abspath(__file__))
repo_root = os.path.dirname(here)
scripts_dir = os.path.join(repo_root, 'scripts')
if scripts_dir not in sys.path:
    sys.path.insert(0, scripts_dir)
from japanese_adult import (
    is_japanese_adult_adult,
    _normalize_adult_entry,
    write_japanese_adult_catalog,
)

src = json.load(open(os.path.join(here, 'entries.json'), encoding='utf-8'))
ALL_E = src['entries']
ALL_E.sort(key=lambda e: (e['title'].lower(), e.get('year', '')))

def _nk(title, year):
    s = unicodedata.normalize('NFKD', str(title or ''))
    t = re.sub(r'[^a-z0-9]+', '', s.lower())
    m = re.search(r'\d{4}', str(year or ''))
    return (t, m.group(0) if m else '')

def _assign_stable_ids(entries, data_path, jav_data_path):
    """Keep IDs already published in adult/data.json or moved to japanese-adult/data.json (title+year).
    New titles get max+1. Never renumber existing cards."""
    exact, normed, max_id = {}, {}, 0
    for path, is_jav in [(data_path, False), (jav_data_path, True)]:
        if os.path.exists(path):
            for e in json.load(open(path, encoding='utf-8')).get('entries', []):
                if is_jav and e.get('origin') != 'adult':
                    continue
                eid = int(e['original_id'] if is_jav else e['id'])
                exact[(e.get('title'), str(e.get('year') or ''))] = eid
                k = _nk(e.get('title'), e.get('year'))
                if k[0] and k not in normed:
                    normed[k] = eid
                if eid > max_id:
                    max_id = eid
    used = set()
    for e in entries:
        key = (e.get('title'), str(e.get('year') or ''))
        k = _nk(e.get('title'), e.get('year'))
        if key in exact and exact[key] not in used:
            e['id'] = exact[key]
        elif k in normed and normed[k] not in used:
            e['id'] = normed[k]
        else:
            max_id += 1
            e['id'] = max_id
        used.add(e['id'])

jav_data_path = os.path.join(repo_root, 'japanese-adult', 'data.json')
_assign_stable_ids(ALL_E, os.path.join(here, 'data.json'), jav_data_path)

E = []
E_jp = []
for e in ALL_E:
    if is_japanese_adult_adult(e):
        E_jp.append(e)
    else:
        E.append(e)

cc = collections.Counter(c for e in E for c in e['categories'])
cats = [dict(key=k, label=v, entry_count=cc.get(k, 0)) for k, v in src['categories'].items() if cc.get(k)]
fmt = collections.Counter(e['format'] for e in E)
out = dict(
    generated=datetime.date.today().isoformat(),
    categories=cats,
    formats=dict(fmt),
    entries=E,
    dropped=src.get('dropped', []),
    japanese_adult_moved_count=len(E_jp),
)
json.dump(out, open(os.path.join(here, 'data.json'), 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
print(len(E), 'adult entries kept,', len(E_jp), 'Japanese adult entries moved to japanese-adult/', dict(fmt))

FMT_KEY = lambda f: 'fmt-' + ''.join(ch if ch.isalnum() else '-' for ch in f.lower()).strip('-')
def conv(e):
    return dict(
        id=e['id'], title=e['title'], subtitle='', year=str(e.get('year') or ''), meta=e.get('meta', ''),
        character='', summary=e.get('summary', ''), note=e.get('note', ''), provenance='',
        already_married='', pregnant_end=e.get('pregnant_end', ''), kids_together=e.get('kids_together', ''),
        kids_status=e.get('kids_before', ''), evidence=e.get('evidence', ''),
        episodes=[], tags=e.get('tags', []), fit_note='', format=FMT_KEY(e['format']),
        categories=e['categories'], sources=e.get('sources', []),
        youtube_ids=[], from_sources=['adult'], merged_from=[], watch_links=[],
        index_only=False, thumbnail='', creator='', adult='yes',
    )

CE = [conv(e) for e in E]
secs = [
    dict(
        title=c['label'], category=c['key'], description='', notes=[], from_sources=['adult'],
        groups=[dict(title='', notes=[], items=[dict(id=e['id']) for e in E if c['key'] in e['categories']])],
    )
    for c in cats
]
drop = src.get('dropped_summary', {})
dl = ''.join(f"<li>{k}: {v}</li>" for k, v in drop.items())
bd = [dict(html=f"<b>{n}</b> {f}") for f, n in fmt.most_common()]
C = dict(
    source=dict(
        kicker='ADULT SCREEN CATALOG (18+): EROTIC AND R-RATED TITLES',
        description=src.get('description', ''),
        snapshot_label='Adult catalog snapshot: ' + out['generated'],
        snapshot_breakdowns=bd,
        research_notes_html=f'<details><summary>How this list was built and what was excluded</summary><div class="note-body"><p>{src.get("method","")}</p><p>Japanese adult titles ({len(E_jp)} records) are housed separately on the <a href="../japanese-adult/">Japanese adult (18+)</a> page.</p><ul>{dl}</ul></div></details>',
    ),
    sources=[dict(id='adult', label='Curated adult screen list', kind='local', share_url='entries.json', check=dict(raw_count=len(E)), status='live')],
    entry_count=len(E),
    categories=[dict(c, legend_label=c['label']) for c in cats],
    formats=[dict(key=FMT_KEY(f), label=f'{f} ({n})') for f, n in sorted(fmt.items())],
    entries=CE,
    sections=secs,
    unplaced_entry_ids=[],
)
open(os.path.join(here, 'catalog.js'), 'w', encoding='utf-8').write(
    'window.CATALOG = ' + json.dumps(C, ensure_ascii=False) + ';\n'
    'window.CATALOG_UI = {episodes: "Episodes", married: "Married", kids_status: "Had kids before", summary: "Plot"};\n'
)

# Refresh japanese-adult/ using freshly split adult Japanese entries + existing main Japanese entries
adult_norm = [_normalize_adult_entry(e, e['id']) for e in E_jp]
jav_total, jav_m, jav_a = write_japanese_adult_catalog(None, repo_root, adult_norm_entries=adult_norm)
print(f'updated japanese-adult/ ({jav_total} total: {jav_m} from main, {jav_a} from adult)')

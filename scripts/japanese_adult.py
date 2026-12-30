#!/usr/bin/env python3
"""Rule-based Japanese adult classifier and page builder for japanese-adult/.

Shared by scripts/sync.py (main hypnosis catalog) and adult/build.py (adult screen catalog).
Moves ONLY Japanese titles that the catalog already marks as adult:
  - In main: entries with the `hardcore-adult` category, `format == "adult video"`, or an
    existing truthy `adult` flag (excluding mainstream non-adult TV anime, Tokusatsu, J-dramas,
    and mainstream theatrical dramas where `adult` was used to note adult-age characters).
    Does NOT infer adult status from JAV product codes or studio names for unmarked titles.
  - In adult/entries.json: all Japanese entries (already marked as adult by membership in
    adult/entries.json).
"""
import collections
import datetime
import json
import os
import re
import unicodedata

JAV_CODE_RE = re.compile(
    r"(?:^|[\s(\[/])(?:[A-Z]{2,8}-\d{2,5}|FC2-PPV-\d+|1PONDO-\d+|CARIB-\d+|HEYZO-\d+|RJ\d{6,8})(?:$|[\s)\]/,:—–-])"
)
JAV_SRC_RE = re.compile(
    r"(dmm\.co\.jp|fanza|javlibrary|javdb|javbus|javmost|javtrailers|missav|r18\.com|"
    r"mgstage|sod\.co\.jp|moodyz|madonna-av|attackers\.net|dasdass|venx|s1s1s1|"
    r"ideapocket|prestige-av|wanz-factory|hmp\.jp|tameikegoro|kawaii\.jp|oppai-av|"
    r"av-e-body|dlsite|rocket-inc)",
    re.I,
)
JAV_WORD_RE = re.compile(r"\bjav\b", re.I)
JP_WORD_RE = re.compile(r"\b(japan|japanese|jav)\b", re.I)
KANA_RE = re.compile(r"[\u3040-\u30ff]")
ADULT_ANIME_RE = re.compile(r"\b(adult[- ]anim(?:e|ation)|hentai|doujin)\b", re.I)
PINK_EROTIC_RE = re.compile(r"\b(pink film|pinku|roman porno|erotic|v-cinema|softcore)\b", re.I)
# Mainstream non-adult signals (to guard against cards where adult="yes" meant adult-age character)
MAINSTREAM_NON_ADULT_RE = re.compile(
    r"\b(tv anime|tokusatsu|tv drama|sunday drama|comedy-drama|mockumentary / horror|cannes 2004)\b",
    re.I,
)
EXPLICIT_ADULT_META_RE = re.compile(
    r"\b(jav|adult video|adult series|adult \(r18|r18\+|r-18|18\+|pink film|pinku|roman porno|hardcore|erotic|v-cinema|softcore|x \(hardcore\))\b",
    re.I,
)

TYPE_CAT_LABELS = {
    "jav": "JAV (Japanese adult video)",
    "jp-pink-erotic": "Japanese pink film & erotic cinema",
    "jp-adult-anime": "Japanese adult anime / OVA / doujin",
    "jp-adult-other": "Other Japanese adult releases",
}


def _text(*vals):
    out = []
    for v in vals:
        if isinstance(v, (list, tuple)):
            out.extend(str(x) for x in v if x)
        elif v:
            out.append(str(v))
    return " ".join(out)


def _has_adult_flag(entry):
    val = entry.get("adult")
    if val is True:
        return True
    if not val:
        return False
    s = str(val).strip().lower()
    return s == "true" or s.startswith("yes")


def is_japanese_adult_main(entry):
    """Return True ONLY if a main-catalog entry is Japanese AND already marked as adult
    (hardcore-adult category, format=='adult video', or truthy adult flag on a genuinely adult work).
    Does NOT infer adult status from product codes or studios for unmarked titles."""
    fmt = str(entry.get("format") or "").strip().lower()
    if fmt == "digital manga":
        return False

    title = str(entry.get("title") or "")
    meta = str(entry.get("meta") or "")
    rating = str(entry.get("rating") or "")
    tags = _text(entry.get("tags"))
    cats = set(entry.get("categories") or [])

    is_jp = bool(
        JP_WORD_RE.search(f"{meta} {tags} {rating}")
        or KANA_RE.search(title)
    )
    if not is_jp:
        return False

    # 1. Existing adult category
    if "hardcore-adult" in cats:
        return True

    # 2. Explicit adult video format
    if fmt == "adult video":
        return True

    # 3. Existing truthy adult flag — guard against mainstream anime/J-dramas/films where
    #    adult="yes"/True was used to mean adult-age character rather than 18+ adult content
    if _has_adult_flag(entry):
        if MAINSTREAM_NON_ADULT_RE.search(meta) or fmt in ("anime", "tv anime"):
            return False
        if EXPLICIT_ADULT_META_RE.search(f"{meta} {rating}"):
            return True
        return False

    return False


def is_japanese_adult_adult(entry):
    """Return True if an adult/entries.json entry (already marked adult by membership) is Japanese."""
    title = str(entry.get("title") or "")
    meta = str(entry.get("meta") or "")
    note = str(entry.get("note") or "")
    tags = _text(entry.get("tags"))
    sources = _text(entry.get("sources"))

    if JAV_CODE_RE.search(title) or JAV_CODE_RE.search(meta):
        return True
    if JAV_SRC_RE.search(f"{sources} {meta} {note}"):
        return True
    if JAV_WORD_RE.search(f"{title} {meta} {tags}"):
        return True
    if KANA_RE.search(title):
        return True
    if re.search(r"\bjapanese\s+adult\b", meta, re.I):
        return True

    parts = [p.strip() for p in meta.split("·")]
    country_part = parts[1] if len(parts) > 1 else ""
    lang_part = parts[2] if len(parts) > 2 else ""

    if country_part.lower() == "ja":
        return True

    if JP_WORD_RE.search(country_part):
        if "/" not in country_part:
            return True
        sub = [s.strip() for s in country_part.split("/") if s.strip()]
        if sub and JP_WORD_RE.search(sub[0]):
            return True
        if lang_part and re.fullmatch(r"japanese", lang_part.strip(), re.I):
            return True
        if len(sub) == 2 and re.fullmatch(r"english", sub[0], re.I) and JP_WORD_RE.search(sub[1]) and not lang_part:
            return True

    return False


def classify_japanese_adult_type(entry):
    """Assign primary type category key for the japanese-adult/ page."""
    title = str(entry.get("title") or "")
    meta = str(entry.get("meta") or "")
    tags = _text(entry.get("tags"))
    sources = _text(entry.get("sources"))
    fmt = str(entry.get("format") or "")
    blob = f"{title} {meta} {tags}"

    if JAV_CODE_RE.search(title) or JAV_CODE_RE.search(meta) or JAV_WORD_RE.search(blob) or JAV_SRC_RE.search(f"{sources} {meta}"):
        if "dlsite" in f"{sources} {meta}".lower() and "audio" in meta.lower():
            return "jp-adult-other"
        return "jav"
    if ADULT_ANIME_RE.search(f"{meta} {tags} {fmt}"):
        return "jp-adult-anime"
    if PINK_EROTIC_RE.search(blob) or "exploitation-pink" in (entry.get("categories") or []) or "erotic-romance-drama" in (entry.get("categories") or []):
        return "jp-pink-erotic"
    if entry.get("origin") == "adult":
        return "jp-pink-erotic"
    return "jp-adult-other"


def _nk(title, year):
    s = unicodedata.normalize("NFKD", str(title or ""))
    t = re.sub(r"[^a-z0-9]+", "", s.lower())
    m = re.search(r"\d{4}", str(year or ""))
    return (t, m.group(0) if m else "")


def _fmt_key(f):
    s = str(f or "unknown").strip()
    if s.startswith("fmt-"):
        return s
    return s.lower() if s in ("movie", "tv", "short", "anime", "film", "unknown") else (
        "fmt-" + "".join(ch if ch.isalnum() else "-" for ch in s.lower()).strip("-")
    )


def _normalize_main_entry(e):
    rec = dict(e)
    rec["origin"] = "main"
    rec["original_id"] = e.get("id")
    orig_prov = (e.get("provenance") or "").strip()
    moved_note = f"Moved from main hypnosis catalog (#{e.get('id')})"
    rec["provenance"] = f"{moved_note} · {orig_prov}" if orig_prov else moved_note
    rec["from_sources"] = ["main-moved"]
    thumb = rec.get("thumbnail") or ""
    if thumb.startswith("thumbs/"):
        rec["thumbnail"] = "../" + thumb
    rec["format"] = _fmt_key(rec.get("format") or "movie")
    rec["adult"] = "yes"
    tcat = classify_japanese_adult_type(rec)
    orig_cats = [c for c in (rec.get("categories") or []) if c != tcat]
    rec["original_categories"] = list(rec.get("categories") or [])
    rec["categories"] = [tcat] + orig_cats
    return rec


def _normalize_adult_entry(e, adult_id):
    fmt_raw = e.get("format") or "Movie"
    rec = dict(
        origin="adult",
        original_id=adult_id,
        title=e.get("title") or "",
        subtitle="",
        year=str(e.get("year") or ""),
        meta=e.get("meta") or "",
        character="",
        summary=e.get("summary") or "",
        note=e.get("note") or "",
        provenance=f"Moved from adult screen catalog (#{adult_id})",
        already_married="",
        pregnant_end=e.get("pregnant_end") or "",
        kids_together=e.get("kids_together") or "",
        kids_status=e.get("kids_before") or "",
        evidence=e.get("evidence") or "",
        episodes=[],
        tags=list(e.get("tags") or []),
        fit_note="",
        format=_fmt_key(fmt_raw),
        original_categories=list(e.get("categories") or []),
        categories=[],
        sources=list(e.get("sources") or []),
        youtube_ids=[],
        from_sources=["adult-moved"],
        merged_from=[],
        watch_links=[],
        index_only=False,
        thumbnail="",
        creator="",
        adult="yes",
    )
    tcat = classify_japanese_adult_type(rec)
    orig_cats = [c for c in rec["original_categories"] if c != tcat]
    rec["categories"] = [tcat] + orig_cats
    return rec


def _assign_stable_jav_ids(entries, data_path):
    """Preserve IDs already published in japanese-adult/data.json. New additions get max+1."""
    by_orig, by_exact, by_norm, max_id = {}, {}, {}, 0
    if os.path.exists(data_path):
        try:
            old = json.load(open(data_path, encoding="utf-8"))
            for e in old.get("entries", []):
                eid = int(e["id"])
                if e.get("origin") and e.get("original_id") is not None:
                    by_orig[(e["origin"], int(e["original_id"]))] = eid
                by_exact[(e.get("title"), str(e.get("year") or ""))] = eid
                k = _nk(e.get("title"), e.get("year"))
                if k[0] and k not in by_norm:
                    by_norm[k] = eid
                if eid > max_id:
                    max_id = eid
        except Exception:
            pass
    used = set()
    for e in entries:
        ok = (e.get("origin"), int(e["original_id"])) if e.get("origin") and e.get("original_id") is not None else None
        ek = (e.get("title"), str(e.get("year") or ""))
        nk = _nk(e.get("title"), e.get("year"))
        if ok and ok in by_orig and by_orig[ok] not in used:
            e["id"] = by_orig[ok]
        elif ek in by_exact and by_exact[ek] not in used:
            e["id"] = by_exact[ek]
        elif nk in by_norm and by_norm[nk] not in used:
            e["id"] = by_norm[nk]
        else:
            max_id += 1
            e["id"] = max_id
        used.add(e["id"])


def load_adult_japanese_entries(repo_root):
    """Read adult/entries.json, assign stable adult IDs (matching adult/build.py), and return normalized Japanese adult entries."""
    adult_dir = os.path.join(repo_root, "adult")
    entries_path = os.path.join(adult_dir, "entries.json")
    if not os.path.exists(entries_path):
        return [], {}
    src = json.load(open(entries_path, encoding="utf-8"))
    raw = list(src.get("entries", []))
    raw.sort(key=lambda e: (e["title"].lower(), e.get("year", "")))

    exact, normed, max_id = {}, {}, 0
    for path, is_jav in [
        (os.path.join(adult_dir, "data.json"), False),
        (os.path.join(repo_root, "japanese-adult", "data.json"), True),
    ]:
        if not os.path.exists(path):
            continue
        try:
            for e in json.load(open(path, encoding="utf-8")).get("entries", []):
                if is_jav and e.get("origin") != "adult":
                    continue
                eid = int(e["original_id"] if is_jav else e["id"])
                exact[(e.get("title"), str(e.get("year") or ""))] = eid
                k = _nk(e.get("title"), e.get("year"))
                if k[0] and k not in normed:
                    normed[k] = eid
                if eid > max_id:
                    max_id = eid
        except Exception:
            pass

    used = set()
    jp_norm = []
    for e in raw:
        key = (e.get("title"), str(e.get("year") or ""))
        k = _nk(e.get("title"), e.get("year"))
        if key in exact and exact[key] not in used:
            aid = exact[key]
        elif k in normed and normed[k] not in used:
            aid = normed[k]
        else:
            max_id += 1
            aid = max_id
        used.add(aid)
        if is_japanese_adult_adult(e):
            jp_norm.append(_normalize_adult_entry(e, aid))
    return jp_norm, dict(src.get("categories") or {})


def write_japanese_adult_catalog(main_raw_entries, repo_root, adult_norm_entries=None, cat_label_map=None):
    """Write japanese-adult/data.json and japanese-adult/catalog.js combining main and adult Japanese entries."""
    dest = os.path.join(repo_root, "japanese-adult")
    os.makedirs(dest, exist_ok=True)
    data_path = os.path.join(dest, "data.json")

    if main_raw_entries is None:
        main_norm = []
        if os.path.exists(data_path):
            old = json.load(open(data_path, encoding="utf-8"))
            main_norm = [e for e in old.get("entries", []) if e.get("origin") == "main"]
    else:
        main_norm = [_normalize_main_entry(e) for e in main_raw_entries]

    adult_cat_labels = {}
    if adult_norm_entries is None:
        adult_norm_entries, adult_cat_labels = load_adult_japanese_entries(repo_root)
    else:
        entries_path = os.path.join(repo_root, "adult", "entries.json")
        if os.path.exists(entries_path):
            adult_cat_labels = dict(json.load(open(entries_path, encoding="utf-8")).get("categories") or {})

    labels = dict(TYPE_CAT_LABELS)
    labels.update(adult_cat_labels)
    if cat_label_map:
        labels.update(cat_label_map)
    else:
        main_data_path = os.path.join(repo_root, "data.json")
        if os.path.exists(main_data_path):
            try:
                for c in json.load(open(main_data_path, encoding="utf-8")).get("categories", []):
                    if c.get("key") and c.get("label"):
                        labels.setdefault(c["key"], c["label"])
            except Exception:
                pass

    entries = list(main_norm) + list(adult_norm_entries)
    entries.sort(key=lambda e: (0 if e.get("origin") == "main" else 1, e.get("original_id") or 0, (e.get("title") or "").lower()))
    _assign_stable_jav_ids(entries, data_path)
    entries.sort(key=lambda e: e["id"])

    cc = collections.Counter(c for e in entries for c in (e.get("categories") or []))
    cats = []
    for key, label in TYPE_CAT_LABELS.items():
        if cc.get(key):
            cats.append({"key": key, "label": label, "legend_label": label, "entry_count": cc[key]})
    seen = {c["key"] for c in cats}
    for key, n in cc.most_common():
        if key not in seen:
            lbl = labels.get(key, key)
            cats.append({"key": key, "label": lbl, "legend_label": lbl, "entry_count": n})

    fmt_labels = {
        "movie": "Movie",
        "tv": "TV / OVA",
        "short": "Short",
        "film": "Film",
        "fmt-movie": "Movie",
        "fmt-adult-video": "Adult video",
        "fmt-tv-series": "TV series",
        "fmt-short-film": "Short film",
        "fmt-tv-movie": "TV movie",
        "fmt-web-series": "Web series",
        "fmt-animated-short": "Animated short",
    }
    fmt = collections.Counter(e.get("format") or "movie" for e in entries)
    formats_out = [
        {"key": f, "label": f"{fmt_labels.get(f, f)} ({n})"}
        for f, n in sorted(fmt.items(), key=lambda x: (-x[1], x[0]))
    ]

    type_counts = collections.Counter(e["categories"][0] for e in entries if e.get("categories"))
    n_main = sum(1 for e in entries if e.get("origin") == "main")
    n_adult = sum(1 for e in entries if e.get("origin") == "adult")

    def esc_html(s):
        return (s or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")

    data = {
        "generated": datetime.date.today().isoformat(),
        "description": (
            "Japanese adult titles already marked as adult in the catalog (hardcore-adult category, "
            "adult video format, adult flag, or membership in the adult screen catalog), moved onto "
            "a single dedicated page and removed from the main list. Every record keeps its original "
            "catalog ID, sources, and plot notes."
        ),
        "entry_count": len(entries),
        "from_main_count": n_main,
        "from_adult_count": n_adult,
        "categories": cats,
        "formats": formats_out,
        "entries": entries,
    }
    with open(data_path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.write("\n")

    sections = [
        dict(
            title=c["label"],
            category=c["key"],
            description="",
            notes=[],
            from_sources=["main-moved", "adult-moved"],
            groups=[dict(title="", notes=[], items=[dict(id=e["id"]) for e in entries if c["key"] in (e.get("categories") or [])])],
        )
        for c in cats
    ]
    breakdowns = [
        dict(html=f"<b>{type_counts.get(k, 0)}</b> {esc_html(lbl)}")
        for k, lbl in TYPE_CAT_LABELS.items()
        if type_counts.get(k, 0)
    ] + [
        dict(html=f"<b>{n_main}</b> from main catalog · <b>{n_adult}</b> from adult catalog")
    ]
    C = dict(
        source=dict(
            kicker="JAPANESE ADULT CATALOG (18+): JAV & JAPANESE ADULT RELEASES",
            description=data["description"],
            snapshot_label="Japanese adult snapshot: " + data["generated"],
            snapshot_breakdowns=breakdowns,
            research_notes_html=(
                '<details><summary>How this page is built and what was moved here</summary><div class="note-body">'
                "<p>This page holds Japanese titles that the catalog already marks as adult: Japanese records "
                "from the Adult screen catalog (18+), plus main-catalog Japanese records marked with the "
                "<code>hardcore-adult</code> category, <code>adult video</code> format, or an explicit adult flag. "
                "Mainstream Japanese films, J-dramas, and standard anime remain in the main catalog; non-Japanese "
                "adult titles remain in the Adult screen catalog. The split runs automatically on every build.</p>"
                "</div></details>"
            ),
        ),
        sources=[
            dict(id="main-moved", label="Moved from main hypnosis catalog", kind="local",
                 share_url="../data.json", check=dict(raw_count=n_main), status="live"),
            dict(id="adult-moved", label="Moved from adult screen catalog (18+)", kind="local",
                 share_url="../adult/entries.json", check=dict(raw_count=n_adult), status="live"),
        ],
        entry_count=len(entries),
        categories=cats,
        formats=formats_out,
        entries=entries,
        sections=sections,
        unplaced_entry_ids=[],
    )
    with open(os.path.join(dest, "catalog.js"), "w", encoding="utf-8") as f:
        f.write("window.CATALOG = " + json.dumps(C, ensure_ascii=False, separators=(",", ":")) + ";\n")
        f.write('window.CATALOG_UI = {episodes: "Episodes", married: "Married", kids_status: "Had kids before", summary: "Plot"};\n')

    return len(entries), n_main, n_adult

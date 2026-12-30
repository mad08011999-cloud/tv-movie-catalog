#!/usr/bin/env python3
"""Re-extract the TV and Movie Research Catalog from its muse.ai share pages, merge
the sources, de-duplicate records, and regenerate the static site deterministically.

Usage:  python scripts/sync.py [--out REPO_ROOT]

Local sources (SOURCES entries with a "local" path) are hand-curated JSON files kept in the repo,
e.g. sources/india-catalog.json and sources/worldwide-hypnosis.json. They are read, never scraped or rewritten, and merged like any other
source: a local record that matches an existing title+year (or names one in "match_title"/"match_year") only adds
missing fields, categories and source links; anything else becomes a new record.

Generated (overwritten) files:
  data.json, dedupe_report.json, assets/data.js, assets/style.css,
  original/<source-id>/..., sources/<source-id>.json (cache for optional sources), thumbs/*.jpg
Hand-written (never touched): index.html, assets/app.js, favicon.svg, scripts/*

Pipeline
  1. Every source in SOURCES is rendered in headless Chromium. Its structure is auto-detected:
       "full"  - full catalog page with a global `entries` array and rendered #grid sections
       "index" - title-only index page with a global `categories` array of groups/titles
     Local sources are loaded from their JSON file instead ("local" kind).
  2. Completeness check per source, done on the RAW extraction before any de-duplication:
       full : len(entries) must equal the page's own total (#totalRecordsHeading)
       index: number of title items must equal the page's own "N named catalog entries shown"
              count and the number of rendered cards
     A required source that fails aborts the run (nothing is written). An optional source that fails
     falls back to its last good snapshot in sources/<id>.json (or is skipped if none exists).
  3. De-duplication by normalized title key + year (see dedupe()).
     Explicit merges for duplicates that title+year cannot catch live in sources/merge-rules.json (see
     apply_merge_rules()); the absorbed card's ID is retired and no other ID shifts. A local record may name
     "override_fields" to take precedence for those optional fields (see overrides()); opposite definite
     pregnancy / kids / marriage values that no record resolves are listed on the card's source-conflict line.
     Curated removals live in sources/exclusions.json (see apply_exclusions()): the card is dropped on every run
     (also when a source scraped from muse.ai lists it again) and its ID is retired.
  4. Sections, categories and notes are merged; files are written.

Unchanged source content produces byte-identical output (no git diff).
"""
import inspect
import argparse, asyncio, json, os, re, shutil, sys, unicodedata, urllib.request
from collections import defaultdict
from bs4 import BeautifulSoup
from playwright.async_api import async_playwright

SOURCES = [
    {"id": "xla62ucxbx02u5", "label": "Full catalog",
     "url": "https://muse.ai/s/tv-and-movie-research-catalog-xla62ucxbx02u5", "required": True},
    {"id": "ig6qlxqxoxvcxla", "label": "Title index",
     "url": "https://muse.ai/s/tv-and-movie-research-catalog-ig6qlxqxoxvcxla", "required": False},
    # hand-curated records kept in the repo (not scraped); merged into the existing categories
    {"id": "india-catalog", "label": "India-only research additions", "local": "sources/india-catalog.json",
     "required": False},
    {"id": "worldwide-hypnosis", "label": "Worldwide female-hypnosis research", "local": "sources/worldwide-hypnosis.json",
     "required": False},
    {"id": "hypnotized-love", "label": "Worldwide hypnotized-to-love research", "local": "sources/hypnotized-love.json",
     "required": False},
    {"id": "devil-deal-hypnosis", "label": "Devil's deal + pregnancy (hypnotized) research",
     "local": "sources/devil-deal-hypnosis.json", "required": False},
    {"id": "pregnant-intimacy", "label": "Pregnant-character intimacy research", "local": "sources/pregnant-intimacy.json",
     "required": False},
    {"id": "occult-pregnancy-nearmiss", "label": "Occult pregnancy + trance near-misses",
     "local": "sources/occult-pregnancy-nearmiss.json", "required": False},
    {"id": "rich-wife-hypnosis", "label": "Rich woman / wife hypnotized for gain",
     "local": "sources/rich-wife-hypnosis.json", "required": False},
    {"id": "agegap-marriage", "label": "Young wife, older / rich husband research",
     "local": "sources/agegap-marriage.json", "required": False},
    {"id": "older-man-hypnosis", "label": "Young woman hypnotized by an older / rich man",
     "local": "sources/older-man-hypnosis.json", "required": False},
    {"id": "hypno-intimacy", "label": "Hypnotized woman intimate with the hypnotist research",
     "local": "sources/hypno-intimacy.json", "required": False},
    {"id": "mother-kids-hypnosis", "label": "Mother hypnotized in front of her children",
     "local": "sources/mother-kids-hypnosis.json", "required": False},
    {"id": "hypno-leftovers", "label": "Hypnosis / mind-control leads left out of the hypno-intimacy pass",
     "local": "sources/hypno-leftovers.json", "required": False},
    {"id": "field-fixes", "label": "Card field fixes (conflicting pregnancy / kids / marriage values)",
     "local": "sources/field-fixes.json", "required": False},
    {"id": "hypnosis-assault", "label": "Hypnotized woman sexually assaulted under hypnosis",
     "local": "sources/hypnosis-assault.json", "required": False},
    {"id": "mom-pregnancy", "label": "Mother with children gets pregnant (husband, new partner or lover)",
     "local": "sources/mom-pregnancy.json", "required": False},
    {"id": "hypnosis-assault-loose", "label": "Hypnosis-assault research — loose-fit additions",
     "local": "sources/hypnosis-assault-loose.json", "required": False},
    {"id": "kids-pregnant-again", "label": "Parents with children get pregnant again",
     "local": "sources/kids-pregnant-again.json", "required": False},
    {"id": "stepfamily-pregnancy-nov7", "label": "Stepfamily / new-partner pregnancy (Nov 7)",
     "local": "sources/stepfamily-pregnancy-nov7.json", "required": False},
    {"id": "lesbian-pregnancy", "label": "Lesbian couple pregnancy research",
     "local": "sources/lesbian-pregnancy.json", "required": False},
    {"id": "royal-hypnosis", "label": "Queen/princess hypnotized for marriage or the throne",
     "local": "sources/royal-hypnosis.json", "required": False},
    {"id": "royal-hypnosis-loose", "label": "Queen/princess hypnotized — loose-fit and leftover leads",
     "local": "sources/royal-hypnosis-loose.json", "required": False},
    {"id": "mainstream-erotic", "label": "Mainstream erotic / R-rated research",
     "local": "sources/mainstream-erotic.json", "required": False},
    {"id": "open-sites-hypnosis", "label": "Open-site hypnosis / mind-control sweep",
     "local": "sources/open-sites-hypnosis.json", "required": False},
    {"id": "hypnotized-marriage", "label": "Hypnotised-marriage research",
     "local": "sources/hypnotized-marriage.json", "required": False},
    {"id": "no-link-additions", "label": "No-link additions + adult/erotic pass",
     "local": "sources/no-link-additions.json", "required": False},
    {"id": "hypno-sweep-oct9", "label": "Worldwide hypnosis sweep (9 Oct 2026)",
     "local": "sources/hypno-sweep-oct9.json", "required": False},
    {"id": "savdhaan-santham-oct9", "label": "Savdhaan India / Shantham Papam follow-up (9 Oct 2026)",
     "local": "sources/savdhaan-santham-oct9.json", "required": False},
    {"id": "widow-divorcee-oct14", "label": "Widowed / divorced woman hypnosis sweep (14 Oct 2026)",
     "local": "sources/widow-divorcee-oct14.json", "required": False},
    {"id": "round2", "label": "Round 2 — worldwide deep search incl. vertical series and shorts",
     "local": "sources/round2.json", "required": False},
    {"id": "round3", "label": "Round 3 — vertical-series / microdrama deep search",
     "local": "sources/round3.json", "required": False},
    {"id": "widow-remarry", "label": "Widow/divorcee remarries & pregnant again",
     "local": "sources/widow-remarry.json", "required": False},
    {"id": "widow-divorcee-oct14b", "label": "Widowed / divorced woman hypnosis sweep round 2 (14 Oct 2026)",
     "local": "sources/widow-divorcee-oct14b.json", "required": False},
    {"id": "recheck-oct14", "label": "Cross-bot recheck + new/missing sweep incl. vertical shorts (14 Oct 2026)",
     "local": "sources/recheck-oct14.json", "required": False},
    {"id": "indian-langs-oct14", "label": "Indian-languages female hypnosis sweep (14 Oct 2026)",
     "local": "sources/indian-langs-oct14.json", "required": False},
    {"id": "fanwiki-screen-oct14", "label": "Fan-wiki screen + Indian-languages sweep 2 (14 Oct 2026)",
     "local": "sources/fanwiki-screen-oct14.json", "required": False},
    {"id": "telugu-deep-oct15", "label": "Telugu deep sweep (15 Oct 2026)",
     "local": "sources/telugu-deep-oct15.json", "required": False},
    {"id": "new-angles-oct15", "label": "New-angles sweep (15 Oct 2026)",
     "local": "sources/new-angles-oct15.json", "required": False},
    {"id": "recap-imdb-oct15", "label": "Telugu recaps / dubbed / IMDb keywords (15 Oct 2026)",
     "local": "sources/recap-imdb-oct15.json", "required": False},
    {"id": "official-yt-oct15", "label": "Official channel episodes (15 Oct 2026)",
     "local": "sources/official-yt-oct15.json", "required": False},
    {"id": "streaming-oct15", "label": "Streaming-service catalog pages (15 Oct 2026)",
     "local": "sources/streaming-oct15.json", "required": False},
    {"id": "indian-parallel-oct15", "label": "Indian web-sources parallel sweep (15 Oct 2026)",
     "local": "sources/indian-parallel-oct15.json", "required": False},
    {"id": "hypnotized-female-oct15", "label": "Female hypnotized sweep — Indonesia first, then worldwide (15 Oct 2026)",
     "local": "sources/hypnotized-female-oct15.json", "required": False},
    {"id": "indonesia-sinetron-oct15", "label": "Indonesian sinetron / FTV deep pass (15 Oct 2026)",
     "local": "sources/indonesia-sinetron-oct15.json", "required": False},
    {"id": "hypno-turkey-oct15", "label": "Turkish female-hypnosis sweep (15 Oct 2026)",
     "local": "sources/hypno-turkey-oct15.json", "required": False},
    {"id": "kr-cn-hypnosis", "label": "Korean / Chinese / TW / HK female-hypnosis research",
     "local": "sources/kr-cn-hypnosis.json", "required": False},
    {"id": "wife-hypnosis-oct15", "label": "Wife hypnotized sweep (15 Oct 2026)",
     "local": "sources/wife-hypnosis-oct15.json", "required": False},
    {"id": "kr-cn-hypnosis-r2", "label": "KR/CN/TW/HK female-hypnosis research, round 2",
     "local": "sources/kr-cn-hypnosis-r2.json", "required": False},
    {"id": "belly-kissed-kids", "label": "Pregnant belly touched / kissed / talked to by kids",
     "local": "sources/belly-kissed-kids.json", "required": False},
    {"id": "female-wife-scenes-oct15", "label": "Female / wife hypnosis scenes sweep (15 Oct 2026)",
     "local": "sources/female-wife-scenes-oct15.json", "required": False},
    {"id": "youtube-sweep-oct15", "label": "YouTube-led worldwide sweep (15 Oct 2026)",
     "local": "sources/youtube-sweep-oct15.json", "required": False},
    {"id": "gap-check-vertical-oct15", "label": "Gap-check: vertical series / microdramas (15 Oct 2026)",
     "local": "sources/gap-check-vertical-oct15.json", "required": False},
    {"id": "adult-fanmade-oct15", "label": "Hardcore / adult and fan-made / roleplay listings (15 Oct 2026)",
     "local": "sources/adult-fanmade-oct15.json", "required": False},
    {"id": "deep-gap-oct15", "label": "Deep gap-check across catalog topics (15 Oct 2026)",
     "local": "sources/deep-gap-oct15.json", "required": False},
    {"id": "youtube-deep-oct15", "label": "YouTube deep sweep (15 Oct 2026)",
     "local": "sources/youtube-deep-oct15.json", "required": False},
    {"id": "pregnant-yt-oct15", "label": "Adult pregnancy sweep via YouTube (15 Oct 2026)",
     "local": "sources/pregnant-yt-oct15.json", "required": False},
    {"id": "pregnancy-yt-oct15", "label": "Pregnancy storylines YouTube sweep (15 Oct 2026)",
     "local": "sources/pregnancy-yt-oct15.json", "required": False},
    {"id": "hypnosis-yt-oct15", "label": "Female hypnosis YouTube sweep (15 Oct 2026)",
     "local": "sources/hypnosis-yt-oct15.json", "required": False},
    {"id": "youtube-india-oct15", "label": "Indian-media YouTube deep sweep (15 Oct 2026)",
     "local": "sources/youtube-india-oct15.json", "required": False},
    {"id": "deep-refresh-oct18", "label": "Deep refresh across all catalog topics (18 Oct 2026)",
     "local": "sources/deep-refresh-oct18.json", "required": False},
    {"id": "weekly-oct19", "label": "Weekly sweep (19 Oct 2026)",
     "local": "sources/weekly-oct19.json", "required": False},
    {"id": "deep-oct20", "label": "Deep round (20 Oct 2026)",
     "local": "sources/deep-oct20.json", "required": False},
    {"id": "deep-oct24", "label": "Deep round (24 Oct 2026)",
     "local": "sources/deep-oct24.json", "required": False},
    {"id": "hypno-india-oct24", "label": "Indian-media female-hypnosis max-list sweep (24 Oct 2026)",
     "local": "sources/hypno-india-oct24.json", "required": False},
    {"id": "hypnosis-imdb-list-oct24", "label": "IMDb list: Hypnotized Women in TV and Film (24 Oct 2026)",
     "local": "sources/hypnosis-imdb-list-oct24.json", "required": False},
    {"id": "hypnosis-deep-oct25", "label": "Deep multilingual Wikipedia plot crawl (25 Oct 2026)",
     "local": "sources/hypnosis-deep-oct25.json", "required": False},
    {"id": "hypnosis-deep-oct25b", "label": "Deep multilingual Wikipedia plot crawl, batch 2 (25 Oct 2026)",
     "local": "sources/hypnosis-deep-oct25b.json", "required": False},
    {"id": "hypno-pregnant-yt-oct25", "label": "Visibly-pregnant hypnotised women, YouTube-led worldwide sweep (25 Oct 2026)",
     "local": "sources/hypno-pregnant-yt-oct25.json", "required": False},
    {"id": "pregnant-intimate-oct25", "label": "Pregnant adult characters — sex / intimate scenes (25 Oct 2026)",
     "local": "sources/pregnant-intimate-oct25.json", "required": False},
    {"id": "pregnant-scenes-oct25", "label": "Pregnant-character sex-scene sweep (25 Oct 2026)",
     "local": "sources/pregnant-scenes-oct25.json", "required": False},
    {"id": "hypnosis-deep-oct25c", "label": "VNDB + TV Tropes mind-control sweep, batch 3 (25 Oct 2026)",
     "local": "sources/hypnosis-deep-oct25c.json", "required": False},
    {"id": "hypno-kids-witness-oct25", "label": "Female hypnotized with children present, any video media + YouTube (Oct 2026)",
     "local": "sources/hypno-kids-witness-oct25.json", "required": False},
    {"id": "imdb-pregnant-oct25", "label": "IMDb parents-guide pregnant sex-scene check (25 Oct 2026)",
     "local": "sources/imdb-pregnant-oct25.json", "required": False},
    {"id": "pregnant-intimate-imdb-oct25", "label": "Pregnant intimate scenes — IMDb keyword follow-up (25 Oct 2026)",
     "local": "sources/pregnant-intimate-imdb-oct25.json", "required": False},
    {"id": "hypno-kids-witness-unverified-oct25", "label": "Female hypnotized, child presence unverified: loose fits re-added (Oct 2026)",
     "local": "sources/hypno-kids-witness-unverified-oct25.json", "required": False},
    {"id": "hypnosis-imdb-list-full-oct25", "label": "IMDb list: new cards from the full CSV (25 Oct 2026)",
     "local": "sources/hypnosis-imdb-list-full-oct25.json", "required": False},
    {"id": "deep-refresh-oct30", "label": "Deep refresh across all criteria (30 Oct 2026)",
     "local": "sources/deep-refresh-oct30.json", "required": False},
    {"id": "deep-refresh-nov04", "label": "Deep refresh across all criteria (4 Nov 2026)",
     "local": "sources/deep-refresh-nov04.json", "required": False},
    {"id": "hypnosis-bestsimilar-nov5", "label": "BestSimilar tag: hypnosis (5 Nov 2026)",
     "local": "sources/hypnosis-bestsimilar-nov5.json", "required": False},
    {"id": "vertical-hypnosis-nov6", "label": "Worldwide adult-female hypnosis Nov 6", "local": "sources/vertical-hypnosis-nov6.json", "required": True},
    {"id": "vertical-hypnosis-nov6-r2", "label": "AI-inclusive worldwide hypnosis Nov 6 round 2", "local": "sources/vertical-hypnosis-nov6-r2.json", "required": True},
    {"id": "vertical-hypnosis-nov6-r3", "label": "Worldwide hypnosis Nov6 round3", "local": "sources/vertical-hypnosis-nov6-r3.json", "required": True},
    {"id": "vertical-hypnosis-nov6-r4", "label": "Worldwide hypnosis Nov6 round4", "local": "sources/vertical-hypnosis-nov6-r4.json", "required": True},
    {"id": "vertical-hypnosis-nov6-r5", "label": "Worldwide hypnosis Nov6 round5", "local": "sources/vertical-hypnosis-nov6-r5.json", "required": True},
    {"id": "vertical-hypnosis-nov6-r6", "label": "Worldwide hypnosis Nov6 round6", "local": "sources/vertical-hypnosis-nov6-r6.json", "required": True},
    {"id": "hypnosis-repeat-pregnancy-nov7", "label": "Adult mother mind-control and subsequent pregnancy chronology Nov7", "local": "sources/hypnosis-repeat-pregnancy-nov7.json", "required": True},
    {"id": "vertical-hypnosis-nov6-r7", "label": "Worldwide hypnosis Nov6 round7", "local": "sources/vertical-hypnosis-nov6-r7.json", "required": True},
    {"id": "vertical-pregnant-again-nov07", "label": "Vertical series — pregnant again (7 Nov 2026)", "local": "sources/vertical-pregnant-again-nov07.json", "required": True},
    {"id": "pdf-hypnosis-sweeps-nov08", "label": "Hypnosis sweeps from PDFs (8 Nov 2026)", "local": "sources/pdf-hypnosis-sweeps-nov08.json", "required": True},
    {"id": "weekly-nov09", "label": "Weekly sweep (9 Nov 2026)", "local": "sources/weekly-nov09.json", "required": True},
    {"id": "vashikaran-nov11", "label": "Vashikaran deep search (11 Nov 2026)", "local": "sources/vashikaran-nov11.json", "required": True},
    {"id": "deep-refresh-nov11", "label": "Deep refresh across all criteria (11 Nov 2026)",
     "local": "sources/deep-refresh-nov11.json", "required": False},
    {"id": "hypnosis-nov11", "label": "All-media female hypnosis deep search (11 Nov 2026)", "local": "sources/hypnosis-nov11.json", "required": True},
    {"id": "saimin-sweep-nov11", "label": "Saimin / hypnosis sweep (11 Nov 2026)", "local": "sources/saimin-sweep-nov11.json", "required": True},
    {"id": "pregnant-intimacy-nov11", "label": "Pregnant-character intimacy deep search (11 Nov 2026)", "local": "sources/pregnant-intimacy-nov11.json", "required": False},
    {"id": "partner-hypnosis-nov11", "label": "Hypnotized by her own partner / husband (11 Nov 2026)",
     "local": "sources/partner-hypnosis-nov11.json", "required": True},
    {"id": "deep-refresh-nov12", "label": "Deep refresh across all criteria (12 Nov 2026)",
     "local": "sources/deep-refresh-nov12.json", "required": False},
    {"id": "hypno-sex-nov12", "label": "Hypnotized woman has sex — all-media search (12 Nov 2026)",
     "local": "sources/hypno-sex-nov12.json", "required": True},
    {"id": "deep-refresh-nov12-cont", "label": "Deep refresh across all criteria (12 Nov 2026), continuation",
     "local": "sources/deep-refresh-nov12-cont.json", "required": False},
    {"id": "therapist-hypnosis-nov12", "label": "Hypnotized by her therapist (12 Nov 2026)",
     "local": "sources/therapist-hypnosis-nov12.json", "required": True},
    {"id": "husband-hypnosis-nov12", "label": "Hypnotized by her own husband — all-media search (12 Nov 2026)",
     "local": "sources/husband-hypnosis-nov12.json", "required": True},
    {"id": "deep-refresh-nov13", "label": "Deep refresh across all criteria (13 Nov 2026), including AI-generated works",
     "local": "sources/deep-refresh-nov13.json", "required": False},
    {"id": "weekly-nov16", "label": "Weekly sweep (16 Nov 2026)", "local": "sources/weekly-nov16.json", "required": True},
    {"id": "deep-refresh-nov16", "label": "Deep refresh across all criteria (16 Nov 2026), including AI-generated works",
     "local": "sources/deep-refresh-nov16.json", "required": False},
    {"id": "deep-refresh-nov17", "label": "Deep refresh across all criteria (17 Nov 2026), including AI-generated works",
     "local": "sources/deep-refresh-nov17.json", "required": False},
    {"id": "deep-refresh-nov19", "label": "Deep refresh across all criteria (19 Nov 2026), including AI-generated works",
     "local": "sources/deep-refresh-nov19.json", "required": False},
    {"id": "partner-hypnosis-nov19", "label": "Hypnotized by her own partner / husband — 19 Nov 2026 follow-up",
     "local": "sources/partner-hypnosis-nov19.json", "required": True},
    {"id": "partner-hypnosis-nov19b", "label": "Hypnotized by her own partner — worldwide sweep, part B (19 Nov 2026)",
     "local": "sources/partner-hypnosis-nov19b.json", "required": False},
    {"id": "deep-refresh-nov19-b", "label": "Deep refresh (19 Nov 2026), part B: hypnotized and pregnant (again), adult store listings",
     "local": "sources/deep-refresh-nov19-b.json", "required": False},
    {"id": "partner-hypnosis-nov19c", "label": "Hypnotized by her own partner — worldwide deep follow-up, part C (19 Nov 2026)",
     "local": "sources/partner-hypnosis-nov19c.json", "required": True},
    {"id": "deep-refresh-nov19-pregnant-partner", "label": "Pregnant woman controlled by her partner (19 Nov 2026)",
     "local": "sources/deep-refresh-nov19-pregnant-partner.json", "required": False},
    {"id": "widow-hypnotized-marriage-nov19", "label": "Widow hypnotized into marriage — worldwide sweep (19 Nov 2026)",
     "local": "sources/widow-hypnotized-marriage-nov19.json", "required": False},
    {"id": "deep-refresh-nov19-c", "label": "Deep refresh (19 Nov 2026), part C: pregnant woman hypnotized by her own partner, Asia",
     "local": "sources/deep-refresh-nov19-c.json", "required": False},
    {"id": "belly-kiss-nov19", "label": "Pregnant belly kissed by partner or kids — worldwide sweep (19 Nov 2026)", "local": "sources/belly-kiss-nov19.json", "required": False},
    {"id": "belly-kiss-nov21", "label": "Pregnant belly kissed by partner or kids — worldwide sweep part 2 (21 Nov 2026)", "local": "sources/belly-kiss-nov21.json", "required": False},
    {"id": "weekly-nov23", "label": "Weekly sweep (23 Nov 2026)", "local": "sources/weekly-nov23.json", "required": True},
    {"id": "deep-refresh-nov25", "label": "Deep refresh across all criteria (25 Nov 2026), including AI-generated works",
     "local": "sources/deep-refresh-nov25.json", "required": False},
    {"id": "female-hypnosis-nov25", "label": "Female hypnosis focused sweep (25 Nov 2026), all media including AI-generated works",
     "local": "sources/female-hypnosis-nov25.json", "required": False},
    {"id": "hypnotic-healing-similar-nov25", "label": "Erotic adult hypnosis similar to Hypnotic Healing (25 Nov 2026)", "local": "sources/hypnotic-healing-similar-nov25.json", "required": True},
    {"id": "remarried-announce-nov25", "label": "Remarried / re-partnered parent announces a pregnancy to their kid (25 Nov 2026)",
     "local": "sources/remarried-announce-nov25.json", "required": False},
    {"id": "wife-hypno-partner-nov25", "label": "Female hypnotized / mind-controlled by her own partner — PH/ID + worldwide (25 Nov 2026)",
     "local": "sources/wife-hypno-partner-nov25.json", "required": False},
    {"id": "partner-hypnosis-discovery-t64u", "label": "Partner hypnosis discovery t64u — Le Système Ribadier 2008 (25 Nov 2026)", "local": "sources/partner-hypnosis-discovery-t64u.json", "required": True},
    {"id": "worldwide-hypnosis-discovery-nov25", "label": "Worldwide hypnosis discovery Nov 2026 (t66u–t68u) — Mahkum 2025, Komisarz Alex 2013, Hipnoza 1966 & 1987", "local": "sources/worldwide-hypnosis-discovery-nov25.json", "required": True},
    {"id": "widow-divorced-dec06", "label": "Widowed / divorced woman hypnotized — all-media pass (6 Dec 2026)", "local": "sources/widow-divorced-dec06.json", "required": True},
    {"id": "widow-divorced-dec07", "label": "Widowed / divorced woman hypnotized — second pass (7 Dec 2026)", "local": "sources/widow-divorced-dec07.json", "required": True},
    {"id": "widow-divorced-dec07b", "label": "Widowed / divorced woman hypnotized — third pass (7 Dec 2026)", "local": "sources/widow-divorced-dec07b.json", "required": True},
    {"id": "married-marriage-pregnancy-dec07", "label": "Married / hypnotized into marriage / hypnotized pregnancy — all-media pass (7 Dec 2026)", "local": "sources/married-marriage-pregnancy-dec07.json", "required": True},
    {"id": "stepfather-mother-dec07", "label": "Stepfather hypnotizes / controls mother — all-media pass (7 Dec 2026)", "local": "sources/stepfather-mother-dec07.json", "required": True},
    {"id": "stepfather-mother-dec07b", "label": "Stepfather controls mother through magic — second pass (7 Dec 2026)", "local": "sources/stepfather-mother-dec07b.json", "required": True},
    {"id": "bed-hypnosis-nov26", "label": "Hypnotized in bed — all-media search (26 Nov 2026)", "local": "sources/bed-hypnosis-nov26.json", "required": True},
    {"id": "forced-female-hypnosis-nov26", "label": "Forced female hypnosis discovery Nov 2026 (t69u) — 4 titles: Shirokuro 2020, Goblin 2016, Sirr al-Amira 1949, حين ينقلب السحر على الساحر 2025", "local": "sources/forced-female-hypnosis-nov26.json", "required": True},
    {"id": "fandom-hypnosis-nov26", "label": "Themed TV Episodes wiki — hypnosis (26 Nov 2026)", "local": "sources/fandom-hypnosis-nov26.json", "required": True},
    {"id": "female-hypno-nov26", "label": "Adult female hypnotized — PH/ID first + worldwide gap check (26 Nov 2026, t88u/t91u)", "local": "sources/female-hypno-nov26.json", "required": False},
    {"id": "weekly-nov30", "label": "Weekly sweep (30 Nov 2026)", "local": "sources/weekly-nov30.json", "required": True},
    {"id": "deep-refresh-nov30", "label": "Deep search across every main-catalog category (30 Nov 2026), all video media including YouTube and AI-generated works",
     "local": "sources/deep-refresh-nov30.json", "required": False},
    {"id": "deep-refresh-nov30b", "label": "Second deep search across every main-catalog category (30 Nov 2026, pass b), all video media including YouTube and AI-generated works; alternate terms and languages",
     "local": "sources/deep-refresh-nov30b.json", "required": False},
    {"id": "muse-share-nov30", "label": "Muse.ai ig6qlxqxoxvcxla share import (30 Nov 2026): copy missing titles, merge sources/plots/episodes/categories, research missing plots",
     "local": "sources/muse-share-nov30.json", "required": False},
    {"id": "muse-share-nov30-research", "label": "Muse.ai ig6qlxqxoxvcxla share research follow-up (30 Nov 2026): fill missing plots/episodes, merge former holds, add sourced new titles",
     "local": "sources/muse-share-nov30-research.json", "required": False},
    {"id": "deep-dec01", "label": "Deep search across every main-catalog category, grouped by theme (1 Dec 2026), all video media including YouTube, vertical and AI-generated works",
     "local": "sources/deep-dec01.json", "required": False},
    {"id": "deep-dec06", "label": "Deep search across every main-catalog category, grouped by theme (6 Dec 2026), all video media including YouTube, vertical and AI-generated works",
     "local": "sources/deep-dec06.json", "required": False},    {"id": "muse-import-dec06", "label": "Muse.ai ig6qlxqxoxvcxla share import (6 Dec 2026): titles on the live share not yet in the catalog",
     "local": "sources/muse-import-dec06.json", "required": True},
    {"id": "plotfill-dec08", "label": "Plot-line fill for cards with missing or placeholder plots (8 Dec 2026)", "local": "sources/plotfill-dec08.json", "required": True},
    {"id": "muse-dec08", "label": "Muse.ai ig6qlxqxoxvcxla share import (8 Dec 2026): titles on the live share not yet in the catalog", "local": "sources/muse-dec08.json", "required": True},
    {"id": "deep-cats-dec08", "label": "Deep search of every category, worldwide (8 Dec 2026)", "local": "sources/deep-cats-dec08.json", "required": True},
    {"id": "indian-dec08", "label": "Indian movies & serials: hypnosis / vashikaran / black-magic control (8 Dec 2026)", "local": "sources/indian-dec08.json", "required": True},
    {"id": "husband-hypno-dec08", "label": "Husband hypnotizes his wife: movies, any language (8 Dec 2026)", "local": "sources/husband-hypno-dec08.json", "required": False},
    {"id": "husband-hypno-series-dec08", "label": "Husband hypnotizes his wife: series, serials, shorts and AI media (8 Dec 2026)", "local": "sources/husband-hypno-series-dec08.json", "required": False},
    {"id": "husband-hypno-2000s-dec08", "label": "Husband hypnotizes his wife: 2000s to present, all formats (8 Dec 2026)", "local": "sources/husband-hypno-2000s-dec08.json", "required": False},
    {"id": "muse-dec11", "label": "Muse.ai ig6qlxqxoxvcxla share import (11 Dec 2026): titles on the live share not yet in the catalog", "local": "sources/muse-import-dec11.json", "required": True},
    {"id": "mothers-dec11", "label": "Worldwide search: mother with child hypnotized & mother pregnant again (11 Dec 2026)", "local": "sources/mothers-dec11.json", "required": True},
    {"id": "muse-dec13", "label": "Muse.ai ig6qlxqxoxvcxla share import (13 Dec 2026): titles on the live share not yet in the catalog", "local": "sources/muse-import-dec13.json", "required": True},
    {"id": "muse-enrich-dec13", "label": "Plot & season/episode enrichment from Muse.ai share (13 Dec 2026)", "local": "sources/muse-enrich-dec13.json", "required": True},
    {"id": "imdb-ls099930129-dec13", "label": "IMDb list ls099930129 re-check (13 Dec 2026): titles on the list not yet in the catalog", "local": "sources/imdb-ls099930129-dec13.json", "required": True},
    {"id": "weekly-dec14", "label": "Weekly sweep (14 Dec 2026)", "local": "sources/weekly-dec14.json", "required": True},
    {"id": "indian-dec15", "label": "Indian movies & serials follow-up (15 Dec 2026)", "local": "sources/indian-dec15.json", "required": True},
    {"id": "deep-cats-dec15", "label": "Deep category search (15 Dec 2026): all dropdown categories, worldwide", "local": "sources/deep-cats-dec15.json", "required": True},
    {"id": "muse-import-dec17", "label": "muse.ai share import (17 Dec 2026)", "local": "sources/muse-import-dec17.json", "required": True},
    {"id": "failed-hypnosis-dec17", "label": "Attempted but failed hypnosis (17 Dec 2026)", "local": "sources/failed-hypnosis-dec17.json", "required": True},
    {"id": "reconsidered-dec17", "label": "Reconsidered titles (17 Dec 2026)", "local": "sources/reconsidered-dec17.json", "required": True},
    {"id": "deep-themes-dec17", "label": "Deep themes search (17 Dec 2026): pregnant by older man, sex while pregnant/hypnotised, older-man romance", "local": "sources/deep-themes-dec17.json", "required": True},
    {"id": "deep-themes-loose-dec17", "label": "Deep themes loose fits (17 Dec 2026): approved drops added as loose fit", "local": "sources/deep-themes-loose-dec17.json", "required": True},
    {"id": "weekly-dec21", "label": "Weekly sweep (21 Dec 2026)", "local": "sources/weekly-dec21.json", "required": True},
    {"id": "deep-cats-dec22", "label": "Deep category search (22 Dec 2026): all dropdown categories, worldwide + YouTube/TikTok/IG/AI", "local": "sources/deep-cats-dec22.json", "required": True},
    {"id": "deep-cats-dec23", "label": "Deep category search (23 Dec 2026): parallel sweep across all dropdown categories, worldwide + YouTube/TikTok/IG/AI", "local": "sources/deep-cats-dec23.json", "required": True},
    {"id": "muse-import-dec23", "label": "Muse.ai ig6qlxqxoxvcxla share import (23 Dec 2026): titles on the live share not yet in the catalog", "local": "sources/muse-import-dec23.json", "required": True},
    {"id": "deep-cats-dec23b", "label": "Deep category search (23 Dec 2026, Round 5): parallel sweep across all dropdown categories, worldwide + YouTube/TikTok/IG/AI", "local": "sources/deep-cats-dec23b.json", "required": True},
    {"id": "deep-themes-dec23", "label": "Deep 11-theme search (23 Dec 2026): money pregnancy, hypnotized marriage/bride/ex, pregnant sex, older-man intimacy, adult stepmother/stepson", "local": "sources/deep-themes-dec23.json", "required": True},
    {"id": "deep-themes-dec23b", "label": "Deep 11-theme search Round 2 (23 Dec 2026): untapped markets, classic/Euro cinema, TV episodes, verticals & adult studios", "local": "sources/deep-themes-dec23b.json", "required": True},
    {"id": "deep-cats-dec23c", "label": "Deep category search (23 Dec 2026, Round 6): parallel sweep across all dropdown categories, worldwide + YouTube/TikTok/IG/AI (excluding Japanese adult per user rule)", "local": "sources/deep-cats-dec23c.json", "required": True},
    {"id": "weekly-dec28", "label": "Weekly sweep (28 Dec 2026)", "local": "sources/weekly-dec28.json", "required": True},
    {"id": "deep-pregnant-romance-dec28", "label": "Deep search (28 Dec 2026): pregnant character sex / lovemaking / romance scenes, worldwide films, TV, verticals & adult", "local": "sources/deep-pregnant-romance-dec28.json", "required": True},
    {"id": "deep-pregnant-hypnotized-dec28", "label": "Deep search (28 Dec 2026): visibly pregnant character hypnotized, worldwide films, TV, serials, verticals & adult", "local": "sources/deep-pregnant-hypnotized-dec28.json", "required": True},
    {"id": "deep-pregnant-hypnotized-dec28b", "label": "Deep search Round 2 (28 Dec 2026): visibly pregnant character hypnotized, worldwide films, TV, serials, verticals & adult", "local": "sources/deep-pregnant-hypnotized-dec28b.json", "required": True},
    {"id": "muse-import-dec30", "label": "Muse.ai ig6qlxqxoxvcxla share import (30 Dec 2026): titles dropped by mistake as already in catalog, added because they are not duplicates", "local": "sources/muse-import-dec30.json", "required": True},
    {"id": "deep-refresh-dec30", "label": "Deep refresh across all criteria (30 Dec 2026): amnesia/deception, polygamy, rich-husband marriages", "local": "sources/deep-refresh-dec30.json", "required": True},
    {"id": "female-hypno-worldwide-dec30", "label": "Adult female hypnotized worldwide (30 Dec 2026): gap-list screening and PH/ID, Malay, Thai, Korean, Chinese, Japanese adult and vertical/AI passes", "local": "sources/female-hypno-worldwide-dec30.json", "required": True},
    {"id": "female-hypno-worldwide-dec30b", "label": "Adult female hypnotized worldwide (30 Dec 2026): second pass across film databases and adult catalogs", "local": "sources/female-hypno-worldwide-dec30b.json", "required": True},
    {"id": "rerun-dec30-verticals", "label": "Rerun of all past research (30 Dec 2026): verticals, streaming scans, cults, memory loss, forced marriage/polygamy, non-English, Muse, adult page", "local": "sources/rerun-dec30-verticals.json", "required": True},
    {"id": "rerun-dec30-pregnancy", "label": "Rerun-all-research deep search (30 Dec 2026), pregnancy slice: pregnancy comedy, surrogacy/IVF, fake pregnancy exposed, gender reveal, high-risk pregnancy, rich-husband pregnancies and pregnancy verticals", "local": "sources/rerun-dec30-pregnancy.json", "required": True},
    {"id": "rerun-dec30-hypnosis", "label": "Rerun of all research (30 Dec 2026): female hypnosis, spells and control", "local": "sources/rerun-dec30-hypnosis.json", "required": True},
    {"id": "rerun-dec30-hypnosis2", "label": "Rerun of all research (30 Dec 2026): female hypnosis, spells and control — second batch", "local": "sources/rerun-dec30-hypnosis2.json", "required": True},
    {"id": "rerun-dec30-pregnancy2", "label": "Rerun-all-research deep search (30 Dec 2026), pregnancy slice part 2: remarriage, rich wives, rich husbands and paid pregnancies", "local": "sources/rerun-dec30-pregnancy2.json", "required": True},
]
CONTENT_HOST = "metaaiusercontent.com"
UA = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/124.0 Safari/537.36")
HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
from japanese_adult import is_japanese_adult_main, write_japanese_adult_catalog
YT = re.compile(r"(?:youtube\.com/watch\?v=|youtu\.be/|youtube\.com/embed/|youtube\.com/shorts/)([\w-]{11})")

# Section headings on the full catalog whose text differs from the category label.
SECTION_KEYS = {
    "Pregnant woman hypnotized / mind-controlled — adult context & rating evidence": "adult-pregnancy",
    "Wife / female character forcibly hypnotized to obey": "forced-obedience",
    "Female hypnotized / mind-controlled by husband, boyfriend, ex-husband or ex-boyfriend": "partner-control",
    "Husband / boyfriend hires a third party to hypnotize / mind-control his wife / girlfriend": "partner-commissioned",
    "Mother hypnotized / mind-controlled by current husband or boyfriend": "mom-partner-control",
    "Wife hypnotized / mind-controlled / possessed by her husband's ex-wife or ex-lover": "exwife-control",
    "Remarried wife hypnotized / mind-controlled by her new husband or a stepfather figure": "remarried-wife-control",
    "Pregnant single mother hypnotized / mind-controlled by her new husband or child's stepfather": "stepfather-control",
    "Pregnant woman hypnotized / mind-controlled by a child (fetus, dead-child ghost, or alien child)": "pregnant-child",
    "Woman makes a deal with the devil / a demon to become pregnant / have a child": "devil-deal-pregnancy",
}
# format values that local sources use but the muse.ai catalog's Formats filter does not list
EXTRA_FORMATS = {"vertical series": "Vertical series"}
INDEX_FORMATS = {"Movies & film serials": "movie", "TV, soaps & episodes": "tv", "Shorts": "short"}
TITLE_ABBREVIATIONS = {"ahs: stories": "american horror stories", "ahs": "american horror story"}


def log(*a):
    print("[sync]", *a, file=sys.stderr, flush=True)


# --------------------------------------------------------------------------- normalization
def norm_title(t):
    """Case-insensitive title key: NFKC, curly/straight quotes and apostrophes unified,
    dashes unified, whitespace collapsed, leading/trailing punctuation trimmed."""
    t = unicodedata.normalize("NFKC", t or "").casefold()
    t = re.sub(r"[\u2018\u2019\u201a\u201b\u2032`\u00b4]", "'", t)
    t = re.sub(r"[\u201c\u201d\u201e\u201f\u2033\u00ab\u00bb]", '"', t)
    t = re.sub(r"[\u2010-\u2015\u2212]", "-", t)
    t = re.sub(r"\s+", " ", t).strip()
    return re.sub(r"^[\W_]+|[\W_]+$", "", t)


YEAR_RE = re.compile(r"(?<!\d)(1[89]\d\d|20\d\d)(?!\d)")


def sort_name(s):
    """A-Z display key: accents folded, case-insensitive, leading punctuation and 'The'/'A'/'An' ignored
    (assets/app.js applies the same ordering again at render time)."""
    t = unicodedata.normalize("NFKD", s or "")
    t = "".join(ch for ch in t if not unicodedata.combining(ch)).casefold().strip()
    t = re.sub(r"^[^\w]+", "", t)
    t = re.sub(r"^(the|an|a)\s+", "", t)
    return re.sub(r"^[^\w]+", "", t)


def entry_sort_key(e):
    """Title A-Z (sort_name), then first year (records without a year last), then id."""
    yk = year_key(e.get("year", ""))
    return (sort_name(e.get("title", "")), 0 if yk else 1, yk, e.get("id", 0))


def year_key(y):
    """First 4-digit year in a year string ('1966–71' -> '1966'); '' when there is none."""
    m = YEAR_RE.search(y or "")
    return m.group(1) if m else ""


def all_years(y):
    return set(YEAR_RE.findall(y or ""))


YEAR_PAREN = re.compile(r"\s*\(([^()]*?(?<!\d)((?:18|19|20)\d\d)(?!\d)[^()]*)\)")
QUOTED = re.compile(r"\u201c([^\u201d]+)\u201d|\"([^\"]+)\"|(?:(?<=\s)|^)\u2018([^\u2019]+)\u2019")
NON_YEAR_PAREN = re.compile(r"\s*\([^()]*\)")
EPISODE_WORDS = re.compile(r"\b(?:s\d+\s*e\d+(?:[–-]\d+)?|t\d+e\d+|season \d+|episodes? [\d–-]+|episodes?|"
                           r"variants?|sequel|pilot|trailer|part one|part two)\b\.?", re.I)


def split_index_title(raw):
    """'White Zombie (1932)' -> ('White Zombie', '1932', '1932'); also handles '(2017 Brazil)'."""
    raw = unicodedata.normalize("NFC", raw).strip()
    m = YEAR_PAREN.search(raw)
    if m:
        title = re.sub(r"\s+", " ", raw[:m.start()] + " " + raw[m.end():]).strip()
        return title, m.group(1).strip(), m.group(2)
    # the index page's own yearOf() also reads bare years, but a year that starts the title is part
    # of the name ("1920", "1920: Evil Returns"), so only a later bare year counts
    m = re.search(r"(?<=\s)(?:19|20)\d{2}(?:[–-]\d{2,4})?(?!\d)", raw)
    return raw, (m.group(0) if m else ""), year_key(m.group(0) if m else "")


def alias_keys(title):
    """Looser keys used only to match the title-only index against the full catalog."""
    t = unicodedata.normalize("NFKC", title)
    t = t.split(" — ", 1)[0]
    t = QUOTED.sub(" ", t)
    t = NON_YEAR_PAREN.sub(" ", t)
    t = EPISODE_WORDS.sub(" ", t)
    keys = []
    for part in [t] + t.split(" / "):
        k = norm_title(part)
        for ab, full in TITLE_ABBREVIATIONS.items():
            if k == ab or k.startswith(ab + ":") or k.startswith(ab + " "):
                k = full + k[len(ab):]
                break
        for cand in (k, re.sub(r"^the ", "", k)):
            if cand and cand not in keys:
                keys.append(cand)
    return keys


def quoted_parts(title):
    found = ["".join(m) for m in QUOTED.findall(unicodedata.normalize("NFKC", title))]
    return [norm_title(q) for q in found if norm_title(q)]


def infer_index_format(title, group):   # port of the index page's inferFormat()
    s = (title + " " + group).lower()
    if re.search(r"\bshort\b", s):
        return "Shorts"
    if re.search(r"episode|\bep\b|s\d{1,2}e\d{1,2}|season|soap|series|serial|telenovela|tv movie|pilot|miniseries|arc|television", s):
        return "TV, soaps & episodes"
    return "Movies & film serials"


# --------------------------------------------------------------------------- capture
async def capture(page, src):
    """Render one share page. Returns dict(kind, payload, files)."""
    bodies, pending = {}, []

    async def grab(resp):
        if CONTENT_HOST in resp.url and resp.ok:
            try:
                bodies[resp.url.split("?")[0]] = await resp.body()
            except Exception as exc:
                log("could not read", resp.url, exc)
    handler = lambda r: pending.append(asyncio.ensure_future(grab(r)))
    page.on("response", handler)
    try:
        if not src.get("_snapshot"):
            await page.goto(src["url"], wait_until="networkidle", timeout=90000)
        frame = None
        for _ in range(0 if src.get("_snapshot") else 60):
            frame = next((f for f in page.frames if CONTENT_HOST in f.url), None)
            if frame:
                break
            await page.wait_for_timeout(500)
        unshared = not frame and ("return_to=" in page.url
                                  or "no longer shared" in (await page.content()))
        if not frame and (src.get("_snapshot") or unshared):
            # 20 Oct 2026: shares 307 to login; 22 Oct: "This page is no longer shared". Also used for any
            # live failure (main() retries with src["_snapshot"]): serve the committed original/<id>/ copy.
            # Since ~19-20 Oct 2026 muse.ai 307-redirects share links to its login page and the content
            # host answers 503, so there is no live catalog to read. Serve the catalog's own committed
            # snapshot (original/<id>/index.html + assets/*.js) for content-host requests instead, so the
            # run keeps the last good data rather than failing; loudly logged.
            snap = os.path.join(os.path.dirname(HERE), "original", src["id"])
            if not os.path.isfile(os.path.join(snap, "index.html")):
                raise RuntimeError(f"share link redirects to login ({page.url!r}) and no snapshot in {snap}")
            log("WARNING", src["id"], "muse.ai share unavailable (login redirect / unshared / live failure); using committed snapshot", snap)
            async def from_snapshot(route):
                path = route.request.url.split("?")[0].split(CONTENT_HOST, 1)[1].split("/", 1)
                rel = (path[1] if len(path) > 1 else "") or "index.html"
                f = os.path.join(snap, rel)
                if os.path.isfile(f) and (rel == "index.html" or (rel.startswith("assets/") and rel.endswith(".js"))):
                    ct = "text/html; charset=utf-8" if rel.endswith(".html") else "application/javascript"
                    await route.fulfill(status=200, body=open(f, "rb").read(), headers={"content-type": ct})
                else:
                    await route.continue_()
            await page.route(lambda u: CONTENT_HOST in u, from_snapshot)
        if not frame:
            # Content host now 302s to agent.meta.ai unless the request carries a muse.ai
            # Referer. Sandboxed share iframes sometimes never expose a metaaiusercontent
            # frame to Playwright; fall back to loading space_url directly with that Referer.
            space_url = await page.evaluate(r"""() => {
                const html = document.documentElement.innerHTML;
                const m = html.match(/"space_url":"([^"]+)"/);
                return m ? m[1] : null;
            }""")
            if not space_url:
                # Conventional Cloudflare-hosted artifact URL for this share id.
                space_url = f"https://tv-and-movie-research-catalog-{src['id']}.cf.{CONTENT_HOST}/index.html"
            await page.goto(space_url, wait_until="networkidle", timeout=90000, referer=src["url"])
            if CONTENT_HOST not in page.url:
                raise RuntimeError(
                    "catalog iframe not found on share page (blocked or page changed); "
                    f"direct space_url fallback landed on {page.url!r}")
            frame = page.main_frame
        await frame.wait_for_function(
            "(typeof entries !== 'undefined' && document.querySelectorAll('#grid article.card').length > 0) ||"
            "(typeof categories !== 'undefined' && document.querySelectorAll('article.card').length > 0)",
            timeout=90000)
        await page.wait_for_timeout(1500)
        kind = await frame.evaluate(
            "typeof entries !== 'undefined' && Array.isArray(entries) ? 'full' :"
            "(typeof categories !== 'undefined' && Array.isArray(categories) ? 'index' : 'unknown')")
        if kind == "full":
            payload = {"entries": json.loads(await frame.evaluate("JSON.stringify(entries)")),
                       "html": await frame.content()}
        elif kind == "index":
            await frame.wait_for_function(
                "/\\d[\\d,]*\\s+(unique\\s+)?named\\s/.test((document.getElementById('results') || {textContent: ''}).textContent)",
                timeout=60000)
            await page.wait_for_timeout(1000)
            payload = json.loads(await frame.evaluate("""JSON.stringify({
                SOURCE: typeof SOURCE !== 'undefined' ? SOURCE : '',
                stats: typeof stats !== 'undefined' ? stats : [],
                boundaries: typeof boundaries !== 'undefined' ? boundaries : [],
                categories: categories,
                detailedRecords: typeof detailedRecords !== 'undefined' ? detailedRecords : null,
                page_records: typeof records !== 'undefined' && Array.isArray(records) ? records.length : null,
                title: document.title,
                kicker: (document.querySelector('.kicker') || {}).textContent || '',
                heading: (document.querySelector('h1') || {}).textContent || '',
                lede: (document.querySelector('.lede') || {}).textContent || '',
                results: (document.getElementById('results') || {}).textContent || '',
                cards: document.querySelectorAll('article.card').length})"""))
        else:
            raise RuntimeError("unrecognized page structure (no `entries` or `categories` data)")
        await asyncio.gather(*pending)
    finally:
        page.remove_listener("response", handler)
    files = {}
    for url, body in bodies.items():
        path = url.split(CONTENT_HOST, 1)[1].lstrip("/")
        if path in ("", "index.html"):
            files["index.html"] = body
        elif path.startswith("assets/") and path.endswith(".js"):
            files[path] = body
    return {"kind": kind, "payload": payload, "files": files}


async def capture_sources(srcs):
    launch = {"headless": True, "args": ["--no-sandbox"]}
    if os.environ.get("CHROME_PATH"):
        launch["executable_path"] = os.environ["CHROME_PATH"]
    results = {}
    async with async_playwright() as p:
        browser = await p.chromium.launch(**launch)
        for src in srcs:
            # bypass_csp: the index page's CSP forbids the string evaluation Playwright uses for wait_for_function
            page = await browser.new_page(viewport={"width": 1400, "height": 1000}, user_agent=UA, bypass_csp=True)
            try:
                results[src["id"]] = await capture(page, src)
            except Exception as exc:
                results[src["id"]] = {"error": f"{type(exc).__name__}: {exc}"}
            await page.close()
        await browser.close()
    return results


ATTEMPTS = 3


# --------------------------------------------------------------------------- per-source parsing
def parse_full(src, payload):
    """Full catalog: records from `entries`, section layout from the rendered #grid."""
    entries_raw, html = payload["entries"], payload["html"]
    s = BeautifulSoup(html, "lxml")
    cats = {o["value"]: o.get_text() for o in s.select("#category option") if o["value"] != "all"}
    legend = {sp.get("class")[0]: sp.get_text(strip=True) for sp in s.select(".legend span")}
    lab2key = {v: k for k, v in cats.items()}
    lab2key.update({v: k for k, v in legend.items()})
    lab2key.update(SECTION_KEYS)
    total_el = s.select_one("#totalRecordsHeading")
    declared = int(re.sub(r"\D", "", total_el.get_text()) or 0) if total_el else None
    check = {"raw_count": len(entries_raw), "declared_total": declared,
             "rendered_cards": len(s.select("#grid article.card"))}
    check["ok"] = bool(declared) and declared == len(entries_raw) and check["rendered_cards"] > 0

    records = []
    for i, x in enumerate(entries_raw):
        yt = []
        for k, v in x.items():
            if k.lower().endswith("src") and isinstance(v, list):
                for pair in v:
                    m = YT.search(pair[1]) if len(pair) > 1 else None
                    if m and m.group(1) not in yt:
                        yt.append(m.group(1))
        records.append({
            "rid": f"{src['id']}:{i + 1}", "source": src["id"], "order": i,
            "title": x["t"], "subtitle": x.get("sub", ""), "year": x.get("y", ""), "format": x["f"],
            "meta": x["m"], "categories": list(x["c"]),
            "mechanism": x.get("mec", ""), "confidence_flag": x.get("flag", ""), "summary": x["s"],
            "character": x.get("ch", ""), "provenance": x.get("prov", ""), "note": x.get("note", ""),
            "sources": [{"label": a, "url": b} for a, b in x.get("src", [])],
            "youtube_ids": yt, "raw": x})

    idx = defaultdict(list)
    for r in records:
        idx[(r["title"].strip(), r["subtitle"].strip())].append(r)
    sections, cur, used, unmatched = [], None, defaultdict(set), 0
    for el in s.select_one("#grid").children:
        if not getattr(el, "name", None):
            continue
        cl = el.get("class") or []
        if "category-heading" in cl:
            t = el.find("h2").get_text(strip=True); p = el.find("p")
            cur = {"title": t, "category": lab2key.get(t), "description": p.get_text(" ", strip=True) if p else "",
                   "notes": [], "groups": [], "from_sources": [src["id"]]}
            sections.append(cur)
        elif cur is None:
            continue
        elif "subcategory-heading" in cl:
            cur["groups"].append({"title": el.get_text(strip=True), "items": [], "notes": []})
        elif "category-note" in cl:
            cur["notes"].append({"html": el.decode_contents().strip(), "text": el.get_text(" ", strip=True),
                                 "source": src["id"]})
        elif el.name == "article":
            if not cur["groups"]:
                cur["groups"].append({"title": None, "items": [], "notes": []})
            h = el.find("h3"); sm = h.find("small")
            sub = sm.get_text(" ", strip=True) if sm else ""
            if sm:
                sm.extract()
            title = h.get_text(" ", strip=True)
            yr = el.select_one(".year"); yr = yr.get_text(strip=True) if yr else ""
            summ_el = el.select_one(".summary"); summ = summ_el.get_text(" ", strip=True) if summ_el else ""
            cands = idx.get((title, sub), [])
            if not cands:
                unmatched += 1
                continue

            def score(r):
                sc = 4 if (r["year"] or "") == yr else 0
                sc += 2 if cur["category"] in r["categories"] else 0
                sc += 3 if r["summary"].strip() == summ else 0
                return sc - (10 if r["rid"] in used[cur["title"]] else 0)
            best = max(cands, key=score)
            used[cur["title"]].add(best["rid"])
            item = {"rid": best["rid"], "summary": summ,
                    "tags": [t.get_text(" ", strip=True) for t in el.select(".tags .tag")],
                    "sources": [{"label": a.get_text(strip=True).replace("↗", "").strip(), "url": a.get("href")}
                                for a in el.select(".sources a")],
                    "year_display": yr}
            for cls in ("provenance", "character", "entry-note"):
                pp = el.select_one("p." + cls)
                if pp:
                    item[cls.replace("-", "_")] = pp.get_text(" ", strip=True)
            cur["groups"][-1]["items"].append(item)
    check["unmatched_cards"] = unmatched

    intro, snap, notes = s.select_one(".intro"), s.select_one(".snapshot"), s.select_one(".research-notes")
    footer = s.select_one("footer span")
    style = s.find("style")
    meta = {
        "id": src["id"], "label": src["label"], "kind": "full", "share_url": src["url"],
        "page_title": s.title.get_text(strip=True) if s.title else "",
        "kicker": intro.select_one(".kicker").get_text(strip=True),
        "heading": intro.find("h1").get_text(" ", strip=True),
        "description": intro.select_one(".dek").get_text(" ", strip=True),
        "snapshot_label": footer.get_text(" ", strip=True) if footer else "",
        "snapshot_breakdowns": [{"html": b.decode_contents().strip(), "text": b.get_text(" ", strip=True)}
                                for b in snap.select(".breakdown")] if snap else [],
        "research_notes_html": notes.decode_contents().strip() if notes else "",
        "notice_on_share_page": "Content is user generated and unverified.",
    }
    categories = [{"key": k, "label": v, "legend_label": legend.get(k, v)} for k, v in cats.items()]
    formats = [{"key": o["value"], "label": o.get_text()} for o in s.select("#format option") if o["value"] != "all"]
    return {"meta": meta, "check": check, "records": records, "sections": sections,
            "categories": categories, "formats": formats, "css": style.get_text() if style else "",
            "label_to_key": lab2key}


def parse_index(src, payload, label_to_key):
    """Title index page. Two layouts are supported:
       v1: `categories` groups list bare titles; the page shows "N named catalog entries".
       v2: adds `detailedRecords` (records with plot details) and builds its own de-duplicated
           `records`; the page shows "N unique named titles".
    Raw records = every detailed record + every listed title (before any de-duplication)."""
    results = payload.get("results", "")
    m = re.search(r"([\d,]+)\s+(?:unique\s+)?named\s", results)
    declared = int(m.group(1).replace(",", "")) if m else None
    m2 = re.search(r"([\d,]+)\s+records in source snapshot", results)
    cat_key = {c["n"]: (label_to_key.get(c["title"]) or "index-" + str(c["n"])) for c in payload["categories"]}
    records, n = [], 0
    sections = {c["n"]: {"title": c["title"], "category": cat_key[c["n"]], "description": c.get("desc", ""),
                         "declared_count": c.get("count"), "notes": [], "groups": [], "from_sources": [src["id"]]}
                for c in payload["categories"]}
    def group_of(cn, name):
        sec = sections[cn]
        for g in sec["groups"]:
            if g["title"] == (name or None):
                return g
        g = {"title": name or None, "items": [], "notes": []}
        sec["groups"].append(g)
        return g
    def add(raw_title, year, meta, cn, group, extra, raw):
        nonlocal n
        n += 1
        title, pyear, _ = split_index_title(raw_title)
        r = {"rid": f"{src['id']}:{n}", "source": src["id"], "order": n - 1, "title": title,
             "subtitle": extra.get("subtitle", ""), "year": year or pyear,
             "format": INDEX_FORMATS.get(infer_index_format(raw_title, group or ""), "movie"), "meta": meta,
             "categories": [cat_key[cn]], "mechanism": "", "confidence_flag": extra.get("confidence", ""),
             "summary": extra.get("summary", ""), "character": extra.get("character", ""),
             "provenance": extra.get("provenance", ""), "note": extra.get("note", ""),
             "sources": extra.get("sources", []), "youtube_ids": [], "index_title": raw_title, "raw": raw}
        for s_ in r["sources"]:
            mm = YT.search(s_["url"])
            if mm and mm.group(1) not in r["youtube_ids"]:
                r["youtube_ids"].append(mm.group(1))
        records.append(r)
        group_of(cn, group)["items"].append({"rid": r["rid"], "tags": extra.get("tags", []), "index_title": raw_title})
    # sections keep the page's category/group order; detailed records are placed in their subgroup
    for c in payload["categories"]:
        for g in c["groups"]:
            grp = group_of(c["n"], g["name"])
            if g.get("note"):
                grp["notes"].append({"text": g["note"], "source": src["id"]})
    back = [{"label": "Original catalog", "url": payload["SOURCE"]}] if payload.get("SOURCE") else []
    for d in payload.get("detailedRecords") or []:
        if d.get("cat") not in sections:
            continue
        year = d.get("year", "")
        if year in ("Year unverified", "Date unverified"):
            year = ""
        add(d["title"], year, d.get("meta", ""), d["cat"], d.get("subgroup", ""),
            {"summary": d.get("summary", ""), "note": d.get("note", ""), "character": d.get("character", ""),
             "provenance": d.get("provenance", ""), "subtitle": d.get("subtitle", ""), "tags": d.get("tags", []),
             "sources": [{"label": x.get("name", ""), "url": x["url"]} for x in d.get("sources", []) if x.get("url")]},
            {"detailed": d})
    n_detailed = n
    for c in payload["categories"]:
        for g in c["groups"]:
            for t in g["items"]:
                add(t, "", infer_index_format(t, g["name"]), c["n"], g["name"],
                    {"confidence": g.get("confidence", ""), "tags": [g.get("confidence", ""), g["name"]],
                     "sources": back},
                    {"title": t, "category": c["title"], "group": g["name"], "confidence": g.get("confidence", ""),
                     "note": g.get("note", "")})
    for sec in sections.values():   # drop empty groups that carry no note
        sec["groups"] = [g for g in sec["groups"] if g["items"] or g["notes"]]
    page_total = payload.get("page_records")
    check = {"layout": "v2" if payload.get("detailedRecords") is not None else "v1",
             "raw_count": n, "raw_detailed_records": n_detailed, "raw_title_items": n - n_detailed,
             "declared_named": declared, "page_records": page_total, "rendered_cards": payload.get("cards"),
             "declared_snapshot_total": int(m2.group(1).replace(",", "")) if m2 else None}
    if page_total is not None:   # v2: the page de-duplicates itself; its own list must be fully rendered
        check["ok"] = bool(declared) and declared == page_total == payload.get("cards") and n >= declared
    else:                        # v1: one card per listed title
        check["ok"] = bool(declared) and declared == n == payload.get("cards")
    meta = {"id": src["id"], "label": src["label"], "kind": "index", "share_url": src["url"],
            "page_title": payload.get("title", ""), "kicker": payload.get("kicker", "").strip(),
            "heading": payload.get("heading", "").strip(), "description": payload.get("lede", "").strip(),
            "results_text": results.strip(), "links_back_to": payload.get("SOURCE", ""),
            "stats": payload.get("stats", []), "boundaries": payload.get("boundaries", []),
            "categories": [{"n": c["n"], "title": c["title"], "declared_count": c.get("count")}
                           for c in payload["categories"]]}
    return {"meta": meta, "check": check, "records": records, "sections": list(sections.values())}


def parse_local(src, payload, known_labels):
    """Hand-curated local source: {"records": [...], "group_title": ...}. Every record carries its own
    categories (existing category keys). A section group per category places the records on the page."""
    records, sections = [], {}
    for i, x in enumerate(payload["records"]):
        r = {"rid": f"{src['id']}:{i + 1}", "source": src["id"], "order": i, "title": x["title"],
             "subtitle": x.get("subtitle", ""), "year": x.get("year", ""), "format": x.get("format", "movie"),
             "meta": x.get("meta", ""), "categories": list(x.get("categories", [])),
             "mechanism": x.get("mechanism", ""), "confidence_flag": x.get("confidence_flag", ""),
             "summary": x.get("summary", ""), "character": x.get("character", ""),
             "provenance": x.get("provenance", ""), "note": x.get("note", ""),
             "sources": [{"label": s_["label"], "url": s_["url"]} for s_ in x.get("sources", []) if s_.get("url")],
             "youtube_ids": [], "match_title": x.get("match_title", ""),
             "match_year": x.get("match_year", ""), "raw": x}
        for f in OPTIONAL_FIELDS:      # e.g. pregnancy outcome; only local sources carry these
            if x.get(f):
                r[f] = x[f]
        for s_ in ([] if x.get("no_media") else r["sources"]):   # no_media: text-only card, no thumbnail

            mm = YT.search(s_["url"])
            if mm and mm.group(1) not in r["youtube_ids"]:
                r["youtube_ids"].append(mm.group(1))
        records.append(r)
        for c in r["categories"]:
            sec = sections.setdefault(c, {"title": known_labels.get(c) or payload.get("category_labels", {}).get(c, c), "category": c, "description": "",
                                          "notes": [], "from_sources": [src["id"]], "groups": []})
            # a record may name its own plot sub-group ("group"); otherwise the source's group title is used
            gt = x.get("group") or payload.get("group_title") or src["label"]
            grp = next((g for g in sec["groups"] if g["title"] == gt), None)
            if grp is None:
                grp = {"title": gt, "items": [], "notes": []}
                sec["groups"].append(grp)
            grp["items"].append({"rid": r["rid"]})
    check = {"raw_count": len(records), "ok": bool(records)}
    meta = {"id": src["id"], "label": src["label"], "kind": "local", "share_url": src["local"],
            "description": payload.get("description", ""), "dropped": payload.get("dropped", [])}
    return {"meta": meta, "check": check, "records": records, "sections": list(sections.values())}


# --------------------------------------------------------------------------- de-duplication
def dedupe(records):
    """Group records that share a normalized title key and a compatible year.

    Key = norm_title(title) + first 4-digit year. Two records are duplicates when their
    normalized titles match and their years match, or when either has no year (a same-name
    remake from a different year stays separate). A record without a year joins the earliest
    group of that title. Records of title-only index sources that do not match exactly are
    then matched with looser alias keys (episode/qualifier stripped, alternate titles split on
    ' / ', leading 'The' dropped, unique title prefix) against groups that contain a
    full-catalog record. Returns a list of groups (lists of records), in a deterministic order.
    """
    groups = []            # list of {"title": key, "years": set, "members": [...]}
    by_title = defaultdict(list)

    def add(rec, title_key):
        yk = year_key(rec["year"])
        for g in by_title[title_key]:
            if yk and g["years"] and yk not in g["years"]:
                continue
            if yk and not g["years"]:
                continue   # yeared records are grouped first; no-year groups only collect no-year records
            g["members"].append(rec)
            if yk:
                g["years"].add(yk)
            return g
        g = {"title": title_key, "years": {yk} if yk else set(), "members": [rec], "via": {}}
        groups.append(g); by_title[title_key].append(g)
        return g

    full = [r for r in records if r["kind"] == "full"]
    index = [r for r in records if r["kind"] == "index"]
    # pass 1: full-catalog records with a year, then without (attach to the earliest same-title group)
    for r in full:
        if year_key(r["year"]):
            add(r, norm_title(r["title"]))
    for r in full:
        if not year_key(r["year"]):
            cands = by_title.get(norm_title(r["title"]))
            if cands:
                cands[0]["members"].append(r)
            else:
                add(r, norm_title(r["title"]))
    # pass 2: index records -> exact key, then alias keys, then unique prefix; else their own group
    alias = defaultdict(list)
    for g in groups:
        for m in g["members"]:
            for k in alias_keys(m["title"]) + alias_keys(m["title"] + " " + m["subtitle"]):
                if g not in alias[k]:
                    alias[k].append(g)
    all_alias_keys = sorted(alias)

    def compatible(g, yk):   # index titles may cite any year of a multi-year run ("1998–99 / 2019–20")
        ys = set().union(*(all_years(m["year"]) for m in g["members"]))
        return not yk or not ys or yk in ys

    def pick(cands, rec):
        if len(cands) == 1:
            return cands[0]
        qs = quoted_parts(rec["index_title"])
        qual = norm_title(rec["index_title"].split(" — ", 1)[1].split(",")[0]) if " — " in rec["index_title"] else ""
        def rank(g):
            text = " ".join(norm_title(m["title"] + " " + m["subtitle"]) for m in g["members"])
            return (0 if qs and any(q in text for q in qs) else 1,
                    0 if qual and qual in text else 1,
                    0 if year_key(rec["year"]) and year_key(rec["year"]) in g["years"] else 1,
                    min(len(norm_title(m["title"])) for m in g["members"]),
                    min(m["order"] for m in g["members"] if m["kind"] == "full"))
        return sorted(cands, key=rank)[0]

    index_only = []
    for r in index:
        yk = year_key(r["year"])
        tk = norm_title(r["title"])
        cands = [g for g in by_title.get(tk, [])
                 if compatible(g, yk) and any(m["kind"] == "full" for m in g["members"])]
        via = "title+year"
        if not cands:
            via = "alias"
            for k in alias_keys(r["title"]):
                cands = [g for g in alias.get(k, []) if compatible(g, yk)]
                if cands:
                    break
        if not cands:
            via = "prefix"
            seen = []
            for k in alias_keys(r["title"]):
                if len(k) < 4:
                    continue
                for ak in all_alias_keys:
                    if ak != k and (ak.startswith(k + " ") or ak.startswith(k + ":") or ak.startswith(k + " -")
                                    or (len(ak) >= 6 and k.startswith(ak + " "))):
                        for g in alias[ak]:
                            if compatible(g, yk) and g not in seen:
                                seen.append(g)
            cands = seen
        if cands:
            g = pick(cands, r)
            g["members"].append(r)
            g["via"][r["rid"]] = via
            if yk:
                g["years"].add(yk)
        else:
            index_only.append(r)
    # index-only records: dedupe among themselves with the same title+year rule
    for r in index_only:
        if year_key(r["year"]):
            add(r, "index:" + norm_title(r["title"]))
    for r in index_only:
        if not year_key(r["year"]):
            cands = by_title.get("index:" + norm_title(r["title"]))
            if cands:
                cands[0]["members"].append(r)
            else:
                add(r, "index:" + norm_title(r["title"]))
    # pass 3: local (hand-curated) records -> explicit match_title or exact title+year against any group,
    # then alias keys against full-catalog groups; otherwise their own group (no prefix matching)
    for r in [r for r in records if r["kind"] == "local"]:
        if r["raw"].get("standalone"):   # curated record that is a distinct work despite a shared title/alias
            add(r, "local:" + norm_title(r["title"]))
            continue
        # "match_year" lets a curated record name the existing entry's year (e.g. a series-wide record
        # whose range covers one storyline entry, or a release-year difference); its own year is kept
        yk = year_key(r.get("match_year") or r["year"])
        tk = norm_title(r["match_title"] or r["title"])
        via = "match_title" if r["match_title"] else "title+year"
        cands = [g for g in by_title.get(tk, []) + by_title.get("index:" + tk, []) + by_title.get("local:" + tk, [])
                 if compatible(g, yk)]
        if not cands and not r["match_title"]:
            via = "alias"
            for k in alias_keys(r["title"]):
                cands = [g for g in alias.get(k, []) if compatible(g, yk)]
                if cands:
                    break
        if cands:
            g = sorted(cands, key=lambda g: (not any(m["kind"] == "full" for m in g["members"]),
                                             0 if yk and yk in g["years"] else 1,
                                             min((m["source_rank"], m["order"]) for m in g["members"])))[0]
            g["members"].append(r)
            g["via"][r["rid"]] = via
            if yk:
                g["years"].add(yk)
        else:
            add(r, "local:" + norm_title(r["title"]))
    return groups


FILL_FIELDS = ("subtitle", "year", "meta", "mechanism", "confidence_flag", "summary", "character",
               "provenance", "note")
STORY_FIELDS = ("subtitle", "mechanism", "summary", "character", "note")
# optional fields only some (local) sources carry; filled from the first member that has them, and only
# written to an entry when present, so entries without them are unchanged
OPTIONAL_FIELDS = ("pregnancy_outcome", "pregnancy_note", "pregnancy_highlight", "pregnant_has_children",
                   "episodes", "tags", "hypnotist", "gain_motive", "method", "kids_status", "kids_note",
                   "kids_together", "kids_together_note", "married", "married_note", "pregnant_end",
                   "pregnant_end_note", "evidence", "source_conflict", "fit_note", "child_witness",
                   "rating", "adult", "existing_kids", "pregnancy_again", "pregnancy_again_note",
                   "already_married", "already_married_note", "content_label")
# list-valued optional fields are unioned across all merged copies (in primary-first, source order)
UNION_FIELDS = ("episodes", "tags")


def norm_summary(t):
    return re.sub(r"\W+", " ", unicodedata.normalize("NFKC", t or "").casefold()).strip()


def copy_label(m):
    """The identifier a source gives one copy: its own title as listed (episode titles, alternate titles
    and " — qualifier" tags included), subtitle (season/episode, segment, storyline) and year/date."""
    t = m.get("index_title") or m["title"]
    lab = t + (" · " + m["subtitle"] if m["subtitle"] else "")
    if m["year"] and m["year"] not in t:
        lab += f" ({m['year']})"
    return lab


def copy_info(m, primary, g, members):
    """Everything one merged copy says about itself, for the card's 'Merged copies' list."""
    shown_title = m.get("index_title") or m["title"]
    ident = []
    if m["subtitle"]:
        ident.append("subtitle")
    if m["year"]:
        ident.append("year/date")
    bare = re.sub(r"\s*\((?:1[89]|20)\d\d[^)]*\)", "", shown_title)
    if norm_title(bare) != norm_title(primary["title"]) or (
            m.get("index_title") and re.search(r" — |\((?!(?:1[89]|20)\d\d[–\d-]*\))|“|\"|\bS\d+E\d+", m["index_title"])):
        ident.append("own title/qualifier")
    srcs = [x for x in m["sources"]
            if not (m["kind"] == "index" and x["url"] in SHARE_URLS and any(y["kind"] == "full" for y in members))]
    out = {"rid": m["rid"], "source": m["source"], "label": copy_label(m), "identifiers": ident}
    out |= {k: m[k] for k in ("title", "subtitle", "year", "meta", "summary", "character", "note", "mechanism",
                              "confidence_flag", "categories")}
    out["sources"] = srcs
    out |= {f: m[f] for f in OPTIONAL_FIELDS if m.get(f)}
    out["distinct_story"] = bool(m["summary"]) and bool(primary["summary"]) and \
        norm_summary(m["summary"]) != norm_summary(primary["summary"])
    if m.get("index_title"):
        out["index_title"] = m["index_title"]
    if m["rid"] in g["via"]:
        out["matched_by"] = g["via"][m["rid"]]
    return out


# A local record may list "override_fields" (OPTIONAL_FIELDS, "format", or the FILL_FIELDS year / subtitle / meta / mechanism /
# confidence_flag / summary / character / note): for those fields its value takes
# precedence over earlier sources (normally the primary / earliest copy wins). Overriding a value field also
# takes its paired note from the same record, so a value is never shown with another source's note.
NOTE_FIELD = {"pregnancy_outcome": "pregnancy_note", "pregnant_end": "pregnant_end_note", "kids_status": "kids_note",
              "kids_together": "kids_together_note", "married": "married_note",
              "already_married": "already_married_note"}
CONFLICT_FIELDS = {"pregnancy_outcome": "Pregnancy outcome", "pregnant_end": "Pregnant by the end",
                   "kids_status": "Already has children", "kids_together": "Kids together", "married": "Marries her",
                   "already_married": "Already married when hypnotized",
                   "pregnant_has_children": "Already has children (pregnancy research)"}


def overrides(m):
    raw = m.get("raw")
    fs = list(raw.get("override_fields") or []) if m["kind"] == "local" and isinstance(raw, dict) else []
    return fs + [NOTE_FIELD[f] for f in fs if f in NOTE_FIELD]


def polarity(v):
    """'yes' / 'no' for a definite pregnancy / kids / married value, None for a non-answer."""
    v = str(v).strip().casefold()
    if not v or v.startswith(("unknown", "not stated")) or "unconfirmed" in v:
        return None
    if v.startswith(("no", "not pregnant")):
        return "no"
    return "yes"


def value_conflicts(members):
    """Copies that give opposite definite answers for one field, unless a curated record overrides the field."""
    out = []
    for f, label in CONFLICT_FIELDS.items():
        if any(f in overrides(m) for m in members):
            continue
        seen = {}
        for m in sorted(members, key=lambda m: (m["source_rank"], m["order"])):
            pol = polarity(m.get(f) or "")
            if pol:
                seen.setdefault(pol, []).append(f"{m['source']} says “{m[f]}”")
        if len(seen) > 1:
            out.append(f"{label}: " + "; ".join(seen["yes"] + seen["no"]))
    return out


def load_merge_rules():
    p = os.path.join(HERE, "..", "sources", "merge-rules.json")
    if not os.path.exists(p):
        return []
    with open(p, encoding="utf-8") as f:
        return json.load(f).get("rules", [])


def apply_merge_rules(groups, rules):
    """Explicit duplicate merges (sources/merge-rules.json) for copies the title+year rule cannot join (different
    title spelling or year). The absorbed group's records join the kept group and can never become its primary; the
    absorbed group keeps its slot in the numbering, so its ID is retired and no other ID shifts."""
    def find(spec, exclude=None):
        tk, yk = norm_title(spec["title"]), year_key(spec.get("year", ""))
        return [g for g in groups if g is not exclude and not g.get("_absorbed_into")
                and any(norm_title(m["title"]) == tk and year_key(m["year"]) == yk for m in g["members"])]
    log = []
    for rule in rules:
        keep = find(rule["keep"])
        absorb = find(rule["absorb"], exclude=keep[0] if len(keep) == 1 else None)
        entry = {"keep": rule["keep"], "absorb": rule["absorb"]}
        if len(keep) != 1 or len(absorb) != 1:
            entry |= {"status": "not applied", "keep_matches": len(keep), "absorb_matches": len(absorb)}
            print(f"[sync] WARNING merge rule not applied: {entry}", file=sys.stderr)
            log.append(entry); continue
        a, b = keep[0], absorb[0]
        for m in b["members"]:
            m["_absorbed"] = True
            a["via"].setdefault(m["rid"], "merge rule")
        a["members"].extend(b["members"]); a["years"] |= b["years"]
        b["_absorbed_into"] = a
        a.setdefault("_rules", []).append(rule)
        entry |= {"status": "applied", "_a": a, "_b": b}
        log.append(entry)
    return log


def load_exclusions():
    p = os.path.join(HERE, "..", "sources", "exclusions.json")
    if not os.path.exists(p):
        return []
    with open(p, encoding="utf-8") as f:
        return json.load(f).get("exclude", [])


def load_user_approved_keep():
    """Titles the user has asked to keep in the main catalog (sources/user-approved-keep.json).
    These must not be moved to Deleted, even if they later appear in exclusions.json."""
    p = os.path.join(HERE, "..", "sources", "user-approved-keep.json")
    if not os.path.exists(p):
        return set()
    with open(p, encoding="utf-8") as f:
        rows = json.load(f).get("keep", [])
    return {(norm_title(r["title"]), year_key(r.get("year", ""))) for r in rows}


def apply_exclusions(groups, exclusions):
    """Curated removals (sources/exclusions.json): a card whose records match an entry (normalized title + first
    year of any member) is left out of the catalog on every run, whichever source lists it (so the daily re-scrape of
    muse.ai cannot bring it back). Like a merge, the excluded group keeps its slot in the numbering, so its ID is
    retired and no other ID shifts. Titles in sources/user-approved-keep.json are never excluded."""
    log = []
    approved = load_user_approved_keep()
    for ex in exclusions:
        tk, yk = norm_title(ex["title"]), year_key(ex.get("year", ""))
        entry = {"title": ex["title"], "year": ex.get("year", ""), "reason": ex.get("reason", "")}
        if (tk, yk) in approved:
            entry |= {"status": "skipped (user-approved keep)"}
            print(f"[sync] exclusion skipped (user-approved keep): {entry['title']} ({entry['year']})", file=sys.stderr)
            log.append(entry)
            continue
        hit = [g for g in groups if not g.get("_absorbed_into") and not g.get("_excluded")
               and any(norm_title(m["title"]) == tk and year_key(m["year"]) == yk for m in g["members"])]
        if len(hit) != 1:
            entry |= {"status": "not applied", "matches": len(hit)}
            print(f"[sync] WARNING exclusion not applied: {entry}", file=sys.stderr)
        else:
            hit[0]["_excluded"] = True
            hit[0]["_exclusion_reason"] = ex.get("reason", "")
            entry |= {"status": "applied", "_g": hit[0]}
        log.append(entry)
    return log


def loose_title(t):
    """Punctuation-, case- and whitespace-insensitive title key ("Please, Don't Touch Me" == "Please Don't Touch Me",
    "7 Aum Arivu" == "7aum Arivu")."""
    return re.sub(r"[\W_]+", "", unicodedata.normalize("NFKC", t or "").casefold())


def group_primary(g):
    """The member merge_group() uses as the card's primary (full-catalog before index before local record)."""
    return sorted(g["members"], key=lambda m: (m.get("_absorbed", False), m["kind"] != "full", m["kind"] == "local",
                                               not year_key(m["year"]), m["source_rank"], m["order"]))[0]


def dedupe_same_title_year(groups):
    """Final de-duplication pass: groups that still share a (punctuation-insensitive) title and the same year
    string on the card are one work. This catches curated local records that were kept as separate "standalone"
    cards (or whose title differs only by punctuation) although the muse.ai catalog already lists the same
    title+year (+ storyline). The later group is absorbed into the earlier one (the lower, muse.ai ID survives, the
    other ID is retired and no other ID shifts). The absorbed curated records never become the primary, keep every
    field in the card's "Merged copies", and win over the muse.ai values for the outcome fields (see preferred());
    opposite answers are still listed on the source-conflict line. Groups without a year are never joined."""
    seen, log = {}, []
    for g in groups:
        if g.get("_absorbed_into"):
            continue
        pr = group_primary(g)
        yr = pr["year"] or next((m["year"] for m in g["members"] if m["year"]), "")
        if not yr:
            continue
        key = (loose_title(pr["title"]), yr)
        a = seen.get(key)
        if a is None:
            seen[key] = g
            continue
        if g["_has_full"] and not a["_has_full"]:   # never move a full-catalog card behind a local one
            seen[key] = g
            a, g = g, a
        for m in g["members"]:
            m["_absorbed"] = True
            if m["kind"] == "local":
                m["_dedupe_pref"] = True
            a["via"].setdefault(m["rid"], "same title+year")
        a["members"].extend(g["members"]); a["years"] |= g["years"]
        g["_absorbed_into"] = a
        log.append({"keep": a, "absorb": g, "title": pr["title"], "year": yr})
    return log


def preferred(m):
    """Outcome fields a de-duplicated curated record answers itself: its value (and paired note) wins over muse.ai's."""
    if not m.get("_dedupe_pref"):
        return []
    fs = [f for f in list(NOTE_FIELD) + ["pregnant_has_children", "existing_kids", "pregnancy_again"] if m.get(f)]
    return fs + [NOTE_FIELD[f] for f in fs if f in NOTE_FIELD]


def merge_group(g, new_id):
    members = g["members"]
    # primary: full-catalog record before index record before local (hand-curated) record; with a year
    # before without; then source order. A local record therefore never replaces an existing primary.
    primary = sorted(members, key=lambda m: (m.get("_absorbed", False), m["kind"] != "full", m["kind"] == "local",
                                             not year_key(m["year"]), m["source_rank"], m["order"]))[0]
    rec = {"id": new_id, "title": primary["title"]}
    # Episode/storyline-specific fields are only filled from a copy that tells the same story (same
    # summary, or the copy that supplies the summary when the primary has none), so a character or
    # note from a different episode is never attached to the primary's plot.
    psum = norm_summary(primary["summary"])
    donor = primary if psum else next((m for m in members if m["summary"]), None)
    same_story = [m for m in members if m is primary or m is donor or (psum and norm_summary(m["summary"]) == psum)]
    for f in FILL_FIELDS:
        ov = next((m[f] for m in sorted(members, key=lambda m: (m["source_rank"], m["order"]))
                   if f in overrides(m) and m[f]), "")
        if ov:   # a curated record that overrides a card text field (e.g. a series card's summary) wins
            rec[f] = ov; continue
        pool = same_story if f in STORY_FIELDS else members
        rec[f] = primary[f] or next((m[f] for m in pool if m[f]), "")
    ovr = lambda m: overrides(m) + preferred(m)
    for f in OPTIONAL_FIELDS:
        ordered = sorted(members, key=lambda m: (f not in ovr(m), m is not primary, m["source_rank"], m["order"]))
        if f in NOTE_FIELD.values() and any(f in ovr(m) for m in members):
            v = next((m.get(f) for m in ordered if f in ovr(m)), None)   # note goes with its overridden value
            if v:
                rec[f] = v
            continue
        if f in UNION_FIELDS:
            vals, ep_keys = [], set()
            for m in ordered:
                for v in m.get(f) or []:
                    # the same episode listed by two copies (same number/title, different date or gist
                    # wording) is shown once on the card; each copy keeps its own line under "Merged copies"
                    ek = norm_title(v.get("episode", "")) if f == "episodes" and isinstance(v, dict) else None
                    if v not in vals and not (ek and ek in ep_keys):
                        vals.append(v)
                        if ek:
                            ep_keys.add(ek)
            if vals:
                rec[f] = vals
            continue
        v = next((m[f] for m in ordered if m.get(f)), None)
        if v:
            rec[f] = v
    conflicts = value_conflicts(members)
    if conflicts:
        rec["source_conflict"] = " · ".join(([rec["source_conflict"]] if rec.get("source_conflict") else []) + conflicts)
    rec["format"] = primary["format"]
    # a curated record may correct the card's format (override_fields: ["format"]), e.g. a 30-episode vertical series
    # that the fan wiki listed as a film
    fmt = next((m["format"] for m in sorted(members, key=lambda m: (m["source_rank"], m["order"]))
                if "format" in overrides(m) and m.get("format")), None)
    if fmt:
        rec["format"] = fmt
    rec["categories"] = []
    rec["sources"], seen_urls = [], set()
    rec["youtube_ids"] = []
    for m in sorted(members, key=lambda m: (m is not primary, m["source_rank"], m["order"])):
        for c in m["categories"]:
            if c not in rec["categories"]:
                rec["categories"].append(c)
        for s in m["sources"]:
            if m["kind"] == "index" and s["url"] in SHARE_URLS and any(x["kind"] == "full" for x in members):
                continue   # the index's generic "Original catalog" back-link adds nothing to a full record
            if s["url"] not in seen_urls:
                seen_urls.add(s["url"]); rec["sources"].append(s)
        for v in m["youtube_ids"]:
            if v not in rec["youtube_ids"]:
                rec["youtube_ids"].append(v)
    rec["from_sources"] = sorted({m["source"] for m in members}, key=lambda s: SOURCE_RANK[s])
    rec["source_records"] = [m["rid"] for m in sorted(members, key=lambda m: (m["source_rank"], m["order"]))]
    rec["index_only"] = all(m["kind"] == "index" for m in members)
    rec["local_only"] = all(m["kind"] == "local" for m in members)
    rec["thumbnail"] = None
    others = [m for m in sorted(members, key=lambda m: (m["source_rank"], m["order"])) if m is not primary]
    rec["primary_copy"] = copy_info(primary, primary, g, members) if others else None
    rec["merged_from"] = [copy_info(m, primary, g, members) for m in others]
    rec["raw"] = {m["rid"]: m["raw"] for m in members}
    return rec, primary


SOURCE_RANK = {s["id"]: i for i, s in enumerate(SOURCES)}
SHARE_URLS = {s["url"] for s in SOURCES if s.get("url")}


def build(parsed):
    """parsed: {source_id: parse_full/parse_index result}. Returns (data, report, css)."""
    full_id = SOURCES[0]["id"]
    records = []
    for sid, p in parsed.items():
        for r in p["records"]:
            r["kind"] = p["meta"]["kind"]; r["source_rank"] = SOURCE_RANK[sid]
            records.append(r)
    records.sort(key=lambda r: (r["source_rank"], r["order"]))
    groups = dedupe(records)
    # deterministic ordering: groups with full-catalog records by their first full record, then index-only
    groups.sort(key=lambda g: min((m["source_rank"], m["order"]) for m in g["members"]))
    entries, deleted_entries, jav_main_entries, rid_to_id, n_full = [], [], [], {}, 0
    for g in groups:
        g["_has_full"] = any(m["kind"] == "full" for m in g["members"])
    merge_log = apply_merge_rules(groups, load_merge_rules())
    dedupe_log = dedupe_same_title_year(groups)
    exclusion_log = apply_exclusions(groups, load_exclusions())
    for g in groups:
        if g["_has_full"]:
            n_full += 1
    next_full, next_idx = 0, n_full
    report = {"rule": inspect.cleandoc(dedupe.__doc__), "merged_groups": []}
    for g in groups:
        has_full = g["_has_full"]
        if has_full:
            next_full += 1; new_id = next_full
        else:
            next_idx += 1; new_id = next_idx
        g["_id"] = new_id
        if g.get("_absorbed_into"):
            continue      # retired ID: this card was merged into another one by a merge rule
        if g.get("_excluded"):
            rec, primary = merge_group(g, new_id)
            rec["removal_reason"] = g.get("_exclusion_reason") or ""
            deleted_entries.append(rec)
            continue      # left out of the main catalog and filters; ID is retired and does not shift
        rec, primary = merge_group(g, new_id)
        for rule in g.get("_rules", []):
            for k in ("title", "subtitle"):
                if rule.get(k):
                    rec[k] = rule[k]
            note = rule.get("conflict_note")
            if note and note not in (rec.get("source_conflict") or ""):
                rec["source_conflict"] = (rec["source_conflict"] + " · " if rec.get("source_conflict") else "") + note
        if is_japanese_adult_main(rec):
            jav_main_entries.append(rec)
            continue      # moved to japanese-adult/ page; ID is retired from main and does not shift
        entries.append(rec)
        for m in g["members"]:
            rid_to_id[m["rid"]] = new_id
        if len(g["members"]) > 1:
            kinds = {m["source"] for m in g["members"]}
            report["merged_groups"].append({
                "kept_id": new_id, "kept": f"{primary['title']} ({primary['year'] or 'no year'})",
                "scope": "cross-source" if len(kinds) > 1 else "within-source",
                "members": [{"rid": m["rid"], "title": m.get("index_title") or m["title"], "subtitle": m["subtitle"],
                             "year": m["year"], **({"matched_by": g["via"][m["rid"]]} if m["rid"] in g["via"] else {})}
                            for m in sorted(g["members"], key=lambda m: (m["source_rank"], m["order"]))]})
    entries.sort(key=lambda e: e["id"])
    by_id = {e["id"]: e for e in entries + deleted_entries + jav_main_entries}
    for x in merge_log:
        if "_a" in x:
            kept = by_id[x["_a"]["_id"]]
            kept.setdefault("retired_ids", []).append(x["_b"]["_id"])
            for m in x["_b"]["members"]:
                ty = {"title": m["title"], "year": m["year"]}
                if ty not in kept.setdefault("absorbed_titles", []):
                    kept["absorbed_titles"].append(ty)
    for x in dedupe_log:
        kept = by_id[x["keep"]["_id"]]
        kept.setdefault("retired_ids", []).append(x["absorb"]["_id"])
    report["same_title_year_merges"] = [{"title": x["title"], "year": x["year"], "kept_id": x["keep"]["_id"],
                                         "retired_id": x["absorb"]["_id"]} for x in dedupe_log]
    report["merge_rules"] = [{k: v for k, v in x.items() if not k.startswith("_")} |
                             ({"kept_id": x["_a"]["_id"], "retired_id": x["_b"]["_id"]} if "_a" in x else {})
                             for x in merge_log]

    report["exclusions"] = [{k: v for k, v in x.items() if not k.startswith("_")} |
                            ({"retired_id": x["_g"]["_id"]} if "_g" in x else {}) for x in exclusion_log]

    # ---- sections: full catalog layout first, index sections merged in by category key
    full = parsed[full_id]
    sections = []
    def add_items(sec_groups, seen, items):
        out = []
        for it in items:
            if it["rid"] not in rid_to_id:
                continue      # record of an excluded card (sources/exclusions.json)
            nid = rid_to_id[it["rid"]]
            if nid in seen:
                continue      # never show the same record twice inside one section
            seen.add(nid)
            e = by_id[nid]
            app = {"id": nid}
            for k, v in it.items():
                if k == "rid":
                    continue
                if k == "summary" and v == e["summary"]:
                    continue
                if k == "year_display" and v == e["year"]:
                    continue
                if k == "sources" and v == e["sources"]:
                    continue
                app[k] = v
            app["from_source"] = it["rid"].split(":")[0]
            out.append(app)
        return out
    sec_by_cat = {}
    for sec in full["sections"]:
        seen = set()
        ns = {k: v for k, v in sec.items() if k != "groups"}
        ns["notes"] = list(sec["notes"]); ns["groups"] = []
        for grp in sec["groups"]:
            ns["groups"].append({"title": grp["title"], "notes": list(grp["notes"]),
                                 "items": add_items(None, seen, grp["items"])})
        ns["_seen"] = seen
        sections.append(ns)
        if ns["category"] and ns["category"] not in sec_by_cat:
            sec_by_cat[ns["category"]] = ns
    for sid, p in parsed.items():
        if sid == full_id:
            continue
        prev = None
        for sec in p["sections"]:
            target = sec_by_cat.get(sec["category"])
            if target is None:   # category the full catalog has no section for: insert after the previous one
                target = {k: v for k, v in sec.items() if k not in ("groups", "declared_count")}
                target["declared_count_by_source"] = {sid: sec.get("declared_count")}
                target["notes"] = list(sec["notes"]); target["groups"] = []; target["_seen"] = set()
                pos = sections.index(prev) + 1 if prev in sections else len(sections)
                sections.insert(pos, target); sec_by_cat[sec["category"]] = target
            else:
                if sid not in target["from_sources"]:
                    target["from_sources"] = target["from_sources"] + [sid]
                target.setdefault("declared_count_by_source", {})[sid] = sec.get("declared_count")
            for grp in sec["groups"]:
                gk = norm_title(grp["title"] or "")
                tg = next((x for x in target["groups"] if norm_title(x["title"] or "") == gk), None)
                if tg is None:
                    tg = {"title": grp["title"], "notes": [], "items": [], "from_source": sid}
                    target["groups"].append(tg)
                tg["items"].extend(add_items(None, target["_seen"], grp["items"]))
                for n in grp["notes"]:
                    n = dict(n, group=grp["title"])
                    if tg["items"]:
                        if n not in tg["notes"]:
                            tg["notes"].append(n)
                    elif n not in target["notes"]:
                        target["notes"].append(n)   # the group added no new records: keep its note on the section
                if not tg["items"] and not tg["notes"] and tg.get("from_source") == sid:
                    target["groups"].remove(tg)
            prev = target
    # records that no section places anywhere
    placed = set().union(*(s["_seen"] for s in sections))
    for s in sections:
        del s["_seen"]
    unplaced = [e["id"] for e in entries if e["id"] not in placed]

    # ---- categories (full catalog definitions + any index-only categories)
    cats = [dict(c) for c in full["categories"]]
    known = {c["key"] for c in cats}
    for sid, p in parsed.items():
        if sid == full_id:
            continue
        for sec in p["sections"]:
            if sec["category"] not in known:
                cats.append({"key": sec["category"], "label": sec["title"], "legend_label": sec["title"]})
                known.add(sec["category"])
    for c in cats:
        c["entry_count"] = sum(1 for e in entries if c["key"] in e["categories"])

    src_meta = []
    for s in SOURCES:
        if s["id"] in parsed:
            m = dict(parsed[s["id"]]["meta"]); m["check"] = parsed[s["id"]]["check"]
            m["status"] = parsed[s["id"]].get("status", "live")
            src_meta.append(m)
    raw_counts = {sid: p["check"]["raw_count"] for sid, p in parsed.items()}
    # ---- display order: categories and sections A-Z by display name, records A-Z within each group
    cats.sort(key=lambda c: (sort_name(c["label"]), c["key"]))
    sections.sort(key=lambda sec: (sort_name(sec["title"]), sec["category"] or ""))
    for sec in sections:
        for grp in sec["groups"]:
            grp["items"].sort(key=lambda it: entry_sort_key(by_id[it["id"]]))
    data = {
        "source": full["meta"],
        "sources": src_meta,
        "raw_counts": raw_counts,
        "raw_total": sum(raw_counts.values()),
        "entry_count": len(entries),
        "categories": cats,
        "formats": full["formats"] + [{"key": k, "label": lab} for k, lab in EXTRA_FORMATS.items()
                                      if k not in {f["key"] for f in full["formats"]} and any(e["format"] == k for e in entries)],
        "entries": entries,
        "sections": sections,
        "unplaced_entry_ids": unplaced,
    }
    report["raw_counts"] = raw_counts
    report["entry_count_after_dedupe"] = len(entries)
    report["within_source_groups"] = sum(1 for g in report["merged_groups"] if g["scope"] == "within-source")
    report["cross_source_groups"] = sum(1 for g in report["merged_groups"] if g["scope"] == "cross-source")
    report["index_only_records"] = sum(1 for e in entries if e["index_only"])
    report["local_only_records"] = sum(1 for e in entries if e["local_only"])
    report["deleted_count"] = len(deleted_entries)
    report["japanese_adult_moved_count"] = len(jav_main_entries)
    return data, report, full["css"], deleted_entries, jav_main_entries


# --------------------------------------------------------------------------- output
def fetch_thumbs(data, out):
    tdir = os.path.join(out, "thumbs")
    os.makedirs(tdir, exist_ok=True)
    wanted = set()
    for en in data["entries"]:
        if not en["youtube_ids"]:
            continue
        vid = en["youtube_ids"][0]
        fn = os.path.join(tdir, vid + ".jpg")
        if not os.path.exists(fn):
            try:
                req = urllib.request.Request(f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg", headers={"User-Agent": UA})
                body = urllib.request.urlopen(req, timeout=30).read()
                with open(fn, "wb") as f:
                    f.write(body)
            except Exception as exc:
                log("no thumbnail for", vid, exc)
                continue
        en["thumbnail"] = f"thumbs/{vid}.jpg"
        wanted.add(vid + ".jpg")
    for name in sorted(os.listdir(tdir)):
        if name not in wanted:
            os.remove(os.path.join(tdir, name))


def write(path, content):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    if isinstance(content, bytes):
        with open(path, "wb") as f:
            f.write(content)
    else:
        with open(path, "w", encoding="utf-8", newline="\n") as f:
            f.write(content)


def dumps(obj):
    return json.dumps(obj, ensure_ascii=False, indent=1) + "\n"


WATCH_LINKS = "sources/watch-links.json"
WATCH_FIELDS = ("service", "url", "region", "channel", "note", "verified_via", "checked")



DELETED_REASON_CATS = {
    "ghost/spirit/demonic possession, no hypnosis": "possession-no-hypnosis",
    "psychological manipulation or brainwashing, no hypnosis": "psych-no-hypnosis",
    "gaslighting, no hypnosis": "gaslighting-no-hypnosis",
    "magical or spell control without hypnosis or trance": "magic-no-hypnosis",
    "technological or scientific mind control without hypnosis or trance": "tech-no-hypnosis",
    "mind manipulation, no hypnosis": "mind-manipulation-no-hypnosis",
    "vampire thrall or mental domination, no hypnosis or trance": "vampire-no-hypnosis",
    "not a video work (game, manga, novel, comic, audio, play, or similar)": "not-video-work",
    "live/raw YouTube recording of a stage hypnosis or magic show, not a scripted film or series": "live-stage-recording",
}

DELETED_REASON_LABELS = {
    "possession-no-hypnosis": "Possession, no hypnosis",
    "psych-no-hypnosis": "Psychological manipulation / brainwashing, no hypnosis",
    "gaslighting-no-hypnosis": "Gaslighting, no hypnosis",
    "magic-no-hypnosis": "Magical or spell control, no hypnosis or trance",
    "tech-no-hypnosis": "Technological or scientific mind control, no hypnosis or trance",
    "mind-manipulation-no-hypnosis": "Mind manipulation, no hypnosis",
    "vampire-no-hypnosis": "Vampire thrall, no hypnosis or trance",
    "not-video-work": "Not a video work",
    "live-stage-recording": "Live / raw stage-show recording",
    "other-removed": "Other removal",
}


def write_deleted_catalog(deleted_entries, out):
    """Write deleted/data.json and deleted/catalog.js so the Deleted page lists excluded cards
    (stable IDs, sources, and a short removal reason) without putting them in the main catalog."""
    import datetime, collections
    entries = sorted(deleted_entries, key=lambda e: e.get("id") or 0)
    for e in entries:
        reason = (e.get("removal_reason") or "").strip()
        key = DELETED_REASON_CATS.get(reason)
        if not key:
            r = reason.lower()
            if "gaslight" in r:
                key = "gaslighting-no-hypnosis"
            elif any(w in r for w in ("possess", "ghost", "spirit", "demon", "djinn", "exorc")):
                key = "possession-no-hypnosis"
            elif any(w in r for w in ("not a video", "game", "manga", "novel", "comic", "audio", "play")):
                key = "not-video-work"
            elif any(w in r for w in ("live/raw", "stage hypnosis", "magic show", "youtube recording")):
                key = "live-stage-recording"
            elif any(w in r for w in ("spell", "potion", "magic", "enchant", "charm")):
                key = "magic-no-hypnosis"
            elif any(w in r for w in ("chip", "implant", "technolog", "device", "scientific")):
                key = "tech-no-hypnosis"
            elif any(w in r for w in ("vampire", "thrall", "mesmerism")):
                key = "vampire-no-hypnosis"
            elif any(w in r for w in ("brainwash", "psycholog", "coerc", "cult", "deceiv", "manipulat")):
                key = "psych-no-hypnosis"
            elif any(w in r for w in ("mind manipulation", "no hypnosis")):
                key = "mind-manipulation-no-hypnosis"
            else:
                key = "other-removed"
        orig = list(e.get("categories") or [])
        e["original_categories"] = orig
        e["categories"] = [key] + [c for c in orig if c != key]
    cc = collections.Counter(c for e in entries for c in e.get("categories") or [])
    cats = []
    for key, label in DELETED_REASON_LABELS.items():
        if cc.get(key):
            cats.append({"key": key, "label": label, "legend_label": label, "entry_count": cc[key]})
    seen = {c["key"] for c in cats}
    for key, n in cc.most_common():
        if key not in seen:
            cats.append({"key": key, "label": key, "legend_label": key, "entry_count": n})
    fmt = collections.Counter(e.get("format") or "unknown" for e in entries)
    FMT_KEY = lambda f: f if f else "unknown"
    data = {
        "generated": datetime.date.today().isoformat(),
        "description": "Cards removed from the main hypnosis catalog because they are not actual hypnosis. IDs are kept and do not shift. These records are excluded on every sync so they do not return in the main list, counts, or filters.",
        "entry_count": len(entries),
        "categories": cats,
        "formats": [{"key": FMT_KEY(f), "label": f"{f} ({n})"} for f, n in sorted(fmt.items(), key=lambda x: (-x[1], x[0]))],
        "entries": entries,
    }
    dest = os.path.join(out, "deleted")
    os.makedirs(dest, exist_ok=True)
    write(os.path.join(dest, "data.json"), dumps(data))
    def esc_html(s):
        return (s or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    sections = [dict(title=c["label"], category=c["key"], description="", notes=[], from_sources=["deleted"],
                     groups=[dict(title="", notes=[], items=[dict(id=e["id"]) for e in entries if c["key"] in e["categories"]])])
                for c in cats]
    C = dict(
        source=dict(
            kicker="DELETED FROM THE HYPNOSIS CATALOG",
            description=data["description"],
            snapshot_label="Deleted-list snapshot: " + data["generated"],
            snapshot_breakdowns=[dict(html=f"<b>{n}</b> {esc_html(f)}") for f, n in fmt.most_common()],
            research_notes_html=(
                "<details><summary>What this list is</summary><div class=\"note-body\">"
                "<p>These cards were in the main hypnosis catalog but were removed because the plot is not actual "
                "hypnosis or trance induction (for example: psychological manipulation, gaslighting, ghost or demonic "
                "possession, a non-video work, or a live/raw recording of a stage hypnosis or magic show). "
                "Each card keeps its original catalog ID and sources, and shows a short removal reason. "
                "They are omitted from the main catalog, its counts and its filters, and they stay excluded on later syncs.</p>"
                "</div></details>"
            ),
        ),
        sources=[dict(id="deleted", label="Removed from the main catalog", kind="local",
                      share_url="data.json", check=dict(raw_count=len(entries)), status="live")],
        entry_count=len(entries),
        categories=cats,
        formats=data["formats"],
        entries=entries,
        sections=sections,
        unplaced_entry_ids=[],
    )
    open(os.path.join(dest, "catalog.js"), "w", encoding="utf-8").write(
        "window.CATALOG = " + dumps(C).rstrip("\n") + ";\n"
        "window.CATALOG_UI = {episodes: \"Episodes\", married: \"Married\", kids_status: \"Had kids before\", "
        "summary: \"Plot\"};\n"
    )
    log(f"wrote deleted/data.json ({len(entries)} excluded cards)")


def apply_watch_links(data, out):
    """Overlay curated free/legal 'Watch free' links (sources/watch-links.json) onto entries by exact
    title + year. The file is hand-curated and never scraped or overwritten; a link whose title/year no
    longer matches an entry is skipped (and logged), never re-targeted."""
    path = os.path.join(out, WATCH_LINKS)
    if not os.path.exists(path):
        path = os.path.join(os.path.dirname(HERE), WATCH_LINKS)
    if not os.path.exists(path):
        return
    with open(path, encoding="utf-8") as f:
        recs = json.load(f).get("records", [])
    by_key = defaultdict(list)
    for e in data["entries"]:
        by_key[(e["title"], e.get("year", ""))].append(e)
    for e in data["entries"]:      # a card absorbed by a merge rule (sources/merge-rules.json) keeps its links
        for ty in e.get("absorbed_titles", []):
            if (ty["title"], ty["year"]) not in by_key:
                by_key[(ty["title"], ty["year"])].append(e)
    hit = miss = 0
    for r in recs:
        targets = by_key.get((r.get("title", ""), r.get("year", "")), [])
        if len(targets) != 1:
            miss += 1
            continue
        e = targets[0]
        cur = e.setdefault("watch_links", [])
        for l in r.get("links", []):
            if l.get("url") and not any(c["url"] == l["url"] for c in cur):
                cur.append({k: l[k] for k in WATCH_FIELDS if l.get(k)})
        hit += 1
    data["watch_links_count"] = sum(1 for e in data["entries"] if e.get("watch_links"))
    log(f"watch-links: {hit} records applied, {miss} unmatched; {data['watch_links_count']} entries have links")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", default=os.path.dirname(HERE), help="repo/site root (default: repo root)")
    args = ap.parse_args()
    out = os.path.abspath(args.out)

    parsed, files_by_source, problems = {}, {}, []
    label_to_key = None
    for src in SOURCES:
        if src.get("local"):
            path = os.path.join(out, src["local"])
            if not os.path.exists(path):
                path = os.path.join(os.path.dirname(HERE), src["local"])
            try:
                with open(path, encoding="utf-8") as f:
                    known = {c["key"]: c["label"] for c in parsed[SOURCES[0]["id"]]["categories"]}
                    result = parse_local(src, json.load(f), known)
                result["status"] = "local"
                parsed[src["id"]] = result
                log(f"{src['id']}: local file {src['local']} check={json.dumps(result['check'])}")
            except Exception as exc:
                msg = f"{src['id']}: local source failed: {type(exc).__name__}: {exc}"
                if src["required"]:
                    raise SystemExit(msg + "; required source - nothing written")
                problems.append(msg + "; skipped")
            continue
        cache_path = os.path.join(out, "sources", src["id"] + ".json")
        result = None
        for attempt in range(1, ATTEMPTS + 1):   # retry: a page that is still rendering fails the check
            cap = asyncio.run(capture_sources([src]))[src["id"]]
            if "error" not in cap:
                try:
                    if cap["kind"] == "full":
                        result = parse_full(src, cap["payload"]); label_to_key = result["label_to_key"]
                    else:
                        result = parse_index(src, cap["payload"], label_to_key or {})
                    log(f"{src['id']}: attempt {attempt} kind={cap['kind']} "
                        f"check={json.dumps(result['check'], ensure_ascii=False)}")
                    if not result["check"]["ok"]:
                        cap = {"error": f"completeness check failed: {result['check']}"}; result = None
                except Exception as exc:
                    cap = {"error": f"parse failed: {type(exc).__name__}: {exc}"}; result = None
            if result is not None:
                break
            log(f"{src['id']}: attempt {attempt} failed: {cap['error']}")
        snap_dir = os.path.join(os.path.dirname(HERE), "original", src["id"])
        if result is None and os.path.isfile(os.path.join(snap_dir, "index.html")):
            # any live failure (timeout, unshared, changed page): rebuild from the committed snapshot
            log("WARNING", src["id"], "live extraction failed:", cap["error"], "- using committed snapshot")
            cap = asyncio.run(capture_sources([dict(src, _snapshot=True)]))[src["id"]]
            if "error" not in cap:
                try:
                    if cap["kind"] == "full":
                        result = parse_full(src, cap["payload"]); label_to_key = result["label_to_key"]
                    else:
                        result = parse_index(src, cap["payload"], label_to_key or {})
                    if not result["check"]["ok"]:
                        cap = {"error": f"snapshot completeness check failed: {result['check']}"}; result = None
                except Exception as exc:
                    cap = {"error": f"snapshot parse failed: {type(exc).__name__}: {exc}"}; result = None
            if result is not None:
                problems.append(f"{src['id']}: live share unavailable; built from committed snapshot")
        if result is None:
            msg = f"{src['id']}: {cap['error']}"
            if src["required"]:
                raise SystemExit(msg + "; required source - nothing written")
            if os.path.exists(cache_path) and label_to_key is not None:
                with open(cache_path, encoding="utf-8") as f:
                    cached = json.load(f)
                result = parse_index(src, cached, label_to_key)
                result["status"] = "cached (live extraction failed)"
                problems.append(msg + "; using last good snapshot")
            else:
                problems.append(msg + "; skipped (no cached snapshot)")
                continue
        else:
            result["status"] = "live"
            files_by_source[src["id"]] = cap["files"]
            if cap["kind"] == "index":
                result["cache"] = cap["payload"]
        parsed[src["id"]] = result
    for p in problems:
        log("WARNING", p)

    data, report, css, deleted_entries, jav_main_entries = build(parsed)
    apply_watch_links(data, out)
    write_deleted_catalog(deleted_entries, out)
    jav_total, jav_m, jav_a = write_japanese_adult_catalog(
        jav_main_entries, out,
        cat_label_map={c["key"]: c["label"] for c in data["categories"]}
    )
    log(f"wrote japanese-adult/data.json ({jav_total} entries: {jav_m} from main, {jav_a} from adult)")
    log(f"raw_counts={data['raw_counts']} after_dedupe={data['entry_count']} "
        f"merged_groups={len(report['merged_groups'])} (within={report['within_source_groups']}, "
        f"cross={report['cross_source_groups']}) index_only={report['index_only_records']} "
        f"local_only={report['local_only_records']} "
        f"unplaced={len(data['unplaced_entry_ids'])}")

    fetch_thumbs(data, out)
    blob = dumps(data)
    write(os.path.join(out, "data.json"), blob)
    write(os.path.join(out, "dedupe_report.json"), dumps(report))
    write(os.path.join(out, "assets", "data.js"), "window.CATALOG = " + blob.rstrip("\n") + ";\n")
    with open(os.path.join(HERE, "additions.css"), encoding="utf-8") as f:
        additions = f.read()
    css_lines = "\n".join(line[4:] if line.startswith("    ") else line for line in css.strip("\n").split("\n"))
    write(os.path.join(out, "assets", "style.css"), css_lines.strip() + "\n\n" + additions.strip() + "\n")
    for sid, p in parsed.items():
        if "cache" in p:
            write(os.path.join(out, "sources", sid + ".json"), dumps(p["cache"]))
    odir = os.path.join(out, "original")
    for sid, files in files_by_source.items():   # only refreshed when the live capture succeeded
        sdir = os.path.join(odir, sid)
        if os.path.isdir(sdir):
            shutil.rmtree(sdir)
        for rel, body in sorted(files.items()):
            write(os.path.join(sdir, rel), body)
    for stale in ("index.html", "assets"):         # layout before multi-source support
        path = os.path.join(odir, stale)
        if os.path.isdir(path):
            shutil.rmtree(path)
        elif os.path.exists(path):
            os.remove(path)
    log(f"wrote data.json ({len(blob)} bytes), {sum(1 for e in data['entries'] if e['thumbnail'])} thumbnails")


if __name__ == "__main__":
    main()

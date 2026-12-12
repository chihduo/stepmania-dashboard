#!/usr/bin/env python3
"""
Build a StepMania play-activity dashboard from a StepMania 5.1 'Save' folder.

Reads:
  <save>/LocalProfiles/<id>/Stats.xml -> preferred when present (most recently
                                         played, non-empty profile wins)
  <save>/MachineProfile/Stats.xml   -> fallback source; authoritative aggregates
                                       + per-song play counts
  <save>/Upload/*.xml               -> per-play event log (exact timestamps)

Writes:
  <out>/data.json                   -> everything the dashboard needs
  <out>/index.html                  -> copy of the dashboard page (from this dir)

Usage:
  python3 build_dashboard.py [SAVE_DIR] [OUT_DIR]
  defaults: SAVE_DIR=./savedata/Save (relative to repo) , OUT_DIR=./dashboard/public
"""
import sys, os, glob, json, collections, datetime, shutil, re, struct, hashlib, subprocess
import xml.etree.ElementTree as ET
try:
    from PIL import Image
except ImportError:
    Image = None  # banner conversion will be skipped

# StepMania occasionally writes invalid XML: raw '&' in song dirs and non-UTF-8
# bytes from odd folder names. Sanitize before parsing.
_AMP = re.compile(r'&(?!(?:amp|lt|gt|quot|apos|#\d+|#x[0-9A-Fa-f]+);)')
_CTRL = re.compile(r'[\x00-\x08\x0B\x0C\x0E-\x1F]')  # invalid XML 1.0 chars (keep \t\n\r)


def load_xml(path):
    """Parse possibly-malformed StepMania XML; returns the root Element."""
    with open(path, "rb") as f:
        s = f.read().decode("utf-8", errors="replace")
    s = _AMP.sub("&amp;", s)
    s = _CTRL.sub("", s)
    return ET.fromstring(s)

HERE = os.path.dirname(os.path.abspath(__file__))
SAVE_DIR = sys.argv[1] if len(sys.argv) > 1 else os.path.join(HERE, "..", "savedata", "Save")
OUT_DIR  = sys.argv[2] if len(sys.argv) > 2 else os.path.join(HERE, "public")

# StepMania grade tiers -> display letters, used only when config.json does NOT
# define gradeThresholds (see grade_letter). This matches the CURRENT default
# theme's 17-tier ladder (AAA★..D-), read straight from its grade graphics; a
# bundle recorded under a different theme may not line up, since grades are
# theme-defined. Users on a different scale set gradeThresholds to derive the
# letter from accuracy instead.
GRADE_MAP = {
    "Tier01": "AAA★", "Tier02": "AAA", "Tier03": "AA+", "Tier04": "AA",
    "Tier05": "AA-", "Tier06": "A+", "Tier07": "A", "Tier08": "A-",
    "Tier09": "B+", "Tier10": "B", "Tier11": "B-", "Tier12": "C+",
    "Tier13": "C", "Tier14": "C-", "Tier15": "D+", "Tier16": "D",
    "Tier17": "D-", "Failed": "F", "NoData": "-",
}
DIFF_ORDER = ["Beginner", "Easy", "Medium", "Hard", "Challenge", "Edit"]

# Ranking-table time windows (days), anchored at the LAST recorded play — "your
# most recent N days of activity" — so a break from the game never empties a
# tab. 365 renders as "12 months" in the UI (labels: WIN_LABELS in index.html).
# The dashboard uses the merged passing scores. Hide tabs when there are none.
WINDOW_SPANS = (7, 30, 90, 180, 365)

# App config. Portable settings (colors, topN, artistAliases) load from
# config.json next to this script; missing keys fall back to these defaults
# (deep-merge). Per-machine settings (playerName, liveDir) come from site.env
# or the environment instead — see load_site_env() and site.env.example.
DEFAULT_CONFIG = {
    "playerName": "",  # page title/header prefix; from site.env SM_PLAYER_NAME
    "liveDir": "",     # auto-deploy target; from site.env SM_LIVE_DIR. Empty = no auto-deploy.
    "colors": {
        "bars": {
            "plays": "#a4b8d4",          # light gray-blue
            "distinctSongs": "#5c7593",  # darker gray-blue
        },
        "lines": {
            "accuracy": "#37e0ff",
            "w1": "#ffcc55",
            "miss": "#ff6b6b",
        },
    },
    # How many rows to render in the Top Artists / Top Packs cards.
    "topN": {
        "artists": 15,
        "packs": 15,
    },
    "artistAliases": {},
}


# Artist normalization for de-duplication.
# Step 1: lowercase, strip apostrophes/quotes, normalize feat./featuring/ft.
# Step 2: strip everything that's not a "word character" (Python re's \w is
#         Unicode-aware, so CJK/Hangul/etc. survive; only ASCII punctuation,
#         spaces, hyphens, ☆, *, etc. are removed).
# This merges TWICE/Twice, Girls' Generation/Girls Generation, T-ara/T ARA/
# T-Ari, GFRIEND/G-Friend, 4Minute/4 Minute, BLACKPINK/Black Pink/BLack Pink,
# Ryu☆/Ryu*/Ryu in feat. credits, etc.
_APOS_QUOTES = re.compile(r'[‘’‚‛′ʼ\'“”„‟″"]')
_FEAT = re.compile(r'\b(featuring|feat\.?|ft\.?)\b')
_NONWORD = re.compile(r'\W+', re.UNICODE)


def normalize_artist(name):
    """Aggressive Unicode-aware artist key. '' if name is empty."""
    if not name:
        return ""
    s = name.strip().lower()
    s = _APOS_QUOTES.sub('', s)
    s = _FEAT.sub('feat', s)
    s = _NONWORD.sub('', s)
    return s


def deep_merge(base, override):
    """Recursive dict merge — override wins on leaf keys."""
    out = dict(base)
    for k, v in (override or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def load_site_env():
    """Parse site.env (KEY="value" lines) next to this script into a dict.

    Holds this machine's settings (see site.env.example); the shell scripts
    source the same file. Comments
    (# ...) and blank lines are ignored. Returns {} if absent/unreadable.
    """
    path = os.path.join(HERE, "site.env")
    vals = {}
    try:
        with open(path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, val = line.split("=", 1)
                vals[key.strip()] = val.strip().strip('"').strip("'")
    except OSError:
        pass
    return vals


def load_config():
    path = os.path.join(HERE, "config.json")
    cfg = DEFAULT_CONFIG
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                user = json.load(f)
            user.pop("comment", None)  # ignore comment field if present
            cfg = deep_merge(DEFAULT_CONFIG, user)
        except (json.JSONDecodeError, OSError) as e:
            print(f"Warning: config.json unreadable ({e}); using defaults.")
    # Overlay per-machine settings: environment wins, then site.env, then
    # whatever config.json/defaults gave (so an old config.json that still
    # carries these keys keeps working).
    site = load_site_env()
    cfg = dict(cfg)
    cfg["playerName"] = (os.environ.get("SM_PLAYER_NAME")
                         or site.get("SM_PLAYER_NAME")
                         or cfg.get("playerName") or "")
    cfg["liveDir"] = (os.environ.get("SM_LIVE_DIR")
                      or site.get("SM_LIVE_DIR")
                      or cfg.get("liveDir") or "")
    return cfg


def grade_letter(tier, pct, cfg):
    """Display letter for one play.

    If config.json defines gradeThresholds, derive the letter from PercentDP so
    grades track accuracy consistently across themes/versions; otherwise fall
    back to StepMania's recorded tier via GRADE_MAP. Failed/NoData are always
    F/- regardless of mode. Mirrors displayGrade() in index.html.
    """
    if tier == "Failed":
        return "F"
    if tier == "NoData":
        return "-"
    thr = (cfg or {}).get("gradeThresholds")
    if thr and pct is not None:
        for g in thr:
            if pct >= g.get("min", 0):
                return g.get("letter", "")
        return thr[-1].get("letter", "")
    return GRADE_MAP.get(tier, tier or "")


# Grades hidden from the ranking list and recent plays (D and below, plus F).
# Letter-based so it works in both display modes. Only affects those two lists —
# KPIs, timeline and breakdown charts include passing D grades.
def grade_hidden(letter):
    return letter == "F" or (bool(letter) and letter[0] == "D")


def txt(node, tag, default=""):
    if node is None:
        return default
    v = node.findtext(tag)
    return v if v is not None else default


def fnum(s, default=0.0):
    try:
        return float(s)
    except (TypeError, ValueError):
        return default


def inum(s, default=0):
    try:
        return int(float(s))
    except (TypeError, ValueError):
        return default


def song_parts(d):
    """Return (pack, song_folder_name) from a 'Songs/Pack/SongFolder/' dir string."""
    p = d.strip().rstrip("/")
    parts = [x for x in p.split("/") if x]
    if not parts:
        return ("(unknown)", "(unknown)")
    if parts[0].lower() in ("songs", "additionalsongs"):
        parts = parts[1:]
    if len(parts) >= 2:
        return (parts[0], parts[-1])
    if len(parts) == 1:
        return ("(loose)", parts[0])
    return ("(unknown)", "(unknown)")


# --- Song metadata (artist/title) from StepMania's song cache ----------------
# StepMania caches each song's tags in Cache/Songs/<mangled-dir> (SSC format).
# The filename is the song Dir with leading/trailing '/' stripped and '/' plus a
# set of invalid UTF-8 lead bytes replaced by '_' (see SongCacheIndex::GetCacheFilePath).
_INVALID_CACHE = set("/") | {chr(b) for b in
    (0xc0, 0xc1, 0xf5, 0xf6, 0xf7, 0xf8, 0xf9, 0xfa, 0xfb, 0xfc, 0xfd, 0xfe, 0xff)}


def cache_filename(d):
    s = d
    if s.startswith("/"):
        s = s[1:]
    if s.endswith("/"):
        s = s[:-1]
    return "".join("_" if c in _INVALID_CACHE else c for c in s)


def chart_meter(value):
    """Return the dashboard rating, or None for an unusable song-cache value."""
    return value if type(value) is int and 0 <= value <= 1000 else None


def _parse_chart_blocks(text):
    """Parse #NOTEDATA blocks from an SSC cache file.

    Returns {(stepstype, difficulty): {'meter': int|None, 'radar': {...}}}.
    Multiple charts with the same (stepstype, difficulty) — last one wins
    (rare; only for Edit charts authored side-by-side).

    `#RADARVALUES` has 14 numbers per chart (per player; doubles lists them twice):
    stream, voltage, air, freeze, chaos, notes, tapsAndHolds, jumps, holds,
    mines, hands, rolls, lifts, fakes.  The first 5 are 0–1 normalized
    (chart difficulty profile); the rest are raw counts.
    """
    out = {}
    # Each chart starts with '#NOTEDATA:;'.  First slice (before any #NOTEDATA)
    # is the song-level header — skip it.
    blocks = text.split("#NOTEDATA:;")[1:]
    for blk in blocks:
        st = re.search(r"#STEPSTYPE:([^;]*);", blk)
        df = re.search(r"#DIFFICULTY:([^;]*);", blk)
        if not (st and df):
            continue
        stepstype, difficulty = st.group(1).strip(), df.group(1).strip()
        mt = re.search(r"#METER:([^;]*);", blk)
        meter = inum(mt.group(1)) if mt else None
        radar = {}
        rv = re.search(r"#RADARVALUES:([^;]*);", blk)
        if rv:
            try:
                nums = [float(x) for x in rv.group(1).split(",") if x.strip()]
            except ValueError:
                nums = []
            if len(nums) >= 5:
                radar = {
                    "stream":  round(nums[0], 3),
                    "voltage": round(nums[1], 3),
                    "air":     round(nums[2], 3),
                    "freeze":  round(nums[3], 3),
                    "chaos":   round(nums[4], 3),
                }
                if len(nums) >= 9:
                    radar["notes"] = int(nums[5])
                    radar["jumps"] = int(nums[7])
                    radar["holds"] = int(nums[8])
        out[(stepstype, difficulty)] = {"meter": meter, "radar": radar}
    return out


def make_meta_lookup(cache_songs_dir):
    """Return get(dir)->{'artist','title','charts'}, memoized.

    'charts' maps (stepstype, difficulty) -> {'meter', 'radar'} extracted from
    the SSC cache.  Lookup is case-insensitive: recorded song dirs sometimes
    differ in case from the on-disk cache filename (e.g. 'DDR K-POP' vs
    'DDR K-Pop'), and Linux is case-sensitive while the original Windows
    filesystem was not.
    """
    memo = {}
    stats = {"hit": 0, "miss": 0}
    # index: lowercased cache filename -> actual filename
    index = {}
    if cache_songs_dir and os.path.isdir(cache_songs_dir):
        for fn in os.listdir(cache_songs_dir):
            index[fn.lower()] = fn

    def tag(text, name):
        m = re.search(r"#" + name + r":(.*?);", text, re.S)
        return m.group(1).strip() if m else ""

    def get(d):
        if d in memo:
            return memo[d]
        meta = {"artist": "", "title": "", "charts": {}, "banner_file": ""}
        if index:
            fn = index.get(cache_filename(d).lower())
            if fn:
                text = open(os.path.join(cache_songs_dir, fn), "rb").read().decode("utf-8", errors="replace")
                meta["artist"] = tag(text, "ARTIST") or tag(text, "ARTISTTRANSLIT")
                meta["title"] = tag(text, "TITLE") or tag(text, "TITLETRANSLIT")
                meta["banner_file"] = tag(text, "BANNER")
                meta["charts"] = _parse_chart_blocks(text)
                stats["hit"] += 1
            else:
                stats["miss"] += 1
        memo[d] = meta
        return meta

    get.stats = stats
    return get


def score_dict(hs):
    """Convert a <HighScore> element (from Stats.xml or an Upload file — the
    node shape is identical) into the compact per-score dict the modal uses."""
    tn = hs.find("TapNoteScores")
    hn = hs.find("HoldNoteScores")
    so = {
        "dt":    txt(hs, "DateTime"),
        "pct":   round(fnum(txt(hs, "PercentDP")), 4),
        "grade": txt(hs, "Grade"),
        "sc":    inum(txt(hs, "Score")),
        "co":    inum(txt(hs, "MaxCombo")),
        "sv":    round(fnum(txt(hs, "SurviveSeconds")), 1),
    }
    if tn is not None:
        so["j"] = [
            inum(txt(tn, "W1")), inum(txt(tn, "W2")),
            inum(txt(tn, "W3")), inum(txt(tn, "W4")),
            inum(txt(tn, "W5")), inum(txt(tn, "Miss")),
        ]
    if hn is not None:
        so["h"] = [
            inum(txt(hn, "Held")), inum(txt(hn, "LetGo")),
            inum(txt(hn, "MissedHold")),
        ]
    mods = txt(hs, "Modifiers")
    # Skip the user's near-universal default to keep JSON small.
    if mods and mods != "Overhead":
        so["m"] = mods
    if txt(hs, "Guid"):
        so["id"] = txt(hs, "Guid")
    return so


def score_fingerprint(sc):
    return tuple(json.dumps(sc.get(k), sort_keys=True) for k in ("dt", "pct", "grade", "sc", "co", "sv", "j", "h", "m"))


def merge_upload_scores(songs, upload_scores):
    """Union per-play Upload scores into the per-chart score lists from
    Stats.xml.

    StepMania writes Upload/*.xml immediately after every play but only
    flushes the machine profile (Stats.xml) periodically / on exit, so a
    bundle exported mid-session has plays in the upload log that Stats.xml
    doesn't know yet. Without this merge those plays show in 'Recent plays'
    but are missing from the song modal's score table. Match retained high scores by their full score fingerprint, not timestamp alone.
    Returns the number of merged plays."""
    merged = 0
    for s in songs:
        touched = False
        for c in s["charts"]:
            extra = upload_scores.get((s["dir"], c["stepstype"], c["diff"]))
            if not extra:
                continue
            have_ids = {sc.get("id") for sc in c["scores"] if sc.get("id")}
            # Legacy Stats.xml has no event GUID. Match each retained score once.
            legacy = collections.Counter(score_fingerprint(sc) for sc in c["scores"] if not sc.get("id"))
            new = []
            for sc in extra:
                if not sc["dt"] or (sc.get("id") and sc["id"] in have_ids):
                    continue
                fp = score_fingerprint(sc)
                if legacy[fp]:
                    legacy[fp] -= 1
                    continue
                new.append(sc.copy())  # Each chart can flag duplicate Edit entries independently.
                if sc.get("id"):
                    have_ids.add(sc["id"])
            if not new:
                continue
            c["scores"].extend(new)
            c["scores"].sort(key=lambda x: x["dt"], reverse=True)
            c["plays"] = max(c["plays"], len(c["scores"]))
            lp = max(sc["dt"][:10] for sc in new)
            if lp > (c["lastPlayed"] or ""):
                c["lastPlayed"] = lp
            merged += len(new)
            touched = True
        if touched:
            # Roll the merged plays up into the song-level summary fields.
            s["last"] = max(s["last"], max(c["lastPlayed"] or "" for c in s["charts"]))
            best = max((sc["pct"], sc["grade"]) for c in s["charts"] for sc in c["scores"]
                       if c["scores"]) if any(c["scores"] for c in s["charts"]) else None
            if best and (s["bestPct"] is None or best[0] > s["bestPct"]):
                s["bestPct"], s["bestGrade"] = best
            s["plays"] = max(s["plays"], sum(c["plays"] for c in s["charts"]))
            s["diffs"] = {}
            for c in s["charts"]:
                s["diffs"][c["diff"]] = s["diffs"].get(c["diff"], 0) + c["plays"]
    return merged


# --------------------------------------------------------------------------
# 1) Stats.xml : GeneralData aggregates + SongScores (authoritative play counts)
# --------------------------------------------------------------------------
def _artist_alias_lookup(aliases):
    """artistAliases config -> {normalized variant: (canonical_norm, display)}.

    Stored as a tuple so callers can both redirect the bucket key (so variants
    merge into one group) AND remember the display name (so the canonical wins
    over the most-played raw variant)."""
    alias_lookup = {}
    for canonical, variants in (aliases or {}).items():
        if not canonical or canonical.startswith("_"):
            continue  # skip _comment etc.
        canonical_norm = normalize_artist(canonical)
        if not canonical_norm:
            continue
        for v in [canonical] + list(variants or []):
            k = normalize_artist(v)
            if k:
                alias_lookup[k] = (canonical_norm, canonical)
    return alias_lookup


def build_artist_canon(songs, aliases):
    """Map raw artist spelling -> the one display form the dashboard shows.

    Same rules as aggregate_artists: spelling variants group via
    normalize_artist(); an artistAliases canonical wins the group's name,
    otherwise its most-played raw spelling does. Applying this to every song
    keeps one artist from appearing as GFRIEND / G-Friend / GFriend across
    the ranking table, modal and recent plays. Only remapped spellings are
    returned (identity entries omitted)."""
    alias_lookup = _artist_alias_lookup(aliases)
    groups = {}
    for s in songs:
        raw = (s.get("artist") or "").strip()
        if not raw:
            continue
        k = normalize_artist(raw)
        if not k:
            continue
        canonical = None
        if k in alias_lookup:
            k, canonical = alias_lookup[k]
        g = groups.setdefault(k, {"canon": None, "variants": collections.Counter()})
        if canonical and not g["canon"]:
            g["canon"] = canonical
        g["variants"][raw] += s.get("plays", 0) or 1
    canon_map = {}
    for g in groups.values():
        display = g["canon"] or g["variants"].most_common(1)[0][0]
        for raw in g["variants"]:
            if raw != display:
                canon_map[raw] = display
    return canon_map


def aggregate_artists(songs, aliases):
    """Group songs by normalized artist; return top list sorted by plays.

    `aliases` maps canonical-display-name -> [list of variant strings to
    force into the same group]. Normalization is applied to both sides.
    `songs` is the list of song dicts emitted by parse_stats (each has
    'artist' and 'plays').

    Returns: [{artist, plays, songs, variants}] sorted by plays desc.
    """
    alias_lookup = _artist_alias_lookup(aliases)

    # Bucket by normalized key (or aliased canonical key)
    buckets = {}  # key -> {display, plays, songs, variants{raw:plays}}
    for s in songs:
        raw = (s.get("artist") or "").strip()
        if not raw:
            continue
        raw_key = normalize_artist(raw)
        if not raw_key:
            continue
        if raw_key in alias_lookup:
            bucket_key, canonical_display = alias_lookup[raw_key]
        else:
            bucket_key, canonical_display = raw_key, None
        b = buckets.setdefault(bucket_key, {
            "display": canonical_display,
            "plays": 0, "songs": 0, "variants": collections.Counter(),
        })
        # If this song's variant supplies a canonical display and an earlier
        # song in the same bucket didn't, set it now.
        if canonical_display and not b["display"]:
            b["display"] = canonical_display
        b["plays"] += s["plays"]
        b["songs"] += 1
        b["variants"][raw] += s["plays"]

    # Pick display name: alias override wins; else the most-played variant
    out = []
    for b in buckets.values():
        display = b["display"] or b["variants"].most_common(1)[0][0]
        out.append({
            "artist": display, "plays": b["plays"], "songs": b["songs"],
            "variants": len(b["variants"]),
        })
    out.sort(key=lambda x: -x["plays"])
    return out


def group_song_folders(songs, aliases):
    """Group approved duplicate folders before applying per-play uploads or retention.

    The input is a single snapshot. Counters from distinct folders add within
    that snapshot. Combining two snapshots is still the retention layer's job.
    """
    grouped = {}
    for song in sorted(songs, key=lambda s: s["dir"] in aliases):
        source = song["dir"]
        target = aliases.get(source, source)
        if source != target:
            song["dir"] = target
            song["pack"] = song_parts(target)[0]
            if song.get("bannerSource") == "pack":
                song.pop("bannerSource")
                song["banner"] = ""
            for chart in song["charts"]:
                for score in chart["scores"]:
                    if score.get("id"):
                        score["sourceDir"] = source
        if target not in grouped:
            grouped[target] = song
            continue
        if source == target:
            raise ValueError(f"Duplicate song directory: {target}")
        keep = grouped[target]
        charts = {}
        for chart in keep["charts"] + song["charts"]:
            key = (chart["stepstype"], chart["diff"])
            if key not in charts:
                charts[key] = chart
                continue
            if key[1] == "Edit":
                raise ValueError(f"Ambiguous Edit charts in folder merge: {target}")
            c = charts[key]
            c["plays"] += chart["plays"]
            c["scores"].extend(chart["scores"])
            c["scores"].sort(key=lambda score: score["dt"], reverse=True)
            c["lastPlayed"] = max(c.get("lastPlayed") or "", chart.get("lastPlayed") or "")
            if c.get("meter") is None:
                c["meter"] = chart.get("meter")
            if not c.get("radar"):
                c["radar"] = chart.get("radar") or {}
        keep["charts"] = list(charts.values())
        keep["plays"] += song["plays"]
        keep["last"] = max(keep.get("last") or "", song.get("last") or "")
        diffs = collections.Counter(keep.get("diffs", {}))
        diffs.update(song.get("diffs", {}))
        keep["diffs"] = dict(diffs)
        if song.get("bestPct") is not None and (
                keep.get("bestPct") is None or song["bestPct"] > keep["bestPct"]):
            keep["bestPct"], keep["bestGrade"] = song["bestPct"], song["bestGrade"]
        if not keep.get("artist"):
            keep["artist"] = song.get("artist", "")
        if song.get("banner") and (not keep.get("banner") or keep.get("bannerSource") == "pack"):
            keep["banner"] = song["banner"]
            keep.pop("bannerSource", None)
    return list(grouped.values())


def aggregate_packs(songs):
    totals = {}
    for song in songs:
        pack = totals.setdefault(song["pack"], {"pack": song["pack"], "plays": 0, "songs": 0})
        pack["plays"] += song["plays"]
        pack["songs"] += 1
    return sorted(totals.values(), key=lambda pack: -pack["plays"])


def parse_stats(stats_path, meta, banner=lambda d: "", song_aliases=None):
    root = load_xml(stats_path)
    gd = root.find("GeneralData")

    totals = {
        "sessions": inum(txt(gd, "TotalSessions")),
        "sessionSeconds": inum(txt(gd, "TotalSessionSeconds")),
        "gameplaySeconds": inum(txt(gd, "TotalGameplaySeconds")),
        "calories": round(fnum(txt(gd, "TotalCaloriesBurned")), 1),
        "dancePoints": inum(txt(gd, "TotalDancePoints")),
        "songsPlayed": inum(txt(gd, "NumTotalSongsPlayed")),
        "tapsAndHolds": inum(txt(gd, "TotalTapsAndHolds")),
        "jumps": inum(txt(gd, "TotalJumps")),
        "holds": inum(txt(gd, "TotalHolds")),
        "rolls": inum(txt(gd, "TotalRolls")),
        "mines": inum(txt(gd, "TotalMines")),
        "hands": inum(txt(gd, "TotalHands")),
        "lifts": inum(txt(gd, "TotalLifts")),
    }
    profile = {
        "displayName": txt(gd, "DisplayName"),
        "guid": txt(gd, "Guid"),
        "lastPlayed": txt(gd, "LastPlayedDate"),
        "isMachine": txt(gd, "IsMachine") == "1",
    }

    def kv_section(tag, keymap=None):
        node = gd.find(tag) if gd is not None else None
        out = {}
        if node is not None:
            for c in node:
                out[c.tag] = inum(c.text)
        return out

    by_difficulty = kv_section("NumSongsPlayedByDifficulty")
    by_grade = kv_section("NumStagesPassedByGrade")

    by_style = []
    bs = gd.find("NumSongsPlayedByStyle") if gd is not None else None
    if bs is not None:
        for c in bs:
            g = c.get("Game", ""); st = c.get("Style", "")
            label = f"{g}-{st}".strip("-") or c.tag
            by_style.append({"label": label, "count": inum(c.text)})
    by_style.sort(key=lambda x: -x["count"])

    # Daily calories (CalorieData is a child of <Stats>, not <GeneralData>)
    cal = []
    cd = root.find("CalorieData")
    if cd is not None:
        for c in cd.findall("CaloriesBurned"):
            cal.append((c.get("Date", ""), round(fnum(c.text), 1)))
    cal.sort()

    # SongScores -> per song aggregate (and per-chart score detail for the modal)
    songs = []
    ss = root.find("SongScores")
    if ss is not None:
        for s in ss.findall("Song"):
            d = s.get("Dir", "")
            # Skip theme-internal placeholders / empty dirs (not real songs)
            if not d.startswith(("Songs/", "AdditionalSongs/")):
                continue
            pack, name = song_parts(d)
            m = meta(d)
            plays = 0
            last = ""
            best_pct = None
            best_grade = None
            diffs = {}
            charts = []  # per-chart detail for the modal
            for st in s.findall("Steps"):
                diff = st.get("Difficulty", "?")
                stepstype = st.get("StepsType", "")
                hsl = st.find("HighScoreList")
                n = inum(txt(hsl, "NumTimesPlayed"))
                plays += n
                diffs[diff] = diffs.get(diff, 0) + n
                lp = txt(hsl, "LastPlayed")
                if lp > last:
                    last = lp
                # Per-score detail for the modal — compact field names since this
                # array can run thousands of entries across all songs.
                chart_scores = []
                for hs in (hsl.findall("HighScore") if hsl is not None else []):
                    pct = fnum(txt(hs, "PercentDP"), -1)
                    if pct >= 0 and (best_pct is None or pct > best_pct):
                        best_pct = pct
                        best_grade = txt(hs, "Grade")
                    chart_scores.append(score_dict(hs))
                chart_scores.sort(key=lambda x: x["dt"], reverse=True)
                cm = m["charts"].get((stepstype, diff), {})
                raw_meter = cm.get("meter")
                meter = chart_meter(raw_meter)
                if raw_meter is not None and meter is None:
                    print(f"Ignoring out-of-range chart meter {raw_meter!r} for {d!r} ({stepstype!r}, {diff!r})")
                charts.append({
                    "diff": diff,
                    "stepstype": stepstype,
                    "meter": meter,
                    "radar": cm.get("radar") or {},
                    "plays": n,
                    "lastPlayed": lp,
                    "scores": chart_scores,
                })
            if plays <= 0:
                continue
            # Sort charts by difficulty order; unknown diffs go last.
            charts.sort(key=lambda c: (DIFF_ORDER.index(c["diff"])
                                       if c["diff"] in DIFF_ORDER else 99))
            songs.append({
                "song": m["title"] or name, "artist": m["artist"], "pack": pack,
                "dir": d, "plays": plays,
                "banner": banner(d),
                "last": last,
                "bestPct": round(best_pct, 4) if best_pct is not None else None,
                "bestGrade": best_grade or "",
                "diffs": diffs,
                "charts": charts,
            })

    if song_aliases:
        songs = group_song_folders(songs, song_aliases)
    packs = aggregate_packs(songs)
    songs.sort(key=lambda x: (-x["plays"], x["song"].lower()))
    all_song_count = len(songs)

    return {
        "profile": profile, "totals": totals,
        "byDifficulty": by_difficulty, "byGrade": by_grade, "byStyle": by_style,
        "calorieSeries": cal, "songs": songs, "packs": packs,
        "distinctSongs": all_song_count,
    }


# --------------------------------------------------------------------------
# 2) Upload/*.xml : per-play event log (exact timestamps)
# --------------------------------------------------------------------------
def parse_uploads(upload_dir, meta, banner=lambda d: "", cfg=None, song_aliases=None):
    files = sorted(glob.glob(os.path.join(upload_dir, "*.xml")))
    by_chart = collections.defaultdict(list)
    plays = []
    seen_guids = set()
    for f in files:
        try:
            root = load_xml(f)
        except ET.ParseError:
            continue
        for h in root.findall(".//HighScoreForASongAndSteps"):
            song_node = h.find("Song")
            original_dir = song_node.get("Dir", "") if song_node is not None else ""
            d = song_aliases.get(original_dir, original_dir) if song_aliases else original_dir
            steps_node = h.find("Steps")
            diff = steps_node.get("Difficulty", "?") if steps_node is not None else "?"
            stepstype = steps_node.get("StepsType", "") if steps_node is not None else ""
            hs = h.find("HighScore")
            guid = txt(hs, "Guid")
            if guid and guid in seen_guids:
                continue
            if guid:
                seen_guids.add(guid)
            dt = txt(hs, "DateTime")
            if not dt:
                continue
            try:
                t = datetime.datetime.strptime(dt, "%Y-%m-%d %H:%M:%S")
            except ValueError:
                continue
            score = score_dict(hs)
            if d:
                if d != original_dir:
                    score["sourceDir"] = original_dir
                by_chart[(d, stepstype, diff)].append(score)
            plays.append((t, d, diff, score))

    # Keep the unfiltered log totals for sync's history checks, including failures.
    result = play_activity(plays, meta, banner, cfg)
    result["uploadScores"] = by_chart
    return result


def play_activity(plays, meta, banner, cfg):
    """Build aligned charts, recent rows and ranking windows for one set of plays."""
    daily = collections.Counter()
    monthly = collections.Counter()
    # Per-month skill aggregates for the combo chart.
    # Accuracy = mean(PercentDP) per play (so each play weighted equally).
    # W1% and Miss% = note-count-weighted (sum_w1 / sum_total_hits) so a long
    # song doesn't get drowned out by ten short ones.
    # Failed plays are excluded from all three (see the guard below).
    m_pct_sum = collections.Counter()
    m_pct_n   = collections.Counter()
    m_w1   = collections.Counter()
    m_miss = collections.Counter()
    m_taps = collections.Counter()
    m_dirs = collections.defaultdict(set)   # distinct song dirs per month
    # Converted charts are recorded as Edit. Only missing or unknown tiers
    # use the historical Medium fallback in the monthly bars.
    m_by_diff = collections.defaultdict(collections.Counter)
    hour = [0] * 24
    dow = [0] * 7
    recent = []  # keep all, trim later
    all_plays = []  # (datetime, song dir) — feeds the ranking window counts
    total = 0
    first = last = None
    for t, d, diff, score in plays:
        total += 1
        day = t.date().isoformat()
        mo  = t.strftime("%Y-%m")
        daily[day] += 1
        monthly[mo] += 1
        m_by_diff[mo][diff if diff in DIFF_ORDER else "Medium"] += 1
        if d:
            m_dirs[mo].add(d)
        hour[t.hour] += 1
        dow[t.weekday()] += 1  # 0=Mon
        if first is None or t < first:
            first = t
        if last is None or t > last:
            last = t
        grade = score["grade"]
        pct = score["pct"]
        if passing_grade(score, cfg):
            if pct >= 0:
                m_pct_sum[mo] += pct
                m_pct_n[mo] += 1
            judgments = score.get("j")
            if judgments:
                m_w1[mo] += judgments[0]
                m_miss[mo] += judgments[5]
                m_taps[mo] += sum(judgments)
        if d:
            all_plays.append((t, d))
        pack, name = song_parts(d)
        m = meta(d)
        recent.append({
            "_dir": d,
            "dt": score["dt"], "song": m["title"] or name, "artist": m["artist"],
            "pack": pack, "diff": diff, "pct": pct, "grade": grade,
            "score": score["sc"], "combo": score["co"],
        })
    recent.sort(key=lambda x: x["dt"], reverse=True)
    recent = [r for r in recent
              if not grade_hidden(grade_letter(r.get("grade") or "", r.get("pct"), cfg))]
    # Resolve banners only for the trimmed list — keeps conversion cost bounded.
    # 'dir' is kept on each row so the modal click handler can find the
    # matching song record in DATA.songs.
    for r in recent[:150]:
        r["dir"] = r["_dir"]
        r["banner"] = banner(r.pop("_dir"))
    for r in recent[150:]:
        r.pop("_dir", None)
    # Per-song play counts for each ranking window, anchored at the last play
    # (see WINDOW_SPANS). Empty when the log has no plays.
    win_counts = {}
    if last is not None:
        for span in WINDOW_SPANS:
            cut = last - datetime.timedelta(days=span)
            c = collections.Counter()
            for t, d in all_plays:
                if t > cut:
                    c[d] += 1
            win_counts[span] = c

    # Build the monthly skill series aligned with playsMonthly months.
    months_sorted = sorted(monthly)
    distinct_m = [[mo, len(m_dirs[mo])] for mo in months_sorted]
    plays_by_diff_m = [[mo, {diff: m_by_diff[mo][diff] for diff in DIFF_ORDER}] for mo in months_sorted]
    accuracy_m = [[mo, round(100 * m_pct_sum[mo] / m_pct_n[mo], 2) if m_pct_n[mo] else None] for mo in months_sorted]
    w1pct_m    = [[mo, round(100 * m_w1[mo]      / m_taps[mo],  2) if m_taps[mo]  else None] for mo in months_sorted]
    misspct_m  = [[mo, round(100 * m_miss[mo]    / m_taps[mo],  2) if m_taps[mo]  else None] for mo in months_sorted]

    return {
        "recordedPlays": total,
        "firstPlay": first.isoformat(sep=" ") if first else "",
        "lastPlay": last.isoformat(sep=" ") if last else "",
        "playsDaily": [[day, daily[day]] for day in sorted(daily)],
        "playsMonthly": [[mo, monthly[mo]] for mo in months_sorted],
        "playsMonthlyByDifficulty": plays_by_diff_m,
        "distinctSongsMonthly": distinct_m,
        "accuracyMonthly": accuracy_m,
        "w1PctMonthly": w1pct_m,
        "missPctMonthly": misspct_m,
        "hourOfDay": hour,
        "dayOfWeek": dow,
        "recent": recent[:150],
        "windowCounts": win_counts,  # consumed as per-song "pw", not emitted
    }


def passing_grade(score, cfg):
    # A recorded tier is positive evidence of a pass. Never infer completion
    # from the accuracy alone, or discard valid D grades hidden by the lists.
    grade = score["grade"]
    return (bool(re.fullmatch(r"Tier(?:0[1-9]|1\d|20)", grade))
            and grade_letter(grade, score["pct"], cfg) != "F")


def elapsed_seconds(score):
    """SurviveSeconds advances with music speed. A bare 2x changes only scrolling."""
    seconds = score.get("sv", 0)
    match = re.search(r"(?:^|[\s,])(\d+(?:\.\d+)?)xMusic(?=$|[\s,])", score.get("m", ""), re.I)
    rate = float(match[1]) if match else 1.0
    return seconds / rate if 0 < seconds < float("inf") and rate > 0 else 0


def upload_only_charts(songs, by_chart, meta, banner):
    """Include plays the snapshot hasn't seen yet without adding profile counters."""
    known = {(s["dir"], c["stepstype"], c["diff"]) for s in songs for c in s["charts"]}
    extra = {}
    for (d, style, diff), scores in by_chart.items():
        if (d, style, diff) in known or not d.startswith(("Songs/", "AdditionalSongs/")):
            continue
        m = meta(d)
        if d not in extra:
            pack, name = song_parts(d)
            extra[d] = {"dir": d, "song": m["title"] or name, "artist": m["artist"],
                        "pack": pack, "banner": banner(d), "charts": []}
        cm = m["charts"].get((style, diff), {})
        extra[d]["charts"].append({
            "stepstype": style, "diff": diff, "meter": chart_meter(cm.get("meter")),
            "radar": cm.get("radar") or {},
            "scores": sorted(scores, key=lambda s: s["dt"], reverse=True),
        })
    return list(extra.values())


def mirrored_upload_ids(charts):
    """Identify copies of an upload matched to a legacy score under a sibling Edit.

    Older exports key charts only by style and difficulty. A matching profile
    score has no event ID, while the same upload can appear with its ID on a
    second chart. Reserve one ID per exact match, preserving distinct retries.
    """
    groups = collections.defaultdict(list)
    for chart in charts:
        groups[chart["stepstype"], chart["diff"]].append(chart)
    for group in groups.values():
        if len(group) < 2:
            continue
        legacy = collections.Counter()
        uploads = {}
        for chart in group:
            for score in chart["scores"]:
                if score.get("id"):
                    uploads[score["id"]] = score_fingerprint(score)
                else:
                    legacy[score_fingerprint(score)] += 1
        for guid, key in uploads.items():
            if legacy[key]:
                legacy[key] -= 1
                yield guid


def add_clear_stats(data):
    """Project the merged history onto dated passing scores. Run after retention too.

    Raw profile counters and upload counts must stay intact for sync verification.
    Keep scores in one place so rankings and chart details use the same selection
    as the overview, including when one upload appears under several Edit charts.
    """
    cfg = data["theme"]
    songs = {}
    plays = []
    seen = set()
    counts = collections.Counter()
    grades = collections.Counter()
    difficulty = collections.Counter()
    seconds = 0.0
    timed = hits = judged = 0
    for song in data["songs"] + data["uploadOnly"]:
        d = song["dir"]
        songs.setdefault(d, song)
        seen.update(mirrored_upload_ids(song["charts"]))
        for chart in song["charts"]:
            for score in chart["scores"]:
                score["excluded"] = True
                guid = score.get("id")
                if not passing_grade(score, cfg) or (guid and guid in seen):
                    continue
                try:
                    t = datetime.datetime.strptime(score["dt"], "%Y-%m-%d %H:%M:%S")
                except ValueError:
                    continue
                if guid:
                    seen.add(guid)
                del score["excluded"]
                diff = chart["diff"]
                plays.append((t, d, diff, score))
                counts[d] += 1
                grades[score["grade"]] += 1
                difficulty[diff if diff in DIFF_ORDER else "Medium"] += 1
                elapsed = elapsed_seconds(score)
                if elapsed:
                    seconds += elapsed
                    timed += 1
                if score.get("j"):
                    hits += sum(score["j"][:5])
                    judged += 1

    def meta(d):
        return {"title": songs[d]["song"], "artist": songs[d]["artist"]}

    view = play_activity(plays, meta, lambda d: songs[d]["banner"], cfg)
    windows = view.pop("windowCounts")
    for song in data["songs"] + data["uploadOnly"]:
        d = song["dir"]
        song.pop("pw", None)
        pw = {str(span): values[d] for span, values in windows.items() if values[d]}
        if pw:
            song["pw"] = pw
    by_song = [dict(songs[d], plays=n) for d, n in counts.items()]
    view.update({
        "totals": {"songsPlayed": len(plays), "gameplaySeconds": round(seconds),
                   "timedPlays": timed, "stepsHit": hits, "judgedPlays": judged},
        "distinctSongs": len(counts), "byGrade": grades, "byDifficulty": difficulty,
        "packs": aggregate_packs(by_song),
        "artists": aggregate_artists(by_song, cfg.get("artistAliases", {})),
        "playWindows": ({"anchor": view["lastPlay"], "spans": list(WINDOW_SPANS)}
                        if windows else None),
    })
    data["cleared"] = view


# --- Banner cache (Cache/Banners) -------------------------------------------
# Each file: 32-byte SurfaceHeader (8 LE uint32: w,h,pitch,Rmask,Gmask,Bmask,Amask,bpp)
# then raw pixel bytes. All song banners in this user's cache are ARGB1555.
# Filename: "<mangled-song-dir>_<original-banner-file>_B.<ext>" — the trailing
# segment before extension is the song dir's mangled form plus the banner file
# stem, joined by '_'.  We index by mangled-dir-prefix.
BANNER_EXT_PATTERN = re.compile(r"\.(png|jpg|jpeg|bmp|gif)$", re.I)
# Some packs use a looping video as the banner (#BANNER:foo.avi;). StepMania
# does NOT pre-render those into Cache/Banners, so the source videos must be
# staged separately (see wsl/collect-video-banners.sh) and we grab one frame.
VIDEO_EXT_PATTERN = re.compile(r"\.(avi|mp4|mpg|mpeg|mkv|wmv|flv|webm)$", re.I)


def build_banner_index(banners_dir):
    """Map lowercased mangled-song-dir-prefix -> list of (banner_filename, size_bytes).
       The prefix is 'Songs_<pack>_<song>_' — the song dir with a trailing '_'.
       Multiple banners per song are kept; we pick the largest at lookup time.
    """
    idx = collections.defaultdict(list)
    if not banners_dir or not os.path.isdir(banners_dir):
        return idx
    for fn in os.listdir(banners_dir):
        if not BANNER_EXT_PATTERN.search(fn):
            continue
        # Strip extension, then a trailing "_B" version marker if present.
        stem = BANNER_EXT_PATTERN.sub("", fn)
        if stem.endswith("_B"):
            stem = stem[:-2]
        # stem = "Songs_<pack>_<song>_<orig>"; drop the last underscore-segment.
        i = stem.rfind("_")
        if i < 0:
            continue
        prefix = stem[:i].lower()  # "songs_<pack>_<song>"
        try:
            size = os.path.getsize(os.path.join(banners_dir, fn))
        except OSError:
            size = 0
        idx[prefix].append((fn, size))
    return idx


def decode_argb1555(data, w, h, pitch):
    """Pure-Python decode of ARGB1555 raw pixels -> RGB bytes (w*h*3)."""
    out = bytearray(w * h * 3)
    o = 0
    for y in range(h):
        words = struct.unpack_from(f"<{w}H", data, y * pitch)
        for word in words:
            # 5->8 bit expansion via (n * 527 + 23) >> 6
            out[o]     = ((word >> 10) & 0x1F) * 527 + 23 >> 6
            out[o + 1] = ((word >> 5)  & 0x1F) * 527 + 23 >> 6
            out[o + 2] = (word         & 0x1F) * 527 + 23 >> 6
            o += 3
    return bytes(out)


def convert_banner(src_path, dst_path, max_w=160):
    """Decode a StepMania cache banner -> PNG.  Returns True on success."""
    if Image is None:
        return False
    try:
        with open(src_path, "rb") as f:
            hdr = f.read(32)
            data = f.read()
        w, h, pitch, rm, gm, bm, am, bpp = struct.unpack("<8I", hdr)
    except (struct.error, OSError):
        return False
    if bpp == 16 and rm == 0x7C00 and gm == 0x3E0 and bm == 0x1F:
        try:
            rgb = decode_argb1555(data, w, h, pitch)
            img = Image.frombytes("RGB", (w, h), rgb)
        except Exception:
            return False
    else:
        # Other formats not seen in this user's cache; skip rather than risk garbage.
        return False
    if img.width > max_w:
        img = img.resize((max_w, max(1, img.height * max_w // img.width)), Image.LANCZOS)
    try:
        img.save(dst_path, "PNG", optimize=True)
        return True
    except OSError:
        return False


def convert_image_banner(src_path, dst_path, max_w=160):
    """Copy/normalize a plain image (e.g. a frame pre-extracted in WSL by
    collect-video-banners.sh) -> PNG. Returns True on success."""
    if Image is None:
        return False
    try:
        img = Image.open(src_path).convert("RGB")
    except Exception:
        return False
    if img.width > max_w:
        img = img.resize((max_w, max(1, img.height * max_w // img.width)), Image.LANCZOS)
    try:
        img.save(dst_path, "PNG", optimize=True)
        return True
    except OSError:
        return False


FFMPEG = shutil.which("ffmpeg")


def convert_video_banner(src_path, dst_path, max_w=160):
    """Grab one frame from a video banner -> PNG. Returns True on success.

    Seeks to 1s first (frame 0 of looping banner videos is often black),
    falling back to the very first frame for clips shorter than that.
    """
    if not FFMPEG:
        return False
    for seek in ("1", "0"):
        try:
            r = subprocess.run(
                [FFMPEG, "-y", "-loglevel", "error", "-ss", seek, "-i", src_path,
                 "-frames:v", "1", "-vf", f"scale='min({max_w},iw)':-1", dst_path],
                capture_output=True, timeout=30)
            if r.returncode == 0 and os.path.exists(dst_path) and os.path.getsize(dst_path) > 0:
                return True
        except (subprocess.TimeoutExpired, OSError):
            return False
    return False


def make_banner_lookup(cache_banners_dir, out_dir, meta=None, persist_dir=None,
                       video_dir=None):
    """Return get(song_dir)->'banners/<hash>.png' or '' if no banner found.
       Memoized so each song is converted at most once.

       Lookup strategies, in order:
         1) Exact: if the song's cache file recorded its banner filename
            (#BANNER:foo.png) we know the cache banner is named
            "<mangled-song-dir>_<banner-file>" — look it up case-insensitively.
         2) Video: if #BANNER names a video (StepMania never pre-renders those
            into Cache/Banners), look in `video_dir` (default: video-banners/
            next to this script, override with $SM_VIDEO_BANNERS; populate with
            wsl/collect-video-banners.sh). A pre-extracted frame
            ("<name>.<video-ext>.png", made in WSL — only KBs to transfer) is
            preferred; a staged raw video also works (frame extracted here
            with ffmpeg).
         3) Prefix scan: legacy fallback for songs whose cache lacks a #BANNER
            tag or whose banner stem contains no underscores. Works whenever
            rfind('_') correctly splits dir from stem.

       Conversions are cached in `persist_dir` (default: .banner-cache/ next to
       this script, override with $SM_BANNER_CACHE) so each banner is decoded
       once ever, not once per build: public/banners/ is wiped every build, but
       repopulating it from the cache is a plain file copy. Cache entries are
       keyed by song dir + source name + mtime + size, so a touched source
       re-converts automatically and the stale entry is simply never read again.
    """
    if not cache_banners_dir or not os.path.isdir(cache_banners_dir):
        return lambda d: ""
    exact_index = {}        # lowercased filename -> actual filename
    for fn in os.listdir(cache_banners_dir):
        if BANNER_EXT_PATTERN.search(fn):
            exact_index[fn.lower()] = fn
    prefix_index = build_banner_index(cache_banners_dir)
    if video_dir is None:
        video_dir = os.environ.get("SM_VIDEO_BANNERS") or os.path.join(HERE, "video-banners")
    # lowercased "<mangled-dir>_<banner-file>[.png]" -> actual filename.
    # Holds both raw staged videos and pre-extracted .png frames.
    video_index = {}
    if os.path.isdir(video_dir):
        for fn in os.listdir(video_dir):
            video_index[fn.lower()] = fn
    if not exact_index and not prefix_index and not video_index:
        return lambda d: ""
    banners_out = os.path.join(out_dir, "banners")
    os.makedirs(banners_out, exist_ok=True)
    if persist_dir is None:
        persist_dir = os.environ.get("SM_BANNER_CACHE") or os.path.join(HERE, ".banner-cache")
    try:
        os.makedirs(persist_dir, exist_ok=True)
        persist_ok = os.access(persist_dir, os.W_OK)
    except OSError:
        persist_ok = False  # read-only checkout etc. — fall back to converting each build
    memo = {}
    stats = {"hit": 0, "miss": 0, "decode_fail": 0, "cached": 0}

    def find_source(d):
        """Return (full_source_path, converter) or (None, None)."""
        if meta is not None:
            banner_file = (meta(d) or {}).get("banner_file") or ""
            if banner_file:
                expected = f"{cache_filename(d)}_{banner_file}".lower()
                actual = exact_index.get(expected)
                if actual:
                    return os.path.join(cache_banners_dir, actual), convert_banner
                if VIDEO_EXT_PATTERN.search(banner_file):
                    # Pre-extracted frame (preferred — no ffmpeg needed here)
                    pre = video_index.get(expected + ".png")
                    if pre:
                        return os.path.join(video_dir, pre), convert_image_banner
                    actual = video_index.get(expected)
                    if actual:
                        return os.path.join(video_dir, actual), convert_video_banner
        candidates = prefix_index.get(cache_filename(d).lower(), [])
        if candidates:
            best = max(candidates, key=lambda c: c[1])[0]
            return os.path.join(cache_banners_dir, best), convert_banner
        return None, None

    def get(d):
        if d in memo:
            return memo[d]
        src_path, converter = find_source(d)
        if not src_path:
            memo[d] = ""
            stats["miss"] += 1
            return ""
        h = hashlib.md5(d.encode("utf-8")).hexdigest()[:12]
        out_name = f"{h}.png"
        out_path = os.path.join(banners_out, out_name)
        if not os.path.exists(out_path):
            cached_path = None
            if persist_ok:
                try:
                    st = os.stat(src_path)
                    ck = hashlib.md5(f"{d}|{os.path.basename(src_path)}|{st.st_mtime_ns}|{st.st_size}"
                                     .encode("utf-8")).hexdigest()[:16]
                    cached_path = os.path.join(persist_dir, f"{ck}.png")
                except OSError:
                    pass
            if cached_path and os.path.exists(cached_path):
                shutil.copy2(cached_path, out_path)
                stats["cached"] += 1
            else:
                if not converter(src_path, out_path):
                    memo[d] = ""
                    stats["decode_fail"] += 1
                    return ""
                if cached_path:
                    shutil.copy2(out_path, cached_path)
        memo[d] = f"banners/{out_name}"
        stats["hit"] += 1
        return memo[d]

    get.stats = stats
    return get


def resolve_cache_dir():
    """Locate the Cache/Songs dir (3rd arg, $SM_CACHE, or common spots)."""
    if len(sys.argv) > 3:
        return sys.argv[3]
    if os.environ.get("SM_CACHE"):
        return os.environ["SM_CACHE"]
    for cand in (os.path.join(SAVE_DIR, "..", "Cache", "Songs"),
                 os.path.join(HERE, "..", "cachedata", "Cache", "Songs"),
                 os.path.join(HERE, "..", "cachedata", "Songs"),
                 os.path.join(HERE, "..", "savedata", "Cache", "Songs")):
        if os.path.isdir(cand):
            return cand
    return ""


def resolve_banners_dir(cache_songs_dir):
    """Use the native Cache/Banner directory or an older staged Cache/Banners."""
    if os.environ.get("SM_BANNERS"):
        return os.environ["SM_BANNERS"]
    if cache_songs_dir:
        for name in ("Banner", "Banners"):
            cand = os.path.join(os.path.dirname(cache_songs_dir), name)
            if os.path.isdir(cand):
                return cand
    return ""


def _profile_probe(stats_path):
    """Light read of a Stats.xml: (last_played_str, songs_played_int).

    Returns None if the file can't be parsed. songs_played is 0 for an empty
    profile; NumTotalSongsPlayed can be absent even when scores exist, so fall
    back to the presence of a SongScores/Song entry.
    """
    try:
        root = load_xml(stats_path)
    except Exception:
        return None
    gd = root.find("GeneralData")
    last = txt(gd, "LastPlayedDate") if gd is not None else ""
    played = inum(txt(gd, "NumTotalSongsPlayed")) if gd is not None else 0
    if played <= 0:
        ss = root.find("SongScores")
        if ss is not None and ss.find("Song") is not None:
            played = 1
    return (last, played)


def select_stats_path(save_dir):
    """Choose which Stats.xml to build from.

    A named player profile (Save/LocalProfiles/<id>/Stats.xml) takes priority
    over the machine profile: among the non-empty LocalProfiles the most
    recently played one wins (LastPlayedDate as 'YYYY-MM-DD HH:MM:SS' sorts
    lexically; path breaks ties). If no LocalProfile has any plays, fall back to
    MachineProfile/Stats.xml (the historical default). Returns the chosen path,
    or None if nothing usable exists.
    """
    candidates = []  # (last_played, path) for non-empty LocalProfiles
    for p in sorted(glob.glob(os.path.join(save_dir, "LocalProfiles", "*", "Stats.xml"))):
        probe = _profile_probe(p)
        if probe and probe[1] > 0:
            candidates.append((probe[0], p))
    if candidates:
        candidates.sort(key=lambda t: (t[0], t[1]))
        return candidates[-1][1]

    machine = os.path.join(save_dir, "MachineProfile", "Stats.xml")
    if os.path.exists(machine):
        return machine
    return None


def main(save_dir=None, out_dir=None, meta_override=None, banner_override=None, sync=False, song_aliases=None):
    global SAVE_DIR, OUT_DIR
    if save_dir is not None:
        SAVE_DIR = save_dir
    if out_dir is not None:
        OUT_DIR = out_dir
    stats_path = select_stats_path(SAVE_DIR)
    if not stats_path:
        sys.exit(f"No Stats.xml found under {SAVE_DIR} "
                 f"(looked in LocalProfiles/*/ and MachineProfile/)")
    print(f"Profile: {os.path.relpath(stats_path, SAVE_DIR)}")
    upload_dir = os.path.join(SAVE_DIR, "Upload")

    cfg = load_config()
    if sync:
        cfg["liveDir"] = ""

    cache_dir = "" if sync else resolve_cache_dir()
    if cache_dir and os.path.isdir(cache_dir):
        print(f"Song cache: {cache_dir}")
    else:
        print("Song cache: NONE found — artist/title will be blank. "
              "Copy Cache/Songs and pass it as the 3rd arg or $SM_CACHE.")
        cache_dir = ""
    meta = meta_override or make_meta_lookup(cache_dir)

    banners_dir = resolve_banners_dir(cache_dir)
    if banners_dir:
        print(f"Banner cache: {banners_dir}")
    else:
        print("Banner cache: NONE — recent plays will use the placeholder.")
    # Re-create the output banners/ each build so removed songs don't linger.
    banners_out = os.path.join(OUT_DIR, "banners")
    if os.path.isdir(banners_out):
        shutil.rmtree(banners_out)
    banner = banner_override or make_banner_lookup(banners_dir, OUT_DIR, meta=meta)

    print(f"Parsing {stats_path} ...")
    stats = parse_stats(stats_path, meta, banner, song_aliases)
    print(f"  songs with plays: {stats['distinctSongs']}, packs: {len(stats['packs'])}")

    # Unify artist spellings on every song record (GFRIEND / G-Friend /
    # GFriend -> one form) so the ranking table, modal and recent plays never
    # mix variants. artistAliases picks the form when configured; otherwise
    # the library's most-played spelling wins.
    canon = build_artist_canon(stats["songs"], cfg.get("artistAliases", {}))
    if canon:
        n_uni = 0
        for s in stats["songs"]:
            c = canon.get((s.get("artist") or "").strip())
            if c:
                s["artist"] = c
                n_uni += 1
        print(f"  artist spellings unified: {len(canon)} variant spellings "
              f"-> canonical on {n_uni} songs")

    # Build the artist top-list with normalization + manual aliases.
    # The unfiltered song list (before D/F drop) is what we want, since the
    # D/F filter is for the *ranking table*, not for artist counts.
    artists = aggregate_artists(stats["songs"], cfg.get("artistAliases", {}))
    if artists:
        raw_n = sum(1 for s in stats["songs"] if (s.get("artist") or "").strip())
        print(f"  artists: {len(artists)} groups (from {raw_n} raw names, "
              f"top: {artists[0]['artist']!r} = {artists[0]['plays']} plays "
              f"across {artists[0]['variants']} variants)")

    up = {"recordedPlays": 0, "playsDaily": [], "playsMonthly": [],
          "hourOfDay": [0]*24, "dayOfWeek": [0]*7, "recent": [],
          "firstPlay": "", "lastPlay": ""}
    if os.path.isdir(upload_dir):
        print(f"Parsing per-play uploads in {upload_dir} ...")
        up = parse_uploads(upload_dir, meta, banner, cfg, song_aliases)
        print(f"  recorded plays: {up['recordedPlays']} "
              f"({up['firstPlay']} -> {up['lastPlay']})")
        # Stats.xml is flushed periodically / on exit, so a bundle exported
        # mid-session is missing the last plays there — pull them in from the
        # per-play upload log so the modal score lists match 'Recent plays'.
        n_merged = merge_upload_scores(stats["songs"], up.get("uploadScores") or {})
        if n_merged:
            print(f"  merged {n_merged} upload-only plays missing from Stats.xml")
        # Recent-play rows carry their own artist strings — same unification.
        for r in up["recent"]:
            c = canon.get((r.get("artist") or "").strip())
            if c:
                r["artist"] = c
    if cache_dir and hasattr(meta, "stats"):
        s = meta.stats
        tot = s["hit"] + s["miss"]
        print(f"  artist/title matched for {s['hit']}/{tot} songs "
              f"({(100*s['hit']/tot if tot else 0):.0f}%)")
    if banners_dir and hasattr(banner, "stats"):
        b = banner.stats
        tot = b["hit"] + b["miss"] + b["decode_fail"]
        print(f"  banners resolved: {b['hit']}/{tot} "
              f"({b['cached']} from cache, {b['hit']-b['cached']} converted, "
              f"miss={b['miss']}, decode-fail={b['decode_fail']})")

    # Monthly calories (aggregate the daily series)
    mcal = collections.Counter()
    for day, c in stats["calorieSeries"]:
        if len(day) >= 7:
            mcal[day[:7]] += c
    monthly_cal = sorted((m, round(v, 1)) for m, v in mcal.items())

    data = {
        "generated": datetime.datetime.now().isoformat(timespec="seconds"),
        "profile": stats["profile"],
        "totals": stats["totals"],
        "distinctSongs": stats["distinctSongs"],
        "recordedPlays": up["recordedPlays"],
        "firstPlay": up["firstPlay"],
        "lastPlay": up["lastPlay"],
        "byDifficulty": stats["byDifficulty"],
        "byGrade": stats["byGrade"],
        "byStyle": stats["byStyle"],
        "gradeMap": GRADE_MAP,
        "diffOrder": DIFF_ORDER,
        "calorieSeries": stats["calorieSeries"],
        "monthlyCalories": monthly_cal,
        "playsDaily": up["playsDaily"],
        "playsMonthly": up["playsMonthly"],
        "playsMonthlyByDifficulty": up.get("playsMonthlyByDifficulty", []),
        "distinctSongsMonthly": up.get("distinctSongsMonthly", []),
        "accuracyMonthly": up.get("accuracyMonthly", []),
        "w1PctMonthly": up.get("w1PctMonthly", []),
        "missPctMonthly": up.get("missPctMonthly", []),
        "theme": cfg,
        "hourOfDay": up["hourOfDay"],
        "dayOfWeek": up["dayOfWeek"],
        "recent": up["recent"],
        # Ranking-window tabs: spans in days, anchored at the last recorded
        # play. None (tabs hidden) when the bundle has no Upload log.
        "playWindows": ({"anchor": up["lastPlay"], "spans": list(WINDOW_SPANS)}
                        if up.get("windowCounts") else None),
        "songs": stats["songs"],
        "uploadOnly": upload_only_charts(stats["songs"], up.get("uploadScores", {}), meta, banner),
        "packs": stats["packs"],
        "artists": artists,
    }

    add_clear_stats(data)
    os.makedirs(OUT_DIR, exist_ok=True)
    out_json = os.path.join(OUT_DIR, "data.json")
    with open(out_json, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, separators=(",", ":"))
    size = os.path.getsize(out_json)
    print(f"Wrote {out_json} ({size/1024:.0f} KB)")

    # copy the dashboard page (+ placeholder) next to the data
    for asset in ("index.html", "nobanner.svg"):
        src = os.path.join(HERE, asset)
        if os.path.exists(src):
            shutil.copy(src, os.path.join(OUT_DIR, asset))
    print(f"Copied page assets -> {OUT_DIR}")

    # Auto-deploy to the live web root if it's writable by this user.
    # Skipped silently otherwise — fall back to running deploy.sh with sudo.
    live = cfg.get("liveDir") or ""
    if live and os.path.isdir(live) and os.access(live, os.W_OK):
        live_banners = os.path.join(live, "banners")
        if os.path.isdir(live_banners):
            shutil.rmtree(live_banners)
        for entry in os.listdir(OUT_DIR):
            src = os.path.join(OUT_DIR, entry)
            dst = os.path.join(live, entry)
            if os.path.isdir(src):
                shutil.copytree(src, dst, dirs_exist_ok=True)
            else:
                shutil.copy2(src, dst)
        print(f"Auto-deployed to {live}")
    elif live and os.path.isdir(live):
        print(f"NOTE: {live} exists but is not writable; run deploy.sh with sudo "
              "(or one-time: sudo chown -R $USER:www-data {0} && sudo chmod -R g+w {0} "
              "&& sudo chmod g+s {0})".format(live))


if __name__ == "__main__":
    main()

# StepMania Play-Activity Dashboard

> _Last updated: **2026-12-12** — bump this date whenever you edit this file._
> _Pipeline doc: also see [`server/README.md`](server/README.md) and [`wsl/README.md`](wsl/README.md) for the daily WSL → server update path._
>
> ▶ **[Live demo](https://chihduo.github.io/stepmania-dashboard/)** — static
> snapshot of a real four-year play history (2,200+ songs, 5,200+ logged plays),
> served from the `gh-pages` branch.

A self-contained static dashboard built from a StepMania 5.1 `Save` (and `Cache`)
folder. No server-side code, no CDN — vanilla HTML/JS + hand-rolled SVG charts +
locally-converted PNG banners. Works behind your nginx COEP (`credentialless`)
and offline.

Click any row in **Recent plays** or the **Song ranking** to open a per-song
detail modal: chart difficulty tabs, accuracy + W1% progression with max-combo
bars, judgment breakdown across available records, hold-note reliability, the song's chart-difficulty profile
(stream/voltage/air/freeze/chaos from the cache), and a table of recorded
clears on that chart. Esc / click outside to close. Use **← / →** (or the
chevrons in the header, or a horizontal swipe on touch) to step to the next /
previous song in the list you opened from (the filtered ranking, or recent
plays — your sort and search are preserved).

## Upload directly from StepMania 6

StepMania 6 can upload statistics and banner thumbnails from its title menu.
GitHub Actions runs the Python calculations and publishes the updated dashboard.
See [manual game upload setup and history migration](SYNC.md). Existing local and
server build scripts remain available.

## Contents

- [Files in this directory](#files-in-this-directory)
- [Data sources (StepMania 5.1, Windows paths)](#data-sources-stepmania-51-windows-paths)
  - [Portable and non-Windows installs](#portable-and-non-windows-installs)
- [Dependencies](#dependencies)
- [Rebuild after new play sessions](#rebuild-after-new-play-sessions)
- [Configuration](#configuration)
  - [Grades](#grades)
- [Deploy to nginx](#deploy-to-nginx)
  - [Deploying without sudo](#deploying-without-sudo-auto-deploy-on-every-build)
- [Hosting on GitHub Pages](#hosting-on-github-pages)
- [Demo snapshot (GitHub Pages)](#demo-snapshot-github-pages)
- [Daily WSL → server update pipeline](#daily-wsl--server-update-pipeline)
- [Customizing](#customizing)
- [Notes / gotchas](#notes--gotchas)

### Section anchors

Each major section has a stable `id` so the URL can deep-link straight to it
(e.g. share `…/stepmania/#ranking` to land on the song table). Smooth-scroll
fires on initial load *and* on subsequent in-page hash changes.

| Anchor | Section |
|---|---|
| `#overview` | Recorded clears, distinct songs, time on pad, steps hit and profile totals |
| `#activity` | Activity over time (monthly plays + skill trend, calories, hour-of-day, day-of-week) |
| `#breakdowns` | Plays by difficulty, grades, top artists, top packs |
| `#achievements` | Hardest charts cleared, most-improved songs, trophy case (FCs & MFCs) |
| `#recent-plays` | Recent plays list |
| `#ranking` | Song ranking table (with search, sort + time-window tabs) |

## Files in this directory

| File | Purpose |
|---|---|
| `build_dashboard.py` | Parses Save/Cache → writes `public/data.json` + copies page assets. |
| `config.json` | Portable app config — chart colors, top-N counts, artist aliases, grade thresholds. Committed and shareable; no personal data. |
| `site.env` | Per-machine settings (player name, live dir, server host, local paths). Copy `site.env.example` and edit. |
| `index.html` | The dashboard page (source). |
| `nobanner.svg` | Theme-matching placeholder for songs without a banner. |
| `public/` | **The deployable folder** — `index.html`, `data.json`, `nobanner.svg`, `banners/`. (Gitignored — regenerable.) |
| `deploy.sh` | One-shot: copies `public/` to `/var/www/stepmania/` and adds the nginx `location` block. |
| `refresh-demo.sh` | Snapshots `public/` onto the `gh-pages` branch and pushes it — updates the GitHub Pages demo. |
| `pages-update.sh` | Build + publish in one command: the whole update pipeline for a dashboard hosted on GitHub Pages (see [Hosting on GitHub Pages](#hosting-on-github-pages)). |
| `.banner-cache/` | Persistent banner-conversion cache — each banner decoded once ever, builds repopulate `public/banners/` by copy. (Gitignored.) |
| `video-banners/` | Banner frames for songs whose `#BANNER` is a video (StepMania never pre-renders those). `wsl/collect-video-banners.sh` extracts PNG frames directly in WSL (ffmpeg) — copy just the PNGs here and rebuild. Staging the raw videos also works as a fallback. (Gitignored.) |
| `server/` | Server-side daily-update pipeline (nginx WebDAV endpoint, systemd path/service units, processing script, installer). |
| `wsl/` | Windows-side tools: daily-update pipeline (WSL2 cron job that bundles + uploads), `collect-video-banners.sh` (extract banner frames from video banners), `add-mv-backgrounds.sh` (generate MV video backgrounds for songs without one). |
| `ftp/` | Local drop folder + script for refreshing the dashboard from a single uploaded archive (`StepMania 5.zip` / `StepMania 5.rar`). Alternative to the WSL pipeline. |
| `README.md` | This file. |

## Data sources (StepMania 5.1, Windows paths)

| Source | What it gives us | Required? |
|---|---|---|
| `…\Save\LocalProfiles\<id>\Stats.xml` **or** `…\Save\MachineProfile\Stats.xml` | Retained scores, original profile counters for sync checks, session totals and daily calories. A non-empty player profile under `LocalProfiles\` is preferred (the most recently played one wins); the machine profile is the fallback. | **Yes** (one of the two) |
| `%APPDATA%\StepMania 5.1\Save\Upload\*.xml` | Per-play scores, grades, timestamps, durations and judgments. Include the full log to cover plays missing from the profile’s limited high-score lists. | Recommended |
| `%APPDATA%\StepMania 5.1\Cache\Songs\*` | Real song `#TITLE`, `#ARTIST`, per-chart `#METER` + `#RADARVALUES` (used by the song-detail modal). Without it, song = folder name, artist = blank, no chart difficulty meters. | Recommended |
| `%APPDATA%\StepMania 5.1\Cache\Banners\*` | Per-song banner thumbnails (StepMania-proprietary ARGB1555 format — converted to PNG by the build). | Optional (placeholder used otherwise) |

The parser tolerates StepMania's occasionally-malformed XML (raw `&`, non-UTF-8
folder names) and matches cache files case-insensitively so `DDR K-POP` (in your
play log) resolves to `DDR K-Pop` (on disk).

### Portable and non-Windows installs

The `%APPDATA%` paths above are the standard installed-on-Windows locations.
The build itself doesn't care where the folders come from — it only needs to be
handed a `Save/` and a `Cache/` folder:

| Install type | Where `Save/` and `Cache/` live |
|---|---|
| **Portable Windows** (a blank `Portable.ini` in the StepMania program folder switches StepMania to portable mode) | Inside the program folder itself: `<StepMania folder>\Save\`, `<StepMania folder>\Cache\` |
| **Linux** | `~/.stepmania-5.1/` (suffix matches the version: `-5.0`, `-5.1`, …) |

Pointing the pipeline at them:

- `build_dashboard.py` takes the Save dir as its 1st argument (and
  `Cache/Songs` as the 3rd) — pass any location directly.
- WSL upload client: set `SM_APPDATA` in `site.env` to the portable program
  folder (e.g. `/mnt/d/Games/StepMania`); the bundler only requires that
  `Save/` and `Cache/` exist inside whatever folder it's given.
- The `ftp/` archive route is location-agnostic by construction — zip your
  `Save/` + `Cache/` from wherever they live.

## Dependencies

- **Python 3** (stdlib only for the basic build)
- **Pillow (PIL)** — needed only for banner conversion:
  `sudo apt-get install python3-pil`  (skip if you don't want banners)
- No JavaScript build step; no runtime deps for the served page.

## Rebuild after new play sessions

1. On Windows, zip and copy these to the build machine: `%APPDATA%\StepMania 5.1\Save`
   and `%APPDATA%\StepMania 5.1\Cache`.
2. Extract to `../savedata/Save` and `../cachedata/Cache/{Songs,Banners}`
   (the defaults the builder looks for).
3. Run:
   ```bash
   python3 build_dashboard.py                          # uses defaults
   # or, explicitly:
   python3 build_dashboard.py /path/to/Save ./public /path/to/Cache/Songs
   # banners cache is auto-discovered next to Cache/Songs, or override:
   SM_BANNERS=/path/to/Cache/Banners python3 build_dashboard.py ...
   ```
4. Deploy (below). For trivial content changes (no new files), Ctrl+F5 in the
   browser to defeat the `data.json` cache.

The build prints match rates so you can spot regressions:
```
artist/title matched for 2016/2018 songs (100%)
banners converted for recent plays: 112/127 (miss=15, decode-fail=0)
```

## Configuration

All personal / machine-specific settings live in one file, `site.env`. Set up a
new machine (or someone else's copy) by copying the template and editing it —
that's the only file you touch:

```bash
cp site.env.example site.env
```

| Key | Used for |
|---|---|
| `SM_PLAYER_NAME` | Name shown in the dashboard header (blank = plain title). |
| `SM_LIVE_DIR` | nginx web root the build deploys into (blank = no auto-deploy). |
| `SM_HOST` | Public host of your dashboard server — drives the upload/verify URLs, `~/.netrc` machine, and links. |
| `SM_APPDATA` | (WSL client) Windows `StepMania 5.1` dir; auto-detected if unset. |

`config.json` keeps only portable app config (colors, top-N, artist aliases,
grade thresholds) — safe to commit and share. Any `site.env` key can also be
overridden by an environment variable of the same name at runtime.

### Grades

Each play shows a letter grade. There are two modes:

- **Accuracy-derived (recommended):** define `gradeThresholds` in `config.json` —
  an ordered list of `{ "letter": "...", "min": 0.0–1.0 }` cutoffs. Every play's
  letter is then computed from its accuracy (`PercentDP`), giving one consistent
  scale across **all** your history regardless of which StepMania theme/version
  recorded it. This is the default in the shipped `config.json`; the cutoffs
  there were calibrated against one real play history — where a `PercentDP` of
  ~0.83 was already a solid `AA`, vs the textbook 0.93 — so treat them as a
  starting point and tune them to your own scoring.
- **StepMania's grade (fallback):** delete the whole `gradeThresholds` key and the
  dashboard shows the grade StepMania recorded, mapped to a letter by `GRADE_MAP`
  in `build_dashboard.py`. That map matches the **current default theme's 17-tier
  ladder** (`AAA★, AAA, AA+, AA, AA−, A+, A, A−, B+, B, B−, C+, C, C−, D+, D, D−`,
  read from the theme's grade graphics). A bundle recorded under a *different*
  theme may not line up, since grade tiers are theme-defined — which is exactly
  why the accuracy-derived mode exists.

The dashboard uses the recorded tier to identify passing scores. A grade of
`Failed` always maps to F. A custom threshold that displays F also excludes
that play. D grades count as passes, though the ranking and recent lists hide
them. **Breakdowns → grades** groups recorded passes by StepMania tier even
when the individual scores display accuracy-derived letters.

## Deploy to nginx

The dashboard is served from its own path (`/stepmania/`) under your site,
behind whatever auth the surrounding nginx `server` block already provides.
Point `SM_HOST` (public host) and `SM_LIVE_DIR` (web root) in `site.env` at
your server.

```bash
sudo bash deploy.sh
```

### Deploying without sudo (auto-deploy on every build)

`/var/www/stepmania/` is owned by `www-data` by default, so the deploy needs
sudo. Once, give yourself ownership while keeping group access for nginx:

```bash
sudo chown -R $USER:www-data /var/www/stepmania && \
sudo chmod -R g+w /var/www/stepmania && \
sudo chmod g+s /var/www/stepmania
```

After that:
- `bash deploy.sh` (no sudo) works.
- `python3 build_dashboard.py` **also auto-deploys** at the end whenever the
  live dir (`SM_LIVE_DIR` in `site.env`) is set and writable. There is no
  built-in default: leave `SM_LIVE_DIR` empty and the build skips deploying, and
  `deploy.sh` refuses to run unless `DEST=…` is passed explicitly. So a
  typical change becomes a single command:
  ```bash
  python3 build_dashboard.py     # builds, then auto-deploys live
  ```
  (Browser still needs Ctrl+F5 to defeat the `data.json` cache.)

The future `sm-update.service` (systemd, runs as www-data) still works: the
setgid bit means files it creates inherit the www-data group, so nginx can
read them and you can still delete/replace them.

What `deploy.sh` does:
1. Mirrors `public/` (auto-located next to the script; incl. `banners/` +
   `nobanner.svg`) into `SM_LIVE_DIR` from `site.env`, clearing stale
   banners first; sets `www-data` owner and 644/755 perms. Override either
   side with `SRC=…` / `DEST=…` env vars.
2. If absent, adds this block to `/etc/nginx/sites-enabled/default` (basic auth
   is inherited from the surrounding `server` block):
   ```nginx
   location ^~ /stepmania/ {
       alias /var/www/stepmania/;
       index index.html;
   }
   ```
3. Backs up the nginx config with a timestamped `.bak.*`, runs `nginx -t`,
   reloads. Rolls back on any failure. Idempotent — safe to re-run.

URL: `https://<SM_HOST>/stepmania/` (from `site.env`).

## Hosting on GitHub Pages

No server? The dashboard is fully static, so GitHub Pages can host it outright —
the [live demo](https://chihduo.github.io/stepmania-dashboard/) is exactly that.
Compared to the nginx route: nothing to install or maintain server-side, but
**the site is public** (Pages has no authentication), so your play history is
visible to anyone with the URL. Publish only if you're comfortable with that.

Since there's no server to receive uploads and build, the build runs on the
machine where your StepMania data lives (any install type — installed Windows
via WSL, a portable install, or Linux).

One-time setup:

1. Fork this repo and clone it on that machine; `origin` must point at your
   fork, and pushing needs an SSH key or token.
2. Install the build dependencies there: Python 3 + Pillow
   (`sudo apt-get install python3-pil`).
3. `cp site.env.example site.env` and set `SM_APPDATA` to the folder that
   contains `Save/` and `Cache/` (see
   [Portable and non-Windows installs](#portable-and-non-windows-installs)):
   - installed Windows, via WSL: `/mnt/c/Users/You/AppData/Roaming/StepMania 5.1`
   - portable install: the StepMania program folder
   - Linux: `~/.stepmania-5.1`

   Leave `SM_LIVE_DIR` and `SM_HOST` empty — there is no server.
4. Run the pipeline once: `bash pages-update.sh`
5. On GitHub: Settings → Pages → *Deploy from a branch* → `gh-pages`, `/ (root)`.
   Your dashboard appears at `https://<you>.github.io/<repo>/` a minute later.

From then on, the local → Pages update pipeline is one command after playing:

```bash
bash pages-update.sh      # build from $SM_APPDATA, publish to gh-pages
```

Cron it (WSL or Linux) for daily updates, like the WSL pipeline below. The
first run converts every banner and can be slow (especially reading from
`/mnt/c`); later runs reuse `.banner-cache/` and finish in seconds.

## Demo snapshot (GitHub Pages)

The `gh-pages` branch holds a static snapshot of `public/` (plus a `.nojekyll`),
served by GitHub Pages as the live demo linked at the top. The site is fully
static, so the snapshot is the real dashboard, not a mock. To refresh it after
a rebuild:

```bash
bash refresh-demo.sh
```

(The script snapshots `public/` onto an orphan `gh-pages` branch in a temp
worktree and force-pushes it — the demo history stays a single commit.)

## Daily WSL → server update pipeline

Once the manual setup above is in place, the dashboard refreshes itself
automatically:

```
WSL2 cron @ 05:00 local time
    │  zip /mnt/c/.../StepMania 5.1/{Save,Cache} → sm-bundle.zip
    │  curl --netrc -T sm-bundle.zip https://<SM_HOST>/stepmania-upload/sm-bundle.zip
    ▼
nginx (built-in dav_module)
    │  writes /var/www/stepmania-incoming/sm-bundle.zip
    ▼
systemd sm-update.path  (PathChanged trigger)
    │
    ▼
sm-update.service (User=www-data, flock'd)
       extract → run build_dashboard.py → rsync deploy → cleanup
       a few seconds end-to-end for a ~2,000-song history
```

No exotic server dependencies (`dav_module` is built into stock nginx;
`python3-pil` and `unzip` come from apt). Install with:

```bash
sudo bash server/install.sh    # on the dashboard server
bash wsl/wsl-install.sh        # on the Windows WSL2 box
```

Details, env-var overrides, and the WSL2 cron caveats are in
[`server/`](server/) and [`wsl/README.md`](wsl/README.md).

## Customizing

| Want to… | Where |
|---|---|
| Change chart colors (bars + lines) | `config.json` — edit hex values, rebuild |
| Change how many rows the Top Artists / Top Packs cards show | `config.json` `topN: { artists: 15, packs: 15 }` — defaults to 15 each |
| Force-merge artist name variants (e.g. `소녀시대` → `Girls' Generation`) | `config.json` `artistAliases: { "Canonical": ["variant1", "variant2"] }` — auto-norm already catches casing/punctuation; use this for cross-language merges only |
| Change the grade scale (letters + cutoffs) | `config.json` `gradeThresholds` — see [Grades](#grades). Delete the key to use StepMania's recorded grade instead. |
| Hide more (or fewer) low grades | `grade_hidden()` in `build_dashboard.py` + `gradeHidden()` in `index.html` (default: displayed letter is `F` or starts with `D`) |
| Change banner thumbnail size | `max_w=160` in `convert_banner()` |
| Add banners to the ranking table too | call `banner(s["dir"])` per song in `parse_stats` and render in the table |
| Prefer romanized titles | swap `tag(text, "TITLE")` and `tag(text, "TITLETRANSLIT")` order in `make_meta_lookup` |
| Adjust recent-plays count | `recent[:150]` in `parse_uploads` (also bump the renderer's `slice(0,30)` cap in `index.html`) |
| Change the ranking window tabs | `WINDOW_SPANS = (7, 30, 90, 180, 365)` (days) in `build_dashboard.py`; tab labels in `WIN_LABELS` in `index.html` |

## Notes / gotchas

- **Grade letters** are either derived from accuracy (`gradeThresholds` in
  `config.json`) or mapped from StepMania's recorded tier (`GRADE_MAP` in
  `build_dashboard.py`, exposed to JS as `gradeMap`). See [Grades](#grades).
  `grade_letter()` (Python) and `displayGrade()` (`index.html`) implement the
  same two-mode logic; keep them in sync.
- **Songs played** counts each dated passing score once, including successful
  retries. **Distinct songs** counts song folders with at least one pass, after
  applying any approved folder merges. Started attempts without a score, failures
  (`Failed` or F), missing grades and `NoData` do not contribute. StepMania
  stores passing grades as `Tier01` through `Tier20`. Older exports lack a
  separate finish flag, so an early exit saved with a passing grade can still
  count. Short songs have no minimum duration requirement.
- **Time on pad** sums positive `SurviveSeconds` from those passes, divided by
  the recorded music rate. For example, 150 song seconds at `1.5xMusic` take
  100 seconds. Scroll speed modifiers such as `2x` have no effect. **Steps hit**
  sums successful W1–W5 judgments. If only some passes have timing or judgment
  data, the corresponding tile shows how many contributed. Sessions and
  estimated calories remain profile-wide because the export has no per-song
  breakdown for either.
- **History coverage** depends on the available scores. The builder combines
  the profile's retained high scores, the Upload log and scores recovered from
  an earlier dashboard. It matches overlapping records once and includes new
  uploads even before their charts appear in the profile. A profile without
  complete logs can undercount older clears because StepMania caps high-score
  lists. The dashboard never estimates missing clears from attempt counts.
- **Activity, breakdowns and rankings** use the same clears as the overview.
  Monthly totals include converted charts in the Edit segment. The ranking
  windows cover 7, 30, 90, 180 or 365 days ending at the last recorded clear.
  The default is 7 days. A window shows its count alongside the total recorded
  clears for each song. Best grade and last play cover all recorded clears.
  The ranking and recent lists still hide D grades.
- **Song details** open on the selected difficulty. Other tabs show charts
  with recorded clears. Achievements, progress, judgments and hold reliability
  use only those scores. The original profile counters, upload counts and score
  histories remain in `data.json` for sync validation. The page uses the
  `cleared` summary and skips scores marked `excluded` when displaying charts.
- **Banner cache is not actually PNG/JPG** despite the `.png` extension — it's
  a 32-byte StepMania `SurfaceHeader` (8 LE uint32s: w/h/pitch/RGBA-masks/bpp)
  followed by raw pixels. The current build handles 16-bit ARGB1555 (the only
  variant observed in real caches so far). If you see `decode-fail` > 0 after a
  cache refresh, that's a new bpp/mask combo to add to `convert_banner`.
- **Songs whose on-disk folder names contain non-UTF-8 bytes** can't be matched
  to their cache entries, so their artist/title/banner stay blank (the plays
  still count). Rare — typically packs that went through a broken zip tool.

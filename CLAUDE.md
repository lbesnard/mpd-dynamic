# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

A single-file Python script (`mpd_dynamic.py`) that watches an MPD (Music Player Daemon) playlist and
auto-extends it with locally-matched tracks recommended by ListenBrainz (Spotify recommendations are currently
disabled — see Architecture below). There are no tests and no linter configured.

## Commands

```
uv sync                       # install deps into .venv (also builds/installs this package itself)
uv run mpd-dynamic             # run the script against a live MPD server
uv run mpd-dynamic -h          # see CLI flags (--host, --port, --config)
uv run python -c "import mpd_dynamic"   # quick syntax/import sanity check
```

The script needs a running MPD server and a config file at `~/.config/mpd_dynamicrc` to do anything useful
(see README.md for the config format: `[spotify]`, `[mpd]`, `[playlist]` sections). Without
Spotify credentials configured, only the ListenBrainz feed is usable — which matches current behavior since
Spotify is disabled in `main()` anyway. `--host`/`--port` override the `[mpd]` config values without
editing the file; `--config PATH` points at a different config file entirely. A failed MPD connection is
caught in `main()` and reported with a message pointing at the config path in use, instead of a raw
traceback.

An artist blacklist can be placed at `~/.config/mpd_dynamic-blacklist.txt` (one artist per line); it's
re-read on every extend cycle, no restart needed.

## Architecture

Everything lives in `mpd_dynamic.py`. Config (`configparser`) is read at module import time from the
default path into module-level globals (`config`, `THRESHOLD`, `EXTEND_LIMIT`, `LOOKUP_WINDOW`) — classes
and functions pull from these globals directly rather than receiving them as parameters. `main()` may
reassign these globals (via `global`) if `--config`/`--host`/`--port` are passed, so don't assume they're
immutable after import.

Key pieces:

- **`MPDProxy`** — thin wrapper around `python-mpd2`'s `MPDClient`. `auto_retry` is a plain function
  (not a `@staticmethod`) defined inside the class body and used as a decorator *within that same class
  body*, before the class exists — this is intentional, not a bug: wrapping it in `@staticmethod` would
  break on Python < 3.10, where `staticmethod` objects aren't callable. It catches `socket.timeout` and
  reconnects once, then retries the call.
- **`Track`** — plain data holder with two construction paths: `Track.from_mpd(...)` (from an MPD search/
  playlist result) and `Track.from_spotify(...)` (from a Spotify API track object). Equality/dedup across
  the codebase is done by `(artist, title)`, not by `Track` identity or MPD file path.
- **`UnboundedHistory`** — a `set` of `(artist, title)` tuples used to avoid re-recommending the same
  track; grows for the lifetime of the process (by design — hence the name).
- **`ArtistBlacklist`** — a `set` of artist names loaded from the blacklist file; `__contains__` is
  overridden so you can do `track in blacklist` directly (it checks `track.artist`).
- **`SpotifyRecommendations`** / **`ListenBrainzRecommendations`** — both expose `.similar(tracks, lib, limit)`
  and return a list of local `Track`s matched against the MPD library (via `lib.matching_track()` /
  `lib.random_track()`), filtered against history and blacklist. `SpotifyRecommendations` is fully
  implemented but **not instantiated** in `main()` (commented out) because Spotify deprecated the
  recommendations endpoint this feed depends on — leave it disabled unless that changes upstream.
- **`main()`** — the run loop: while the remaining playlist length is below `THRESHOLD`, pull the current
  track as a seed, ask the active recommendation feed(s) for `EXTEND_LIMIT`-ish new tracks, shuffle, and
  `add_track` them. Otherwise it blocks on `lib.mpd.idle('playlist', 'player')` until MPD reports a state
  change. Any change to this loop should preserve the invariant that every path through the `while True`
  body eventually reaches the `idle()` call — skipping it (e.g. via an early `continue`) busy-loops the
  process at 100% CPU with no backoff.

## Packaging

Build/deps are managed via `uv` and `pyproject.toml` (hatchling backend) — there is no `setup.py`. The
console entry point `mpd-dynamic` maps to `mpd_dynamic:main`.

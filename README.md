# tidal-dedup

Clean up a TIDAL playlist. Three operations you can run on their own or together:

- **`--dedup`** — remove duplicate tracks (keeps the first occurrence).
- **`--remove-unfavorited`** — remove tracks that aren't in your TIDAL favorites
  (your "liked" tracks).
- **`--add-favorites`** — add favorited tracks that are missing from the playlist.

## Requirements

Just [uv](https://docs.astral.sh/uv/). uv manages the Python interpreter and
the virtual environment for you — you do **not** need to install Python yourself.

Install uv if you don't have it:

```sh
# macOS / Linux
curl -LsSf https://astral.sh/uv/install.sh | sh
# or: brew install uv
```

## Setup

From inside this folder:

```sh
uv sync
```

That reads `pyproject.toml`, downloads Python 3.12 if needed (pinned in
`.python-version`), creates `.venv/`, installs `tidalapi`, and writes `uv.lock`.

## Usage

Pick at least one operation (`--dedup`, `--remove-unfavorited`,
`--add-favorites`, or any combination). Default is a **dry run** — it prints
what it *would* change and changes nothing.

```sh
# Preview duplicates (no changes)
uv run tidal_dedup.py "https://tidal.com/browse/playlist/<UUID>" --dedup

# Actually remove the duplicates
uv run tidal_dedup.py "https://tidal.com/browse/playlist/<UUID>" --dedup --apply

# Remove tracks you haven't favorited
uv run tidal_dedup.py "https://tidal.com/browse/playlist/<UUID>" --remove-unfavorited --apply

# Add liked tracks that aren't in the playlist yet
uv run tidal_dedup.py "https://tidal.com/browse/playlist/<UUID>" --add-favorites --apply

# Same, but give previously refused tracks another try
uv run tidal_dedup.py "https://tidal.com/browse/playlist/<UUID>" --add-favorites --retry-unaddable --apply

# Make the playlist match your favorites exactly
uv run tidal_dedup.py "https://tidal.com/browse/playlist/<UUID>" --add-favorites --remove-unfavorited --apply
```

The playlist argument accepts any TIDAL URL form
(`tidal.com/browse/playlist/...`, `listen.tidal.com/playlist/...`, etc.) or a
bare playlist UUID. Quote the URL so your shell doesn't choke on `?`/`&`.

When both removal operations are selected, the removal lists are merged — a
track is removed once even if it's both a duplicate and unfavorited.

`--add-favorites` runs before any removals, so removals see the tracks that
were just added.

### Dedup modes

`--mode` applies to `--dedup`:

| Mode             | What counts as a duplicate                                   |
|------------------|--------------------------------------------------------------|
| `--mode exact`   | (default) Same track ID — i.e. literally added twice.        |
| `--mode fuzzy`   | Same song under different release IDs (album/deluxe/remaster), matched on normalized artist + title. More aggressive — preview first. |

### Removing unfavorited tracks

`--remove-unfavorited` keeps only tracks that are in your account's favorites
("liked") list and removes the rest. Matching is by track ID, so a song
favorited under a different release (album vs. single) won't count as favorited
— preview first to be sure.

### Adding favorited tracks

`--add-favorites` appends every favorite that isn't already in the playlist,
in favorites order, at the end. Matching is by track ID, so a song already in
the playlist under a different release ID gets added again as a second copy.

Tracks TIDAL refuses to add — unavailable in your region, say — are reported
and recorded in `unaddable.json`, keyed by playlist. Later runs skip them, so
a handful of unavailable favorites doesn't mean a doomed add attempt on every
run. The dry-run preview lists what it's skipping and why.

`--retry-unaddable` ignores that record for one run and tries every refused
track again. Anything that still fails goes back on the list; anything that
succeeds is dropped from it. Use it after moving country, or when a track
you expected has gone missing from the playlist.

`unaddable.json` is plain JSON (`{playlist UUID: {track ID: "artist - title"}}`)
and gitignored. Delete it to clear the record entirely.

Combining `--add-favorites` with `--dedup --mode fuzzy` is not stable across
runs: fuzzy dedup drops the alternate release, and the next `--add-favorites`
run puts it back.

## Authentication

On first run the script prints a `link.tidal.com` URL. Open it in a browser, log
into TIDAL, and approve. The OAuth session is cached to `tidal_session.json`
(mode `600`) so later runs skip the login. Delete that file to force re-auth.

`tidal_session.json` holds live credentials — it's gitignored, and you should
keep it out of any synced/shared folder.

## Notes for large playlists

- Track listing is paginated (100/page), so 800+ track playlists are handled.
- Removal runs in passes that re-fetch fresh state each time, which keeps it
  robust against the etag/`412` errors that can occur when firing many
  sequential edits at a big playlist. The script is idempotent — re-running it
  is always safe.

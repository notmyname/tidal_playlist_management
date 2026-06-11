# tidal-dedup

Clean up a TIDAL playlist. Two operations you can run on their own or together:

- **`--dedup`** — remove duplicate tracks (keeps the first occurrence).
- **`--remove-unfavorited`** — remove tracks that aren't in your TIDAL favorites
  (your "liked" tracks).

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

Pick at least one operation (`--dedup`, `--remove-unfavorited`, or both).
Default is a **dry run** — it prints what it *would* remove and changes nothing.

```sh
# Preview duplicates (no changes)
uv run tidal_dedup.py "https://tidal.com/browse/playlist/<UUID>" --dedup

# Actually remove the duplicates
uv run tidal_dedup.py "https://tidal.com/browse/playlist/<UUID>" --dedup --apply

# Remove tracks you haven't favorited
uv run tidal_dedup.py "https://tidal.com/browse/playlist/<UUID>" --remove-unfavorited --apply

# Do both in one pass
uv run tidal_dedup.py "https://tidal.com/browse/playlist/<UUID>" --dedup --remove-unfavorited --apply
```

The playlist argument accepts any TIDAL URL form
(`tidal.com/browse/playlist/...`, `listen.tidal.com/playlist/...`, etc.) or a
bare playlist UUID. Quote the URL so your shell doesn't choke on `?`/`&`.

When both operations are selected, the removal lists are merged — a track is
removed once even if it's both a duplicate and unfavorited.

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

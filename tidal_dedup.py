#!/usr/bin/env python3
"""
Clean up a TIDAL playlist.

Two operations, selectable via flags (combine them to do both in one run):

  --dedup               Remove repeated occurrences of the SAME track,
                        keeping the first. Pair with --mode:
                          --mode exact  (default) keys on track ID.
                          --mode fuzzy  also collapses the same song under
                                        different release IDs (album / deluxe /
                                        remaster) via normalized (artist, title).
  --remove-unfavorited  Remove tracks that are not in your TIDAL favorites
                        (the "liked" tracks on your account).
  --add-favorites       Add favorited tracks that are missing from the playlist.
  --retry-unaddable     Retry favorites TIDAL refused to add on an earlier run.

When --add-favorites is combined with a removal operation, tracks are added
first, then removals run against the resulting playlist.

Favorites TIDAL refuses to add (unavailable in your region, say) are recorded
in unaddable.json and skipped on later runs, so they aren't retried forever.
Pass --retry-unaddable to try them once more.

Accepts a full TIDAL playlist URL or a bare playlist UUID.

Default is a DRY RUN. Pass --apply to actually mutate the playlist.

Usage:
    uv run tidal_dedup.py "<url-or-uuid>" --dedup                       # preview
    uv run tidal_dedup.py "<url-or-uuid>" --dedup --apply               # commit
    uv run tidal_dedup.py "<url-or-uuid>" --dedup --mode fuzzy --apply
    uv run tidal_dedup.py "<url-or-uuid>" --remove-unfavorited --apply
    uv run tidal_dedup.py "<url-or-uuid>" --add-favorites --apply
    uv run tidal_dedup.py "<url-or-uuid>" --add-favorites --retry-unaddable --apply
    uv run tidal_dedup.py "<url-or-uuid>" --dedup --remove-unfavorited --apply

First run opens an OAuth link in your terminal; the session is cached to
tidal_session.json so later runs skip the login.
"""

import argparse
import json
import os
import re
import sys
import unicodedata

import tidalapi
from tidalapi.playlist import UserPlaylist

SESSION_FILE = "tidal_session.json"
UNADDABLE_FILE = "unaddable.json"

# Matches a standard UUID anywhere in the input (URL or bare).
UUID_RE = re.compile(
    r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}",
    re.IGNORECASE,
)


def parse_playlist_id(arg: str) -> str:
    """Extract a playlist UUID from any TIDAL URL form, or accept a bare UUID.

    Handles:
      https://tidal.com/browse/playlist/<UUID>
      https://tidal.com/playlist/<UUID>
      https://listen.tidal.com/playlist/<UUID>
      ...with or without query strings / trailing slashes
      <UUID>
    """
    m = UUID_RE.search(arg.strip())
    if not m:
        sys.exit(f"Could not find a playlist UUID in: {arg!r}")
    return m.group(0)


def get_session() -> tidalapi.Session:
    session = tidalapi.Session()
    if os.path.exists(SESSION_FILE):
        try:
            with open(SESSION_FILE) as f:
                data = json.load(f)
            ok = session.load_oauth_session(
                data["token_type"],
                data["access_token"],
                data.get("refresh_token"),
                data.get("expiry_time"),
            )
            if ok and session.check_login():
                return session
        except Exception:
            pass  # fall through to interactive login

    # Interactive login: prints a link.tidal.com URL to authorize in a browser.
    session.login_oauth_simple()
    if not session.check_login():
        sys.exit("Login failed.")

    with open(SESSION_FILE, "w") as f:
        json.dump(
            {
                "token_type": session.token_type,
                "access_token": session.access_token,
                "refresh_token": session.refresh_token,
                "expiry_time": session.expiry_time.isoformat()
                if session.expiry_time
                else None,
            },
            f,
        )
    os.chmod(SESSION_FILE, 0o600)  # tokens are sensitive; lock the file down
    return session


def load_unaddable(playlist_id: str) -> dict:
    """Tracks TIDAL refused to add to this playlist, as {track id: label}.

    Keyed by playlist so one refusal doesn't suppress the track everywhere.
    """
    try:
        with open(UNADDABLE_FILE) as f:
            return json.load(f).get(playlist_id, {})
    except (OSError, ValueError):
        return {}


def save_unaddable(playlist_id: str, entries: dict) -> None:
    """Replace this playlist's unaddable list, leaving other playlists' alone."""
    try:
        with open(UNADDABLE_FILE) as f:
            data = json.load(f)
    except (OSError, ValueError):
        data = {}
    if entries:
        data[playlist_id] = entries
    else:
        data.pop(playlist_id, None)
    with open(UNADDABLE_FILE, "w") as f:
        json.dump(data, f, indent=2, sort_keys=True)


def fetch_all_tracks(playlist) -> list:
    """Page through the playlist; .tracks() caps at 100 per call."""
    tracks, offset = [], 0
    while True:
        batch = playlist.tracks(limit=100, offset=offset)
        if not batch:
            break
        tracks.extend(batch)
        offset += len(batch)
        if len(batch) < 100:
            break
    return tracks


def fetch_favorites(session) -> list:
    """Collect every track the user has favorited (liked).

    The offset advances by a fixed page size rather than by len(batch):
    tidalapi drops favorites it can't fully parse (e.g. tracks unavailable in
    your region), so a 100-item server page can return fewer than 100 tracks.
    Stepping by len(batch) would mistake a short page for the end and stop
    early; stepping by the page size keeps us aligned to the server's paging
    until an empty page signals the real end.
    """
    favorites = session.user.favorites
    tracks, offset, page = [], 0, 100
    while True:
        batch = favorites.tracks(limit=page, offset=offset)
        if not batch:
            break
        tracks.extend(batch)
        offset += page
    return tracks


def norm(s: str) -> str:
    """Normalize for fuzzy matching: strip accents, parens/brackets, punctuation."""
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode()
    s = re.sub(r"[\(\[].*?[\)\]]", "", s)        # drop "(Remastered)", "[Live]" etc.
    s = re.sub(r"[^a-z0-9]+", " ", s.lower())
    return s.strip()


def find_dupes(tracks: list, mode: str):
    """Return [(index, track), ...] to remove, keeping first occurrence of each key."""
    seen, to_remove = set(), []
    for i, t in enumerate(tracks):
        if mode == "exact":
            key = t.id
        else:  # fuzzy
            artist = t.artist.name if t.artist else ""
            key = (norm(artist), norm(t.name))
        if key in seen:
            to_remove.append((i, t))
        else:
            seen.add(key)
    return to_remove


def find_unfavorited(tracks: list, favorite_ids: set):
    """Return [(index, track), ...] for tracks not in the user's favorites."""
    return [(i, t) for i, t in enumerate(tracks) if t.id not in favorite_ids]


def find_missing_favorites(tracks: list, favorites: list):
    """Return favorited tracks that aren't already in the playlist.

    Matching is by track ID, in favorites order. A favorite listed twice (the
    same ID under two entries) is added once.
    """
    present = {t.id for t in tracks}
    missing, seen = [], set()
    for t in favorites:
        if t.id in present or t.id in seen:
            continue
        seen.add(t.id)
        missing.append(t)
    return missing


def compute_removals(tracks, *, dedup_mode, remove_unfavorited, favorite_ids):
    """Map each playlist index slated for removal to (track, reason).

    Operations are unioned: a track flagged by more than one operation is
    listed once, under the first reason that flagged it.
    """
    to_remove = {}
    if dedup_mode:
        for idx, t in find_dupes(tracks, dedup_mode):
            to_remove.setdefault(idx, (t, "duplicate"))
    if remove_unfavorited:
        for idx, t in find_unfavorited(tracks, favorite_ids):
            to_remove.setdefault(idx, (t, "not favorited"))
    return to_remove


def preview(
    session,
    playlist_id,
    *,
    dedup_mode,
    remove_unfavorited,
    add_favorites,
    favorites,
    unaddable,
):
    """Print planned changes. Returns True if there is anything to do.

    Both lists are computed against the playlist as it stands now, so when
    additions and removals are combined the removal list doesn't account for
    the tracks about to be added.
    """
    playlist = UserPlaylist(session, playlist_id)
    tracks = fetch_all_tracks(playlist)
    favorite_ids = {t.id for t in favorites}
    print(f"Playlist: {playlist.name!r}")
    print(f"Total tracks: {len(tracks)}")

    to_add, blocked = [], []
    if add_favorites:
        for t in find_missing_favorites(tracks, favorites):
            (blocked if str(t.id) in unaddable else to_add).append(t)
    to_remove = compute_removals(
        tracks,
        dedup_mode=dedup_mode,
        remove_unfavorited=remove_unfavorited,
        favorite_ids=favorite_ids,
    )
    if blocked:
        print(f"\nSkipping {len(blocked)} track(s) TIDAL refused earlier "
              f"(--retry-unaddable to try again):\n")
        for t in blocked:
            artist = t.artist.name if t.artist else "?"
            print(f"  (unaddable) {artist} - {t.name}")
    if not to_add and not to_remove:
        print("Nothing to add or remove. Nothing to do.")
        return False

    if to_add:
        print(f"\nTracks to add: {len(to_add)}\n")
        for t in to_add:
            artist = t.artist.name if t.artist else "?"
            print(f"  (favorite) {artist} - {t.name}")
    if to_remove:
        print(f"\nTracks to remove: {len(to_remove)}\n")
        for idx in sorted(to_remove):
            t, reason = to_remove[idx]
            artist = t.artist.name if t.artist else "?"
            print(f"  [{idx:>4}] ({reason}) {artist} - {t.name}")
    return True


def apply_additions(
    session, playlist_id, favorites, *, unaddable, batch: int = 100
) -> int:
    """Append favorited tracks missing from the playlist, in favorites order.

    Adds in batches (the API caps a single add) and re-fetches between batches
    for a fresh etag, matching how removals are done. `unaddable` is the skip
    list loaded from disk; it is updated in place and written back, so tracks
    TIDAL refuses are not retried on later runs.
    """
    total_added = 0
    while True:
        playlist = UserPlaylist(session, playlist_id)
        tracks = fetch_all_tracks(playlist)
        to_add = [
            t
            for t in find_missing_favorites(tracks, favorites)
            if str(t.id) not in unaddable
        ]
        if not to_add:
            break
        batch_tracks = to_add[:batch]
        added = {str(i) for i in playlist.add([t.id for t in batch_tracks])}
        total_added += len(added)
        # TIDAL silently drops tracks it won't add (unavailable in your region,
        # say). Record those so this pass — and later runs — leave them alone.
        rejected = [t for t in batch_tracks if str(t.id) not in added]
        if rejected:
            print(f"  {len(rejected)} track(s) could not be added; "
                  f"recording them in {UNADDABLE_FILE}.")
            for t in rejected:
                artist = t.artist.name if t.artist else "?"
                unaddable[str(t.id)] = f"{artist} - {t.name}"
    # Always write: a retry run starts from an empty list, so this clears out
    # entries that went through this time.
    save_unaddable(playlist_id, unaddable)
    return total_added


def apply_removals(
    session,
    playlist_id,
    *,
    dedup_mode,
    remove_unfavorited,
    favorite_ids,
    max_passes: int = 10,
) -> int:
    """Remove flagged tracks in passes. Each pass re-fetches fresh state (fresh
    etag), so sequential removals on an 800+ track playlist stay robust against
    the 412 / etag-mismatch errors that can crop up mid-run. Idempotent: safe to
    re-run."""
    total_removed = 0
    for _ in range(max_passes):
        playlist = UserPlaylist(session, playlist_id)
        tracks = fetch_all_tracks(playlist)
        to_remove = compute_removals(
            tracks,
            dedup_mode=dedup_mode,
            remove_unfavorited=remove_unfavorited,
            favorite_ids=favorite_ids,
        )
        if not to_remove:
            break
        removed = 0
        try:
            # Bottom-up so indices stay valid as the list shrinks.
            for idx in sorted(to_remove, reverse=True):
                playlist.remove_by_index(idx)
                removed += 1
        except Exception as e:
            print(f"  pass hit an error after {removed} removals ({e}); "
                  f"re-fetching and continuing...")
        total_removed += removed
        if removed == 0:
            print("Could not make progress; stopping.")
            break
    return total_removed


def main():
    ap = argparse.ArgumentParser(description="Clean up a TIDAL playlist.")
    ap.add_argument("playlist", help="TIDAL playlist URL or UUID")
    ap.add_argument("--dedup", action="store_true",
                    help="Remove duplicate tracks")
    ap.add_argument("--mode", choices=["exact", "fuzzy"], default="exact",
                    help="Dedup matching mode (used with --dedup)")
    ap.add_argument("--remove-unfavorited", action="store_true",
                    help="Remove tracks that are not in your TIDAL favorites")
    ap.add_argument("--add-favorites", action="store_true",
                    help="Add favorited tracks that are missing from the playlist")
    ap.add_argument("--retry-unaddable", action="store_true",
                    help="Retry favorites TIDAL refused to add on an earlier run "
                         f"(recorded in {UNADDABLE_FILE})")
    ap.add_argument("--apply", action="store_true",
                    help="Actually change the playlist (default is dry run)")
    args = ap.parse_args()

    if not args.dedup and not args.remove_unfavorited and not args.add_favorites:
        ap.error("Choose at least one operation: --dedup, --remove-unfavorited "
                 "and/or --add-favorites")

    playlist_id = parse_playlist_id(args.playlist)
    session = get_session()

    dedup_mode = args.mode if args.dedup else None
    favorites = []
    if args.remove_unfavorited or args.add_favorites:
        favorites = fetch_favorites(session)
        print(f"Favorites: {len(favorites)} liked track(s)")

    # A retry run starts with an empty skip list, so every previously refused
    # track gets one more attempt.
    unaddable = {} if args.retry_unaddable else load_unaddable(playlist_id)

    has_changes = preview(
        session,
        playlist_id,
        dedup_mode=dedup_mode,
        remove_unfavorited=args.remove_unfavorited,
        add_favorites=args.add_favorites,
        favorites=favorites,
        unaddable=unaddable,
    )
    if not has_changes:
        return
    if not args.apply:
        print("\nDry run. Re-run with --apply to make these changes.")
        return

    # Add first: removals re-fetch the playlist, so they see the new tracks and
    # can still weed out duplicates the additions introduced.
    added = 0
    if args.add_favorites:
        print("\nAdding...")
        added = apply_additions(
            session, playlist_id, favorites, unaddable=unaddable
        )
        print(f"Added {added} track(s).")

    removed = 0
    if dedup_mode or args.remove_unfavorited:
        print("\nRemoving...")
        removed = apply_removals(
            session,
            playlist_id,
            dedup_mode=dedup_mode,
            remove_unfavorited=args.remove_unfavorited,
            favorite_ids={t.id for t in favorites},
        )
        print(f"Removed {removed} track(s).")

    print(f"\nDone. Added {added}, removed {removed}.")


if __name__ == "__main__":
    main()

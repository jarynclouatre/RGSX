"""Ranked game lists joined to the catalog, shared by the web UI and the device app."""
import json
import logging
import os
import re

import config
import database
from game_filters import GameFilters
from history import IGNORED_ROM_SCAN_EXTENSIONS, load_downloaded_games, load_history, normalize_downloaded_game_name
from network import _is_arm_device, is_1fichier_url
from rgsx_settings import apply_symlink_path, get_platform_custom_path, load_game_filters
from top_games_names import DATA_FILE, DISC_TAG, base_name, catalog_keys, disc_number, is_game_row, is_listed_source, match_key, search_words
from utils import local_platform_folder, parse_torrent_download_url, sanitize_filename

logger = logging.getLogger(__name__)

_FINISHED = ("Download_OK", "Completed", "Seeding")
_UNPACKING = ("Extracting", "Converting")
# The demo filter of game_filters.py matches inside words, so "(Greatest Hits)" would count as a test build.
_NOT_FULL_GAME = re.compile(r"\[bios\]|\((?:[^)]*\b)?(beta|demo|proto|prototype|sample|kiosk|preview|test|debug|alpha|pre-?release|unfinished"
                            r"|wip|bootleg|taikenban|trial (?:version|edition|disc)|promo|bonus disc|append|making of)\b[^)]*\)", re.I)

_lists = None
_matched = {}


def load_lists():
    """Read the shipped lists once. A missing or broken file just means no lists."""
    global _lists
    if _lists is None:
        try:
            with open(DATA_FILE, encoding="utf-8") as handle:
                _lists = json.load(handle)
            if not isinstance(_lists.get("systems"), dict):
                raise ValueError("no systems")
        except (OSError, ValueError, AttributeError) as exc:
            logger.warning("Top games list unavailable: %s", exc)
            _lists = {"built": "", "systems": {}}
    return _lists


def built_date():
    return load_lists().get("built", "")


def _platforms():
    # Held in memory: the device app calls this on its main thread, which must not wait on the database.
    return config.platform_dicts or database.list_platforms(config.DB_PATH)


def _catalog_folder(platform):
    # The lists and the database use catalog names; on dArkOS "folder" is the name on disk.
    return platform.get("catalog_folder") or platform["folder"]


def list_systems(visible_platforms):
    """Consoles that have a list and at least one source this user can see."""
    systems = {}
    for platform in _platforms():
        name = platform["platform_name"]
        folder = _catalog_folder(platform)
        if name in visible_platforms and folder in load_lists()["systems"] and is_listed_source(name):
            systems.setdefault(folder, {"folder": folder, "platform": name,
                                        "name": database.platform_display_name(name)})
    return sorted(systems.values(), key=lambda system: system["name"].lower())


def folder_of(platform_name):
    for platform in _platforms():
        if platform["platform_name"] == platform_name:
            return _catalog_folder(platform)
    return ""


def _sources_of(folder):
    return [p["platform_name"] for p in _platforms() if _catalog_folder(p) == folder]


# Matching: which catalog rows belong to which ranked game

def _catalog_version():
    # A sync moves the cursor and revision; its writes do not add catalog changes.
    return (database.catalog_sequence(config.DB_PATH), database.get_sync_cursor(config.DB_PATH),
            database.get_catalog_visibility_revision(config.DB_PATH))


def _catalog_rows(folder):
    for row in database.iter_games_in_folder(folder, config.DB_PATH):
        if is_game_row(row["platform_name"], row["name"]):
            yield row


def _matched_rows(folder):
    """Catalog rows per list entry, kept until the catalog changes."""
    version = _catalog_version()
    cached = _matched.get(folder)
    if cached and cached[0] == version:
        return cached[1:]
    entries = load_lists()["systems"].get(folder, [])
    positions = {}
    for position, entry in enumerate(entries):
        for key in [match_key(entry["title"])] + entry.get("names", []):
            positions.setdefault(key, []).append(position)
    matched = [{} for _ in entries]
    record_owners = {}
    for row in _catalog_rows(folder):
        found = {position for key in catalog_keys(row["name"]) for position in positions.get(key, ())}
        for position in found:
            # The same name listed twice on one source: downloads take the first anyway.
            matched[position].setdefault((row["platform_name"], row["name"]), row)
        record_owners.setdefault(_record_name(row["name"]), set()).update(found or {None})
    matched = [list(rows.values()) for rows in matched]
    # Records lose so much of a name that "Dr. Mario" and "Dr. Chaos" are both "dr": only an unshared name says which game.
    record_names = {name: owners.pop() for name, owners in record_owners.items() if len(owners) == 1 and None not in owners}
    _matched[folder] = (version, matched, record_names)
    return matched, record_names


def _record_name(row_name):
    """The name a download record ends up with: each save strips what looks like an extension again."""
    name = base_name(row_name)
    while name != (shorter := normalize_downloaded_game_name(name)):
        name = shorter
    return name


# Options: which rows this user can download, best first

def _saved_filters():
    saved = load_game_filters() or {}
    filters = GameFilters()
    filters.load_from_dict(saved)
    # load_from_dict sets every region it was not given to "include", so only the saved ones show a choice.
    filters.chosen_regions = {region for region, state in saved.get("region_filters", {}).items() if state == "include"}
    return filters


def _not_full_game(name):
    return bool(_NOT_FULL_GAME.search(name))


def _filtered_rows(rows, filters):
    """Saved filters, per source as in the normal lists: "one ROM per game" must keep a dead source's mirror."""
    # "One ROM per game" must choose among the regions the user asked for.
    if filters.chosen_regions:
        rows = [row for row in rows if filters.chosen_regions.intersection(GameFilters.get_game_regions(base_name(row["name"])))]
    excluded = {region for region, state in filters.region_filters.items() if state == "exclude"}
    kept = []
    for source in dict.fromkeys(row["platform_name"] for row in rows):
        source_rows = [row for row in rows if row["platform_name"] == source]
        if filters.one_rom_per_game:
            # The filter picks by region alone and would keep a demo over the game.
            source_rows = [row for row in source_rows if not _not_full_game(base_name(row["name"]))] or source_rows
            # It also keeps "(USA, Europe)" over "(USA)" with Europe excluded, and the browser then hides that row.
            source_rows = [row for row in source_rows
                           if not excluded.intersection(GameFilters.get_game_regions(base_name(row["name"])))] or source_rows
        games = [config.Game(name=row["name"], url=row["url"], size=row["size"], display_name=base_name(row["name"]))
                 for row in source_rows]
        row_of = {(row["name"], row["url"]): row for row in source_rows}
        kept += [row_of[game.name, game.url] for game in filters.apply_filters(games)]
    return kept


def _release_name(name):
    return DISC_TAG.sub("", re.sub(r"\s*\(dis[ck]\s*\d+[^)]*\)", "", os.path.splitext(name)[0], flags=re.I))


def _option_order(row, region_priority):
    name = base_name(row["name"])
    regions = GameFilters.get_game_regions(name)
    region = min((region_priority.index(r) for r in regions if r in region_priority), default=len(region_priority))
    revision = re.search(r"\(Rev ?([0-9A-Z.]+)\)", name)
    # Newest revision first: "Rev 2" before "Rev 1", "Rev B" before "Rev A"
    newest = -(float(revision.group(1)) if revision and revision.group(1).replace(".", "", 1).isdigit()
               else ord(revision.group(1)[0]) if revision else 0)
    disc = disc_number(name)
    base = _release_name(name)
    # Same release: a source that needs an account or a long wait goes after the free ones.
    return (_not_full_game(name), region, 0 if revision else 1, newest, is_1fichier_url(row["url"]),
            len(base), base, row["platform_name"], disc)


def _options(rows, visible_platforms, filters):
    arm = _is_arm_device()
    rows = [row for row in rows if row["platform_name"] in visible_platforms
            and not (arm and parse_torrent_download_url(row["url"]) is not None)]
    if filters.is_active() or filters.chosen_regions:
        rows = _filtered_rows(rows, filters)
    rows.sort(key=lambda row: _option_order(row, filters.region_priority))
    return [{
        "platform": row["platform_name"],
        "source": database.platform_source_from_name(row["platform_name"]),
        "name": row["name"],
        "url": row["url"],
        "size": row["size"] or row["size_bytes"] or "",
    } for row in rows]


# Ownership: what is really on disk, whichever app or process put it there

def _unfinished_files(sources):
    """Names still being written or left by a failure: downloads write straight to the final name."""
    latest = {}
    for entry in load_history():
        name = entry.get("game_name")
        if entry.get("platform") in sources and name:
            # Some hosts save under the name the server gives.
            files = [sanitize_filename(name), entry.get("local_filename"), entry.get("local_path")]
            for path in {base_name(f) for f in files if f}:
                # Several sources can write one file: the last attempt decides. A retry updates the time.
                moment = entry.get("timestamp") or ""
                if path not in latest or moment >= latest[path][0]:
                    latest[path] = (moment, entry.get("status"))
    unfinished = set()
    for path, (_, status) in latest.items():
        if status not in _FINISHED:
            unfinished.add(path)
        # An archive's contents are written under its own name while it unpacks.
        if status in _UNPACKING:
            unfinished.add(os.path.splitext(path)[0])
    return unfinished


def _rom_folders(folder, sources):
    folders = {apply_symlink_path(config.ROMS_FOLDER, local_platform_folder(folder))}
    folders.update(filter(None, map(get_platform_custom_path, sources)))
    return folders


def _names_in(path):
    """Names in a ROM folder and in its subfolders, which some people sort games into."""
    try:
        with os.scandir(path) as entries:
            found = [(entry.name, entry.path if entry.is_dir() and not entry.name.startswith(".") else None)
                     for entry in entries]
    except OSError:
        return
    for name, subfolder in found:
        if not subfolder:
            yield name
            continue
        try:
            inside = os.listdir(subfolder)
        except OSError:
            continue
        # A folder counts as a game only if something is in it.
        if inside:
            yield name
        yield from inside


def _disk_games(folder, sources):
    """Complete files in a console's ROM folders, and which discs of each game they hold."""
    unfinished = _unfinished_files(sources)
    names = set()
    discs = {}
    for path in _rom_folders(folder, sources):
        for name in _names_in(path):
            stem, extension = os.path.splitext(name)
            if extension.lower() not in IGNORED_ROM_SCAN_EXTENSIONS and name not in unfinished \
                    and stem not in unfinished and not _not_full_game(name):
                names.add(name)
                for key in catalog_keys(name):
                    discs.setdefault(key, set()).add(disc_number(name))
    return names, discs


def _is_on_disk(keys, rows, names, discs):
    have = set().union(*(discs.get(key, ()) for key in keys))
    # A row in a folder is saved under its whole path, which no title key matches.
    have.update(disc_number(row["name"]) for row in rows if sanitize_filename(row["name"]) in names)
    if not have or 0 in have:
        return bool(have)
    releases = {}
    for row in rows:
        number = disc_number(base_name(row["name"]))
        if number:
            # Title and region: "(Disc 1) (Ichi)" and "(Disc 2) (Ni)" are one release.
            releases.setdefault(tuple(base_name(row["name"]).split(" (")[:2]), set()).add(number)
    return not releases or any(needed <= have for needed in releases.values())


def _recorded_positions(sources, record_names):
    downloaded = load_downloaded_games()
    return {record_names[name] for source in sources if is_listed_source(source)
            for name in downloaded.get(source, ()) if name in record_names}


def list_state(folder):
    """Changes when a console's list may need reloading, whatever process did the download."""
    sources = _sources_of(folder)
    times = []
    for path in sorted(_rom_folders(folder, sources)):
        try:
            times.append(os.stat(path).st_mtime)
        except OSError:
            times.append(0)
    return {
        "folder": folder,
        "catalog": _catalog_version(),
        "records": database.count_downloaded_games(config.DB_PATH),
        "filters": load_game_filters(),
        "unfinished": _unfinished_files(sources),
        "folder_times": times,
    }


# The two calls the screens use

def get_list(folder, visible_platforms):
    """One console's ranked games with their download options and owned state."""
    entries = load_lists()["systems"].get(folder)
    if not entries:
        return None
    filters = _saved_filters()
    sources = _sources_of(folder)
    names, discs = _disk_games(folder, sources)
    matched, record_names = _matched_rows(folder)
    recorded = _recorded_positions(sources, record_names)
    games = []
    for position, (entry, rows) in enumerate(zip(entries, matched)):
        keys = {match_key(entry["title"]), *entry.get("names", ())}
        games.append({
            "rank": position + 1,
            "title": entry["title"],
            "year": entry["year"],
            "score": entry["score"],
            "owned": "owned" if _is_on_disk(keys, rows, names, discs) else "downloaded" if position in recorded else "",
            "in_catalog": bool(rows),
            "options": _options(rows, visible_platforms, filters),
        })
    return games


def search_console(folder, title, visible_platforms, limit=30):
    """Catalog rows on this console containing the main words of a title."""
    words = search_words(title.split(":")[0])
    if not words:
        return []
    rows = [row for row in _catalog_rows(folder) if words <= search_words(base_name(row["name"]))]
    return _options(rows, visible_platforms, _saved_filters())[:limit]

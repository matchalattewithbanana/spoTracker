import json
import shutil
import sys
import unicodedata
from collections import Counter, OrderedDict
from datetime import datetime, timedelta
from pathlib import Path
import os
from functools import lru_cache

import feats
import platform_utils as pu
import settings
import spotify_api
from version import APP_NAME

# ── Paths ─────────────────────────────────────────────────────────────────────
save_dir      = pu.get_data_dir()

csv_file      = save_dir / "music-list.csv"
output_folder = save_dir / "reports"

# User settings (see settings.py), read once per report generation
_settings = settings.load()
MIN_LISTEN_SECONDS  = _settings["min_listen_seconds"]   # a play this short or shorter is a skip
LOW_PERC_THRESHOLD  = _settings["low_perc_threshold"]   # "Low %" filter and red colour in Tracks
HIGH_PERC_THRESHOLD = _settings["high_perc_threshold"]  # green colour in Tracks
RECENT_DAYS         = _settings["recent_days"]          # "Recent" in Tracks and the listening heatmap
SHORT_HISTORY_DAYS  = 90   # below this, the Overview suggests importing the Spotify history

data = []


# ── Helpers ───────────────────────────────────────────────────────────────────
def history_days(entries, today=None) -> int:
    """Days from the first recorded play to today (0 with no valid dates)."""
    first = None
    for e in entries:
        parts = e.date.split("-")
        if len(parts) == 3 and all(p.isdigit() for p in parts):
            key = (int(parts[2]), int(parts[1]), int(parts[0]))
            if first is None or key < first:
                first = key
    if first is None:
        return 0
    try:
        start = datetime(*first).date()
    except ValueError:
        return 0
    return ((today or datetime.today().date()) - start).days


def msgbox(title: str, message: str, kind: str = "info"):
    """Show a native message box. kind: "info", "warning" or "error"."""
    pu.show_message(title, message, kind)


def is_play(seconds: int) -> bool:
    """A record counts as a play when it lasted longer than MIN_LISTEN_SECONDS (shorter ones are skips)."""
    return seconds > MIN_LISTEN_SECONDS


@lru_cache(maxsize=4096)
def parse_day(value):
    return datetime.strptime(value, '%d-%m-%Y')


def sort_key(text: str) -> str:
    """Case- and accent-insensitive key, so "abba" and "Émilie" sort with their uppercase/plain peers."""
    return unicodedata.normalize("NFD", text).casefold()


def script_json(value, **kwargs):
    return json.dumps(value, ensure_ascii=False, **kwargs).replace('&', '\\u0026').replace('<', '\\u003c').replace('>', '\\u003e')


def resource_path(relative: str) -> Path:
    """Resolve the path to a bundled resource.

    Works both in development (reads next to the script) and in
    PyInstaller --onefile executables (reads from sys._MEIPASS).
    """
    if hasattr(sys, "_MEIPASS"):
        return Path(sys._MEIPASS) / relative
    return Path(__file__).parent / relative


# ── Data model ────────────────────────────────────────────────────────────────
class TrackEntry:
    __slots__ = ('artist', 'track', 'seconds_listened', 'date', 'time', 'feats')
    def __init__(self, artist, track, seconds_listened, date, time):
        self.artist           = sys.intern(artist)
        self.track            = sys.intern(track)
        self.seconds_listened = int(seconds_listened)
        self.date             = sys.intern(date)
        self.time             = time
        self.feats            = ()


def merge_songs(entries):
    """Rewrite entries to their merged artist/title and attach featured artists (see feats.py)."""
    songs = feats.canonicalize(Counter((e.artist, e.track) for e in entries))
    for e in entries:
        e.artist, e.track, e.feats = songs[(e.artist, e.track)]


def load_data(quiet=False):
    data.clear()
    if quiet and not csv_file.exists():
        return True
    if not csv_file.exists():
        msgbox(
            f"{APP_NAME} — Warning",
            "No recorded tracks yet.\n\n"
            "Listen to some music on Spotify or import your data on Settings and try again.",
            "warning",
        )
        return False

    try:
        with open(csv_file, mode="r", encoding="utf-8") as f:
            for line in f:
                parts = line.rstrip("\n").split(";")
                if len(parts) >= 5:
                    data.append(TrackEntry(*parts[:5]))
    except Exception as e:
        if quiet:
            raise
        msgbox(f"{APP_NAME} — Warning", f"Failed to read the data file:\n{e}", "warning")
        return False

    if not data and quiet:
        return True
    if not data:
        msgbox(
            f"{APP_NAME} — Warning",
            "No recorded tracks yet.\n\n"
            "Listen to some music on Spotify or import your data on Settings and try again.",
            "warning",
        )
        return False

    merge_songs(data)
    return True


# ── Report: tracks by artist ──────────────────────────────────────────────────
def generate_tracks_report() -> Path:
    template_path = resource_path("templates/report.html")
    try:
        template = template_path.read_text(encoding="utf-8")
    except FileNotFoundError:
        msgbox(
            f"{APP_NAME} — Error",
            f"Template not found:\n{template_path}",
            "error",
        )
        raise SystemExit(1)

    tracks_by_artist: dict = {}
    today  = datetime.today()
    window = timedelta(days=RECENT_DAYS)
    recent_map: dict = {} # (artist, track) -> played in the last RECENT_DAYS days
    first_played: dict = {}  # (artist, track) -> date of the first record (ISO, for sorting)
    last_index: dict = {}    # (artist, track) -> index of its latest valid play
    gap_map: dict = {}       # (artist, track) -> valid plays between its two most recent plays
    valid_index = 0          # data is chronological, so this is a running play counter

    for entry in data:
        artist  = entry.artist
        track   = entry.track
        seconds = entry.seconds_listened
        date    = parse_day(entry.date)
        key     = (artist, track)

        tracks_by_artist.setdefault(artist, {})
        if track not in tracks_by_artist[artist]:
            tracks_by_artist[artist][track] = {"plays": 0, "valid_plays": 0}
            recent_map[key] = False
            first_played[key] = date.strftime("%Y-%m-%d")

        tracks_by_artist[artist][track]["plays"] += 1
        if is_play(seconds):
            tracks_by_artist[artist][track]["valid_plays"] += 1
            if date >= today - window:
                recent_map[key] = True
            if key in last_index:
                gap_map[key] = valid_index - last_index[key] - 1
            last_index[key] = valid_index
            valid_index += 1

    sorted_artists = OrderedDict(
        (a, OrderedDict(sorted(t.items(), key=lambda x: sort_key(x[0]))))
        for a, t in sorted(tracks_by_artist.items(), key=lambda x: sort_key(x[0]))
    )

    tracks_list = []
    for artist, tracks in sorted_artists.items():
        for track, stats in tracks.items():
            if stats["plays"] == 0:
                continue
            perc   = round(stats["valid_plays"] / stats["plays"] * 100, 2)
            recent = recent_map.get((artist, track), False)
            tracks_list.append({
                "artist":     artist,
                "track":      track,
                "validPlays": stats["valid_plays"],
                "totalPlays": stats["plays"],
                "perc":       perc,
                "recent":     recent,
                "gap":        gap_map.get((artist, track)),
                "firstPlayed": first_played[(artist, track)],
                "key":        feats.song_key(artist, track),
            })

    html = (
        template
        .replace("{{ tracks_json }}", script_json(tracks_list))
        .replace("{{ limiar_baixo }}", str(LOW_PERC_THRESHOLD))
        .replace("{{ high_perc }}", str(HIGH_PERC_THRESHOLD))
        .replace("{{ min_listen }}", str(MIN_LISTEN_SECONDS))
        .replace("{{ recent_days }}", str(RECENT_DAYS))
    )

    out = output_folder / "tracks-by-artist.html"
    out.write_text(html.replace("{{ app_name }}", APP_NAME).replace("{{ api_port }}", str(spotify_api.PORT)), encoding="utf-8")
    return out


# ── Report: top artists ───────────────────────────────────────────────────────
def generate_top_artists() -> Path:
    template_path = resource_path("templates/top-artists.html")
    try:
        template = template_path.read_text(encoding="utf-8")
    except FileNotFoundError:
        msgbox(
            f"{APP_NAME} — Error",
            f"Template not found:\n{template_path}",
            "error",
        )
        raise SystemExit(1)

    # Keep names in dictionaries and stream compact integer rows. Date filtering
    # requires track identity, not repeated artist/title strings.
    artists, songs, dates = {}, {}, {}
    daily = {}
    for entry in data:
        artist = artists.setdefault(entry.artist, len(artists))
        track = songs.setdefault((entry.artist, entry.track), len(songs))
        try:
            day = dates.setdefault(entry.date, parse_day(entry.date).date().toordinal())
        except ValueError:
            continue
        guests = tuple(artists.setdefault(name, len(artists)) for name in entry.feats)
        key = (day, artist, track, guests)
        item = daily.setdefault(key, [0, 0])
        item[0] += entry.seconds_listened
        item[1] += 1
    prefix, suffix = template.replace("{{ app_name }}", APP_NAME).replace("{{ api_port }}", str(spotify_api.PORT)).split("{{ entries_json }}", 1)
    out = output_folder / "top-artists.html"
    with out.open("w",encoding="utf-8") as stream:
        stream.write(prefix)
        stream.write('{"artists":')
        stream.write(script_json(list(artists),separators=(",",":")))
        stream.write(',"rows":[')
        for index, ((day, artist, track, guests), (seconds, plays)) in enumerate(daily.items()):
            if index:
                stream.write(",")
            stream.write(script_json([day,artist,track,seconds,plays,*guests],separators=(",",":")))
        stream.write("]}")
        stream.write(suffix)
    return out

# ── Report: overview dashboard ────────────────────────────────────────────────
def generate_overview() -> Path:
    template_path = resource_path("templates/overview.html")
    try:
        template = template_path.read_text(encoding="utf-8")
    except FileNotFoundError:
        msgbox(
            f"{APP_NAME} — Error",
            f"Template not found:\n{template_path}",
            "error",
        )
        raise SystemExit(1)

    total_seconds = 0
    total_plays   = 0
    artist_set    = set()
    track_set     = set()

    # Aggregation maps
    track_plays: dict   = {}   # (artist, track) -> plays
    artist_agg: dict    = {}   # artist -> {plays, tracks: set, seconds}
    weekday_seconds     = [0] * 7  # Mon=0, Sun=6

    for entry in data:
        sec = entry.seconds_listened
        total_plays += 1
        total_seconds += sec
        artist_set.add(entry.artist)
        track_set.add((entry.artist, entry.track))

        # Track plays (only valid plays)
        key = (entry.artist, entry.track)
        if is_play(sec):
            track_plays[key] = track_plays.get(key, 0) + 1

        # Artist aggregation
        if entry.artist not in artist_agg:
            artist_agg[entry.artist] = {"plays": 0, "tracks": set(), "seconds": 0}
        artist_agg[entry.artist]["plays"] += 1
        artist_agg[entry.artist]["tracks"].add(entry.track)
        artist_agg[entry.artist]["seconds"] += sec

        # Weekday activity
        try:
            d = parse_day(entry.date)
            weekday_seconds[d.weekday()] += sec
        except ValueError:
            pass

    # Top 5 tracks by valid plays
    top_tracks = sorted(track_plays.items(), key=lambda x: x[1], reverse=True)[:5]
    top_tracks_list = [
        {"artist": k[0], "track": k[1], "plays": v}
        for k, v in top_tracks
    ]

    # Top 5 artists by plays
    top_artists = sorted(
        [
            {"artist": a, "plays": d["plays"], "tracks": len(d["tracks"]), "seconds": d["seconds"]}
            for a, d in artist_agg.items()
        ],
        key=lambda x: x["plays"],
        reverse=True,
    )[:5]

    # Weekday activity (minutes)
    day_names = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
    weekday_activity = [
        {"day": day_names[i], "minutes": round(weekday_seconds[i] / 60)}
        for i in range(7)
    ]

    # Recent activity (last 10 entries, most recent first)
    recent_entries = data[-10:][::-1]
    recent_activity = [
        {
            "artist":  e.artist,
            "track":   e.track,
            "seconds": e.seconds_listened,
            "date":    e.date,
            "time":    e.time,
        }
        for e in recent_entries
    ]

    today = datetime.today()
    window = timedelta(days=RECENT_DAYS)
    heatmap_seconds = [[0] * 24 for _ in range(7)]

    for entry in data:
        try:
            d = parse_day(entry.date)
        except ValueError:
            continue
        if d < today - window:
            continue

        try:
            time_parts = entry.time.split(":")
            start_hour = int(time_parts[0])
            start_min  = int(time_parts[1]) if len(time_parts) > 1 else 0
            start_sec  = int(time_parts[2]) if len(time_parts) > 2 else 0
        except (ValueError, IndexError):
            continue

        remaining = entry.seconds_listened
        current_hour = start_hour
        current_wd = d.weekday()
        offset_in_hour = start_min * 60 + start_sec

        while remaining > 0 and current_hour < 24 + start_hour:
            left_in_hour = 3600 - offset_in_hour
            chunk = min(remaining, left_in_hour)
            h = current_hour % 24
            wd = current_wd if current_hour < 24 else (current_wd + 1) % 7
            heatmap_seconds[wd][h] += chunk
            remaining -= chunk
            offset_in_hour = 0
            current_hour += 1

    weekday_count = [0] * 7
    for i in range(RECENT_DAYS + 1):
        d = today - timedelta(days=i)
        weekday_count[d.weekday()] += 1

    heatmap = []
    for wd in range(7):
        row = []
        for hr in range(24):
            total_sec = heatmap_seconds[wd][hr]
            divisor = weekday_count[wd] if weekday_count[wd] > 0 else 1
            avg_min = round(total_sec / 60 / divisor)
            row.append(avg_min)
        heatmap.append(row)

    days_recorded = history_days(data)
    overview = {
        "totalMinutes":   round(total_seconds / 60),
        "totalSeconds":   total_seconds,
        "totalPlays":     total_plays,
        "distinctArtists": len(artist_set),
        "distinctTracks":  len(track_set),
        "topTracks":      top_tracks_list,
        "topArtists":     top_artists,
        "weekdayActivity": weekday_activity,
        "recentActivity":  recent_activity,
        "heatmap":         heatmap,
        "historyDays":     days_recorded,
        "historyNotice":   days_recorded < SHORT_HISTORY_DAYS,
    }

    html = (
        template
        .replace("{{ overview_json }}", script_json(overview))
        .replace("{{ api_port }}", str(spotify_api.PORT))
    )

    out = output_folder / "overview.html"
    out.write_text(html.replace("{{ app_name }}", APP_NAME).replace("{{ api_port }}", str(spotify_api.PORT)), encoding="utf-8")
    return out, overview


def generate_stats_page(overview_data: dict) -> Path:
    template_path = resource_path("templates/stats.html")
    try:
        template = template_path.read_text(encoding="utf-8")
    except FileNotFoundError:
        msgbox(
            f"{APP_NAME} — Error",
            f"Template not found:\n{template_path}",
            "error",
        )
        raise SystemExit(1)

    today = datetime.today()

    # ── Listening Streak ──────────────────────────────────────────
    listening_dates = set()
    for entry in data:
        try:
            d = parse_day(entry.date).date()
            if is_play(entry.seconds_listened):
                listening_dates.add(d)
        except ValueError:
            pass

    sorted_dates = sorted(listening_dates)
    current_streak = 0
    best_streak = 0

    if sorted_dates:
        # Current streak (counting back from today)
        check = today.date()
        while check in listening_dates:
            current_streak += 1
            check -= timedelta(days=1)

        # Best streak ever
        streak = 1
        for i in range(1, len(sorted_dates)):
            if (sorted_dates[i] - sorted_dates[i - 1]).days == 1:
                streak += 1
            else:
                if streak > best_streak:
                    best_streak = streak
                streak = 1
        best_streak = max(best_streak, streak)

    # ── Monthly Trend (last 12 months) ──────────────────────────────
    month_seconds: dict = {}
    for entry in data:
        try:
            d = parse_day(entry.date)
        except ValueError:
            continue
        key = d.strftime("%Y-%m")
        month_seconds[key] = month_seconds.get(key, 0) + entry.seconds_listened

    sorted_months = sorted(month_seconds.keys())[-12:]
    monthly_trend = [
        {"month": m, "minutes": round(month_seconds[m] / 60)}
        for m in sorted_months
    ]

    stats_data = {
        "weekdayActivity":  overview_data["weekdayActivity"],
        "topArtists":       overview_data["topArtists"],
        "heatmap":          overview_data["heatmap"],
        "currentStreak":    current_streak,
        "bestStreak":       best_streak,
        "totalDaysTracked": len(sorted_dates),
        "monthlyTrend":     monthly_trend,
    }

    html = (
        template
        .replace("{{ stats_json }}", script_json(stats_data))
        .replace("{{ recent_days }}", str(RECENT_DAYS))
    )

    out = output_folder / "stats.html"
    out.write_text(html.replace("{{ app_name }}", APP_NAME).replace("{{ api_port }}", str(spotify_api.PORT)), encoding="utf-8")
    return out


# ── Report: shareable summary images ──────────────────────────────────────────
def generate_share_page() -> Path:
    template_path = resource_path("templates/share.html")
    try:
        template = template_path.read_text(encoding="utf-8")
    except FileNotFoundError:
        msgbox(
            f"{APP_NAME} — Error",
            f"Template not found:\n{template_path}",
            "error",
        )
        raise SystemExit(1)

    # Each period starts on this date and ends today (inclusive); None = since the first record
    today = datetime.today().date()
    periods = [
        ("7d",  "Last 7 days",     today - timedelta(days=6)),
        ("30d", "Last 30 days",    today - timedelta(days=29)),
        ("90d", "Last 90 days",    today - timedelta(days=89)),
        ("1y",  "Last 12 months",  today - timedelta(days=364)),
        ("ytd", f"{today.year} so far", today.replace(month=1, day=1)),
        ("all", "All time",        None),
    ]
    agg = {key: {"seconds": 0, "artists": {}, "tracks": {}} for key, _, _ in periods}
    dates: dict = {}   # date string -> date (strptime is the slow part, and dates repeat a lot)
    first_date = None

    for entry in data:
        if entry.date not in dates:
            try:
                dates[entry.date] = parse_day(entry.date).date()
            except ValueError:
                dates[entry.date] = None
        d = dates[entry.date]
        if d is not None and (first_date is None or d < first_date):
            first_date = d

        key = (entry.artist, entry.track)
        sec = entry.seconds_listened
        valid = is_play(sec)
        for name, _, start in periods:
            if start is not None and (d is None or d < start):
                continue
            a = agg[name]
            a["seconds"] += sec
            # Skips don't count as having listened to an artist or song
            if valid:
                a["artists"][entry.artist] = a["artists"].get(entry.artist, 0) + 1
                a["tracks"][key] = a["tracks"].get(key, 0) + 1

    share_data = []
    for name, label, start in periods:
        a = agg[name]
        top_artists = sorted(a["artists"].items(), key=lambda x: x[1], reverse=True)[:5]
        top_tracks  = sorted(a["tracks"].items(), key=lambda x: x[1], reverse=True)[:5]
        start = start or first_date or today
        share_data.append({
            "key":        name,
            "label":      label,
            "from":       start.isoformat(),
            "to":         today.isoformat(),
            "minutes":    round(a["seconds"] / 60),
            "artists":    len(a["artists"]),
            "tracks":     len(a["tracks"]),
            "topArtists": [{"artist": k, "plays": v} for k, v in top_artists],
            "topTracks":  [{"artist": k[0], "track": k[1], "plays": v} for k, v in top_tracks],
        })

    html = template.replace("{{ share_json }}", script_json(share_data))

    out = output_folder / "share.html"
    out.write_text(html.replace("{{ app_name }}", APP_NAME).replace("{{ api_port }}", str(spotify_api.PORT)), encoding="utf-8")
    return out


# ── Report: playlists (filled in the browser from the Spotify API) ────────────
def generate_playlists_page() -> Path:
    """The page lists the playlists from Spotify; this embeds the listening history per song to rank them."""
    template_path = resource_path("templates/playlists.html")
    try:
        template = template_path.read_text(encoding="utf-8")
    except FileNotFoundError:
        msgbox(f"{APP_NAME} — Error", f"Template not found:\n{template_path}", "error")
        raise SystemExit(1)

    songs: dict = {}   # song key -> [artist, track, seconds, plays, last played (ISO date)]
    dates: dict = {}   # "dd-mm-yyyy" -> ISO date (dates repeat a lot)
    total_seconds = 0
    for entry in data:
        if entry.date not in dates:
            try:
                dates[entry.date] = parse_day(entry.date).date().isoformat()
            except ValueError:
                dates[entry.date] = ""
        day = dates[entry.date]
        sec = entry.seconds_listened
        total_seconds += sec
        song = songs.setdefault(feats.song_key(entry.artist, entry.track), [entry.artist, entry.track, 0, 0, ""])
        song[2] += sec
        if is_play(sec):
            song[3] += 1
        if day > song[4]:
            song[4] = day

    history = {
        "songs": songs,
        "totalSeconds": total_seconds,
        "since": min((d for d in dates.values() if d), default=""),
    }
    html = (
        template
        .replace("{{ history_json }}", script_json(history, separators=(",", ":")))
        .replace("{{ forgotten_days }}", str(_settings["forgotten_days"]))
        .replace("{{ forgotten_min_plays }}", str(_settings["forgotten_min_plays"]))
        .replace("{{ api_port }}", str(spotify_api.PORT))
    )
    out = output_folder / "playlists.html"
    out.write_text(html.replace("{{ app_name }}", APP_NAME).replace("{{ api_port }}", str(spotify_api.PORT)), encoding="utf-8")
    return out


# ── Entry point ───────────────────────────────────────────────────────────────
def generate_stats(notify=True, open_browser=True, quiet=False, revision=None):
    output_folder.mkdir(parents=True, exist_ok=True)

    if not load_data(quiet=quiet):
        return False

    for name in ("logo.png", "spotify.js", "spotify.css"):
        shutil.copyfile(resource_path(f"templates/{name}"), output_folder / name)

    overview_path, overview_data = generate_overview()
    generate_tracks_report()
    generate_top_artists()
    generate_stats_page(overview_data)
    generate_share_page()
    generate_playlists_page()

    if notify:
        msgbox(
            f"{APP_NAME} — Report generated",
            f"Report created successfully!\n\n{overview_path}\n\nOpening in browser…",
            "info",
        )
    if revision is not None:
        # Publish a revision in each page for the lightweight live-update check.
        for path in output_folder.glob('*.html'):
            tmp = path.with_suffix('.tmp')
            with path.open('r',encoding='utf-8') as source, tmp.open('w',encoding='utf-8') as target:
                # The head is small; stream the potentially large report body.
                for line in source:
                    if '</head>' in line:
                        target.write(line.replace('</head>', f'<meta name="spotracker-revision" content="{revision}"></head>', 1))
                        shutil.copyfileobj(source,target,65536)
                        break
                    target.write(line)
            os.replace(tmp, path)
    if open_browser:
        pu.open_in_browser(overview_path)
    return True


if __name__ == "__main__":
    generate_stats()
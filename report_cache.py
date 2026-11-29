"""A single on-demand report cache. No permanent history objects in the tracker."""
import hashlib
import json
import os
import subprocess
import threading
import time
from datetime import date
from pathlib import Path
import platform_utils as pu
from version import VERSION

PAGES = ("overview.html", "tracks-by-artist.html", "top-artists.html", "stats.html", "share.html", "playlists.html")
ASSETS = ("logo.png", "spotify.js", "spotify.css")
_guard = threading.Lock()
_worker = None
_last_attempt = 0.0

def root():
    return pu.get_data_dir() / "reports"

def fingerprint():
    base = pu.get_data_dir()
    def stamp(path):
        try:
            s = path.stat()
            return (s.st_mtime_ns, s.st_size)
        except FileNotFoundError:
            return None
    # Include local day for rolling periods and package version for template changes.
    # Source-only tracking switches should not invalidate listening statistics.
    import settings
    report_options = settings.load()
    report_keys = ("min_listen_seconds","low_perc_threshold","high_perc_threshold","recent_days","forgotten_days","forgotten_min_plays")
    parts = [VERSION, date.today().isoformat(), stamp(base / "music-list.csv"), [report_options[k] for k in report_keys]]
    return hashlib.sha256(json.dumps(parts).encode()).hexdigest()[:24]

def revision():
    try:
        return (root() / ".revision").read_text().strip()
    except OSError:
        return ""

def build():
    """Serialize report builds across service/CLI processes; publish only complete output."""
    base = pu.get_data_dir()
    with pu.FileLock(base / "reports-build.lock"):
        target = fingerprint()
        if revision() == target and all((root()/name).is_file() for name in PAGES + ASSETS):
            return True
        import get_stats
        import tempfile
        root().mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix=".build-", dir=root()) as tmp:
            old = get_stats.output_folder
            get_stats.output_folder = Path(tmp)
            try:
                if not get_stats.generate_stats(notify=False, open_browser=False, quiet=True, revision=target):
                    return False
                for name in PAGES + ASSETS:
                    if not (Path(tmp)/name).is_file():
                        raise RuntimeError("Missing report: "+name)
                for name in PAGES + ASSETS:
                    os.replace(Path(tmp)/name, root()/name)
                marker = Path(tmp)/".revision"
                marker.write_text(target)
                os.replace(marker, root()/".revision")
            finally:
                get_stats.output_folder = old
        return True

def refresh():
    """Coalesce visible browser tabs; at most one worker and one retry per minute."""
    global _worker, _last_attempt
    with _guard:
        if _worker is not None and _worker.poll() is None:
            return True
        if revision() == fingerprint() and all((root()/name).is_file() for name in PAGES + ASSETS):
            return False
        if _last_attempt and time.monotonic()-_last_attempt < 60:
            return False
        _last_attempt = time.monotonic()
        _worker = subprocess.Popen(pu.get_launch_command("--build-reports"), stdin=subprocess.DEVNULL)
        return True

def status():
    busy = refresh()
    return {"revision": revision(), "building": busy}

def open_dashboard():
    import spotify_api
    pu.open_in_browser_url(f"http://127.0.0.1:{spotify_api.PORT}/overview.html")

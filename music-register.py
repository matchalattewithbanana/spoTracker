import os
import subprocess
import sys
import threading
import time

import platform_utils as pu
import settings
import tracker
import live_status
from version import VERSION, APP_NAME


save_dir = pu.get_data_dir()

musicListFile = save_dir / "music-list.csv"
backupDir = save_dir / "backups"
csvLock = pu.FileLock(save_dir / "music-list.lock")  # serializes writes between the tracker and Clear Data (another process)
instanceLock = pu.FileLock(save_dir / "spotracker.lock")
timeSleep = 1


def saveMusic(artist, music, secondsListen, date, hour):
    if not tracker.save_music(musicListFile, csvLock, artist, music, secondsListen, date, hour, merge=False):
        return
    live_status.saved(artist, music, secondsListen, _tracker.source)
    print(f'Saved: {artist} — {music} ({secondsListen}s, {_tracker.source})', flush=True)
    if sys.platform.startswith('linux') and _tracker.source == 'native':
        try:
            import tempo_sync
            tempo_sync.enqueue(save_dir, artist, music, secondsListen, date, hour)
        except Exception as exc:
            print(f'Tempo queue unavailable: {type(exc).__name__}', flush=True)


# ── Actions launched from the tray ───────────────────────────────────────────
def launch_self(flag, what):
    """Run this app again with a flag (--generate-report, --clear-data) as a separate process."""
    try:
        subprocess.Popen(pu.get_launch_command(flag, script=__file__), **pu.background_popen_kwargs())
    except Exception as e:
        pu.show_message(APP_NAME, f"Failed to {what}:\n{e}", "error")


def generate_report(_=None):
    """Launch the stats report generator as a subprocess."""
    launch_self("--generate-report", "generate report")


def open_report(_=None):
    """Open the existing report in the browser, or generate it first if missing."""
    report = save_dir / "reports" / "overview.html"
    if report.exists():
        pu.open_in_browser(report)
    else:
        generate_report()


def open_clear_data(_=None):
    """Open the Clear Data window in its own process so the tray stays responsive."""
    launch_self("--clear-data", "open Clear Data")


def open_settings(_=None):
    """Open the Settings window in its own process so the tray stays responsive."""
    launch_self("--settings", "open Settings")


_tracker = tracker.Tracker(saveMusic)


def quit_app(icon):
    """Save the song being played, stop the tray icon and exit."""
    _tracker.stop(time.monotonic())
    icon.stop()
    os._exit(0)


_update_available = False
_tray_icon = None

def check_for_updates():
    """Check GitHub releases for a newer version and set the update flag."""
    global _update_available
    import json
    from urllib.request import urlopen, Request
    from urllib.error import URLError

    REPO = "matchalattewithbanana/spoTracker"
    API_URL = f"https://api.github.com/repos/{REPO}/releases/latest"

    try:
        req = Request(API_URL, headers={"Accept": "application/vnd.github.v3+json"})
        with urlopen(req, timeout=10) as resp:
            data = json.loads(resp.read().decode())

        latest_tag = data.get("tag_name", "")
        latest_version = latest_tag.lstrip("v")

        if not latest_version or latest_version == VERSION:
            return

        def parse_ver(v):
            try:
                return tuple(int(x) for x in v.split("."))
            except ValueError:
                return (0,)

        if parse_ver(latest_version) > parse_ver(VERSION):
            _update_available = True
            if _tray_icon:
                _tray_icon.update_menu()
            download_url = "https://www.spotracker.eu"
            msg = (
                f"New version available: v{latest_version}\n"
                f"Current version: v{VERSION}\n\n"
                f"Download at:\n{download_url}"
            )
            pu.show_message(f"{APP_NAME} - Update", msg, "info")
    except (URLError, OSError, json.JSONDecodeError, KeyError):
        pass


# ── Tracking loop (runs in background thread) ────────────────────────────────
_tracking_enabled = True


def is_tracking_enabled(_=None):
    return _tracking_enabled


TOOLTIP_MAX = 127  # Windows limits tray tooltips to 128 characters


def tray_status(enabled, state, error=False):
    """Tooltip text for the tray icon: what is being tracked right now."""
    if not enabled:
        text = "Tracking paused"
    elif error:
        text = "Can't read Spotify"
    elif state is None:
        text = "Spotify is not open"
    elif not state.playing or not state.title:
        text = "Spotify paused"
    else:
        text = f"{state.artist} – {state.title}" if state.artist else f"{state.title}"
    full = f"{APP_NAME}\n{text}"
    return full if len(full) <= TOOLTIP_MAX else full[:TOOLTIP_MAX - 1] + "…"


def set_tray_status(text):
    """Update the tray tooltip, only when it changed (the loop calls this every second)."""
    if _tray_icon is not None and _tray_icon.title != text:
        _tray_icon.title = text


def initial_tracking_state():
    """Tracking starts on, unless "remember tracking state" is set and it was off when the app closed."""
    s = settings.load()
    return s["tracking_enabled"] or not s["remember_tracking_state"]


def toggle_tracking(icon=None, _=None):
    """Turn tracking on/off from the tray. The loop saves the current song on its next tick."""
    global _tracking_enabled
    _tracking_enabled = not _tracking_enabled
    try:
        settings.update(tracking_enabled=_tracking_enabled)  # always saved; only used if remembering is on
    except OSError:
        pass
    if icon is not None:
        icon.icon = create_tray_icon(grey=not _tracking_enabled)
        if not _tracking_enabled:
            icon.title = tray_status(False, None)
        icon.update_menu()


_missing_since = None


def tracking_tick(now):
    """One iteration of the tracking loop."""
    global _missing_since
    if not _tracking_enabled:
        live_status.publish(None, 0, "disabled")
        # Save what was playing up to the moment tracking was turned off, then stay idle
        _tracker.stop(now)
        set_tray_status(tray_status(False, None))
        return
    error = False
    try:
        state = pu.get_now_playing()
    except Exception:
        state, error = None, True
    # A transient D-Bus dropout pauses the clock instead of splitting a play.
    if sys.platform.startswith("linux") and state is None and _tracker.music_start is not None:
        if _missing_since is None:
            _missing_since = now
        if now - _missing_since < 8:
            _tracker.update(pu.PAUSED, now)
            live_status.publish(None, _tracker._listened(now), "reconnecting")
            return
    else:
        _missing_since = None
    set_tray_status(tray_status(True, state, error))
    if _tracker.update(state, now):
        print("Artist: " + _tracker.artist)
        print("Music: " + _tracker.music)
        print(f"Source: {state.player or state.source}", flush=True)
        print("-" * 40)
    live_status.publish(state, _tracker._listened(now) if _tracker.music_start is not None else 0, "error" if error else "playing" if state and state.playing else "paused" if state else "idle")


def tracking_loop():
    while True:
        tracking_tick(time.monotonic())
        time.sleep(timeSleep)


# ── System Tray Icon ─────────────────────────────────────────────────────────
def create_tray_icon(grey=False):
    """Load the SpoTracker logo (assets/icon.ico, bundled by PyInstaller) for the system tray.

    grey=True returns a faded greyscale version, shown while tracking is paused.
    """
    from PIL import Image

    img = Image.open(pu.app_icon_path())
    img.size = (64, 64)  # pick the 64px frame of the .ico
    img = img.convert("RGBA")
    if grey:
        lum = img.convert("L")
        alpha = img.getchannel("A").point(lambda v: v * 6 // 10)
        img = Image.merge("RGBA", (lum, lum, lum, alpha))
    return img


def run_tray():
    """Set up and run the system tray icon with menu."""
    import pystray

    icon_image = create_tray_icon()

    menu = pystray.Menu(
        pystray.MenuItem("Open Report", open_report, default=True),
        pystray.MenuItem("Generate New Report", generate_report),
        pystray.MenuItem("Clear Data…", open_clear_data),
        pystray.MenuItem("Settings", open_settings),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem("Tracking", toggle_tracking, checked=is_tracking_enabled),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem("Update", lambda _: pu.open_in_browser_url("https://www.spotracker.eu/"), visible=lambda _: _update_available),
        pystray.MenuItem("Exit", quit_app),
    )

    global _tray_icon, _tracking_enabled
    _tracking_enabled = initial_tracking_state()
    if not _tracking_enabled:
        icon_image = create_tray_icon(grey=True)
    icon = pystray.Icon("SpoTracker", icon_image, tray_status(_tracking_enabled, None), menu)
    _tray_icon = icon

    # Start the tracking loop in a daemon thread
    tracker_thread = threading.Thread(target=tracking_loop, daemon=True)
    tracker_thread.start()

    # Local API the reports use for the Spotify login and artist pages
    import spotify_api
    if not spotify_api.start_server():
        print(f"Spotify API port {spotify_api.PORT} is busy; Spotify features in the reports are off.")

    # Check for updates in a background thread (non-blocking)
    if settings.load()["check_for_updates"]:
        threading.Thread(target=check_for_updates, daemon=True).start()

    # Run the tray icon on the main thread (blocks until icon.stop())
    icon.run()


def self_test():
    """Import everything the frozen build needs on this OS and query Spotify once (used by smoke_test.py)."""
    import pystray  # loads the platform tray backend
    import tkinter
    import get_stats
    import clear_data
    import settings_window
    import spotify_import
    print("tray backend:", pystray.Icon.__module__)
    print("tray icon:", create_tray_icon().size)  # fails if assets/icon.ico was not bundled
    print("now playing:", pu.get_now_playing())
    return 0


# ── Entry point ──────────────────────────────────────────────────────────────
if __name__ == "__main__":
    if "--tempo-pair" in sys.argv:
        import tempo_sync
        import argparse
        parser = argparse.ArgumentParser(prog="spotracker pair")
        parser.add_argument("--tempo-pair", action="store_true", help=argparse.SUPPRESS)
        parser.add_argument("--ip", help="Desktop LAN IPv4 address")
        parser.add_argument("--port", type=int, default=None, help="Desktop callback port (default: first free port starting at 8766)")
        parser.add_argument("--gui", action="store_true", help="Open automatic QR pairing")
        parser.add_argument("--callback", action="store_true", help="Legacy desktop callback pairing (requires compatible receiver)")
        parser.add_argument("--manual", action="store_true", help="Pair using Tempo manual entry instead of a QR")
        parser.add_argument("--direct", action="store_true", help="Connect directly to phone; no desktop callback")
        parser.add_argument("--phone", help="Phone IPv4 address for direct mode")
        args = parser.parse_args()
        try:
            if args.direct:
                if args.gui or args.manual or args.ip or args.port is not None:
                    raise ValueError("--direct only accepts optional --phone ADDRESS")
                connection = tempo_sync.pair_direct(save_dir,phone_ip=args.phone)
            elif args.callback or args.manual or args.ip or args.port is not None:
                connection = tempo_sync.pair(save_dir, ip=args.ip, port=args.port, gui=args.gui, manual=args.manual)
            else:
                connection = tempo_sync.pair_easy(save_dir,phone_ip=args.phone)
            if args.gui or not (args.direct or args.manual or args.callback or args.ip or args.port is not None):
                pu.show_message("SpoTracker — Tempo", f"Pairing saved. Receiver: {connection}", "info" if connection == "Connected" else "warning")
            if connection != "Connected":
                sys.exit(1)
        except (OSError, ValueError, RuntimeError) as exc:
            print(f"Tempo pairing: {exc}", file=sys.stderr)
            if args.gui or not (args.direct or args.manual or args.callback or args.ip or args.port is not None):
                pu.show_message("SpoTracker — Tempo", str(exc), "error")
            sys.exit(1)
    elif "--tempo-unpair" in sys.argv:
        import tempo_sync
        tempo_sync.unpair(save_dir)
    elif "--tempo-status" in sys.argv:
        import tempo_sync
        print(tempo_sync.status(save_dir))
    elif "--tempo-doctor" in sys.argv:
        import tempo_sync
        print(tempo_sync.diagnostics(save_dir))
    elif "--tempo-sync" in sys.argv:
        import tempo_sync
        try:
            print(tempo_sync.sync_once(save_dir))
        except Exception as exc:
            print(f"Tempo sync deferred: {exc}. Your queue is retained; run spotracker tempo for diagnostics.", file=sys.stderr)
            sys.exit(1)
    elif "--import" in sys.argv:
        import spotify_import
        from pathlib import Path
        index = sys.argv.index("--import")
        if len(sys.argv) <= index + 1:
            sys.exit("Usage: spotracker --import PATH")
        print(spotify_import.import_history(Path(sys.argv[index + 1]), musicListFile, backupDir, csvLock, lambda fraction, msg: print(f"{fraction:.0%} {msg}")))
    elif "--headless" in sys.argv:
        import signal
        import tempo_sync
        if not instanceLock.acquire(blocking=False):
            sys.exit(0)
        _tracking_enabled = initial_tracking_state()
        import spotify_api
        if spotify_api.start_server():
            print(f'Local report API listening on 127.0.0.1:{spotify_api.PORT}', flush=True)
        else:
            print(f'Local report API port {spotify_api.PORT} unavailable; run spotracker doctor.', flush=True)
        stop = threading.Event()
        for sig in (signal.SIGTERM, signal.SIGINT):
            signal.signal(sig, lambda *_: stop.set())
        def sync_loop():
            while not stop.is_set():
                try:
                    tempo_sync.sync_once(save_dir)
                except Exception as exc:
                    print(f"Tempo sync deferred: {type(exc).__name__}", flush=True)
                stop.wait(300)
        threading.Thread(target=sync_loop, daemon=True).start()
        try:
            last = time.monotonic()
            while not stop.is_set():
                now = time.monotonic()
                if now - last > 5:
                    _tracker.stop(last)
                tracking_tick(now)
                last = now
                # Active playback stays responsive; idle polls are less frequent.
                snapshot = live_status.snapshot()
                stop.wait(1 if snapshot['status'] in ('playing','paused','reconnecting') else 3)
        finally:
            _tracker.stop(time.monotonic())
            instanceLock.release()
    elif "--self-test" in sys.argv:
        sys.exit(self_test())
    elif "--build-reports" in sys.argv:
        import report_cache
        sys.exit(0 if report_cache.build() else 1)
    elif "--report" in sys.argv:
        import report_cache
        report_cache.open_dashboard()
    elif "--generate-report" in sys.argv:
        # Called from the tray or a Start Menu shortcut — just generate the report and exit
        if sys.platform.startswith('linux'):
            import report_cache
            report_cache.open_dashboard()
        else:
            import get_stats
            get_stats.generate_stats()
    elif "--settings" in sys.argv:
        import settings_window

        def regenerate():
            if sys.platform.startswith('linux'):
                import report_cache
                report_cache.open_dashboard()
            else:
                import get_stats  # imported here: it reads the settings when imported
                get_stats.generate_stats()
        def import_history(zip_path, progress):
            import spotify_import
            return spotify_import.import_history(zip_path, musicListFile, backupDir, csvLock, progress)
        settings_window.open_dialog(pu.FileLock(save_dir / "settings-window.lock"), regenerate, import_history)
    elif "--clear-data" in sys.argv:
        import clear_data
        clear_data.open_dialog(musicListFile, backupDir, csvLock, pu.FileLock(save_dir / "clear-data.lock"))
    else:
        if not instanceLock.acquire(blocking=False):
            sys.exit(0)  # another tracker is already running
        run_tray()

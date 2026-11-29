"""In-process status snapshot shared by the playback loop and loopback dashboard."""
import threading
import time
_lock = threading.Lock()
_snapshot = {"status":"starting", "artist":"", "title":"", "player":"", "source":"", "listened":0, "updated":0, "last_saved":None}

def publish(state, listened, status):
    with _lock:
        _snapshot.update(status=status, artist=state.artist if state else "", title=state.title if state else "",
                         player=state.player if state else "", source=state.source if state else "",
                         listened=listened, updated=time.time())

def saved(artist,title,seconds,source):
    with _lock:
        _snapshot["last_saved"] = dict(artist=artist,title=title,seconds=seconds,source=source,at=time.time())

def snapshot():
    with _lock:
        return dict(_snapshot)

"""Read Tempo v1-v10 JSON exports without importing Android-only state."""
from datetime import datetime, timezone

def parse_tempo(data):
    from spotify_import import Record, _clean
    tracks = {str(t["id"]): t for t in data.get("tracks", []) if isinstance(t, dict) and "id" in t}
    rows, ignored = [], 0
    for event in data.get("listeningEvents", []):
        try:
            track = tracks[str(event["track_id"])]
            if str(track.get("contentType", "MUSIC")).upper() != "MUSIC":
                raise ValueError("non-music")
            if not track.get("artist") or not track.get("title"):
                raise ValueError("missing track metadata")
            artist, title = _clean(track["artist"]), _clean(track["title"])
            duration = int(event["playDuration"])
            stamp = int(event["timestamp"])
            if not artist or not title or duration <= 0 or stamp <= 0:
                raise ValueError("invalid event")
            start = datetime.fromtimestamp(stamp / 1000, timezone.utc).astimezone().replace(tzinfo=None, microsecond=0)
            rows.append(Record(start, artist, title, max(1, duration // 1000)))
        except (KeyError, TypeError, ValueError, OSError, OverflowError):
            ignored += 1
    return rows, ignored, 1

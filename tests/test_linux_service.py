"""Exercise the real headless entrypoint, not just the API module."""
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import time
from urllib.request import urlopen
import pytest

@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux service")
def test_headless_starts_report_api(tmp_path):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 47815))
    script = Path(__file__).resolve().parents[1] / "music-register.py"
    env = dict(os.environ, SPOTRACKER_DATA_DIR=str(tmp_path), SPOTRACKER_HEADLESS="1")
    process = subprocess.Popen([sys.executable, str(script), "--headless"], env=env)
    try:
        deadline = time.monotonic()+10
        while time.monotonic()<deadline:
            assert process.poll() is None
            try:
                with urlopen("http://127.0.0.1:47815/api/status", timeout=1) as response:
                    assert json.load(response)["authenticated"] is False
                break
            except OSError:
                time.sleep(.1)
        else:
            pytest.fail("Headless tracker did not start its local report API")
        from urllib.error import HTTPError
        while time.monotonic()<deadline:
            try:
                with urlopen('http://127.0.0.1:47815/overview.html', timeout=2) as response:
                    assert b'spotracker-revision' in response.read()
                break
            except HTTPError as exc:
                assert exc.code == 503
                time.sleep(.2)
        else:
            pytest.fail('Local dashboard did not become available')
    finally:
        process.terminate()
        process.wait(timeout=10)


def test_report_cache_build_and_reuse(tmp_path, monkeypatch):
    import report_cache
    import get_stats
    monkeypatch.setenv('SPOTRACKER_DATA_DIR', str(tmp_path))
    monkeypatch.setattr(get_stats, 'csv_file', tmp_path/'music-list.csv')
    (tmp_path/'music-list.csv').write_text('Artist;Song;30;01-01-2024;12:00:00\\n'.replace('\\n','\n'))
    assert report_cache.build()
    first = report_cache.revision()
    path = report_cache.root()/'overview.html'
    stamp = path.stat().st_mtime_ns
    assert first in path.read_text()
    assert report_cache.build()
    assert path.stat().st_mtime_ns == stamp
    (tmp_path/'music-list.csv').write_text('Artist;Song;30;01-01-2024;12:00:00\nArtist;Song;60;01-01-2024;13:00:00\n')
    assert report_cache.build()
    assert report_cache.revision() != first

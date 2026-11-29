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
    finally:
        process.terminate()
        process.wait(timeout=10)

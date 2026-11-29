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

@pytest.fixture
def isolated_api(tmp_path):
    # Never connect to or bind the installed user's tracker port.
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        port = sock.getsockname()[1]
    env = dict(os.environ, SPOTRACKER_DATA_DIR=str(tmp_path), SPOTRACKER_HEADLESS='1',
               SPOTRACKER_API_PORT=str(port), NO_PROXY='127.0.0.1,localhost', no_proxy='127.0.0.1,localhost')
    return f'http://127.0.0.1:{port}', env


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux service")
def test_headless_starts_report_api(tmp_path, isolated_api):
    base, env = isolated_api
    script = Path(__file__).resolve().parents[1] / "music-register.py"
    # Do not read the real desktop session in an installation test.
    fake = tmp_path / "playerctl"
    fake.write_text("#!/bin/sh\nexit 1\n")
    fake.chmod(0o755)
    env["PATH"] = str(tmp_path) + os.pathsep + env["PATH"]
    process = subprocess.Popen([sys.executable, str(script), "--headless"], env=env)
    try:
        deadline = time.monotonic()+10
        while time.monotonic()<deadline:
            assert process.poll() is None
            try:
                with urlopen(base + "/api/status", timeout=1) as response:
                    assert json.load(response)["authenticated"] is False
                break
            except OSError:
                time.sleep(.1)
        else:
            pytest.fail("Headless tracker did not start its local report API")
        from urllib.error import HTTPError
        while time.monotonic()<deadline:
            try:
                with urlopen(base + '/overview.html', timeout=2) as response:
                    html = response.read()
                    assert b'spotracker-revision' in html
                    assert f'window.SPOTRACKER_API_PORT = {base.rsplit(":", 1)[1]}'.encode() in html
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


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux service")
def test_remote_play_is_saved_by_service(tmp_path, isolated_api):
    base, env = isolated_api
    # Run the real daemon against a deterministic local MPRIS command fixture.
    fake = tmp_path / "playerctl"
    sample = tmp_path / "sample"
    fake.write_text('#!/bin/sh\ncat "$SPOTRACKER_SAMPLE"\n')
    fake.chmod(0o755)
    def sample_song(title):
        sample.write_text(f'kdeconnect.mpris_phone\tPlaying\tThe Marias\t{title}\t\t68000000\t236000000\n')
    sample_song('No One Noticed')
    script=Path(__file__).resolve().parents[1]/"music-register.py"
    env.update(SPOTRACKER_SAMPLE=str(sample), PATH=str(tmp_path)+os.pathsep+env["PATH"])
    process=subprocess.Popen([sys.executable,str(script),"--headless"],env=env)
    def wait_for(predicate):
        deadline=time.monotonic()+12
        while time.monotonic()<deadline:
            assert process.poll() is None
            try:
                with urlopen(base + "/api/tracking",timeout=1) as response:
                    value=json.load(response)
                    if predicate(value):
                        return value
            except OSError:
                pass
            time.sleep(.2)
        pytest.fail("Tracker status did not reach expected state")
    try:
        wait_for(lambda s:s["source"]=="remote" and s["listened"]>=2)
        sample_song('Another Song')
        status=wait_for(lambda s:s["title"]=="Another Song" and s["last_saved"] is not None)
        assert status["last_saved"]["title"]=="No One Noticed"
        assert status["last_saved"]["source"]=="remote"
        assert status["last_saved"]["seconds"]>=2
        assert "The Marias;No One Noticed;" in (tmp_path/"music-list.csv").read_text()
        import sqlite3
        with sqlite3.connect(tmp_path/"tempo-sync.sqlite") as conn:
            assert conn.execute("SELECT count(*) FROM queue").fetchone()[0]==0
    finally:
        process.terminate()
        process.wait(timeout=10)


def test_artist_report_stream_preserves_daily_totals(tmp_path, monkeypatch):
    import get_stats as stats
    monkeypatch.setattr(stats,'output_folder',tmp_path)
    monkeypatch.setattr(stats,'data',[stats.TrackEntry('A','<song>',30,'01-01-2024','12:00:00'),stats.TrackEntry('A','<song>',60,'01-01-2024','13:00:00')])
    page=stats.generate_top_artists().read_text()
    payload=page.split('const ARTIST_HISTORY = ',1)[1].split(';\n',1)[0]
    data=json.loads(payload)
    assert data['artists']==['A']
    assert data['rows']==[[738886,0,0,90,2]]
    assert '<song>' not in payload


def test_tracking_switch_does_not_invalidate_report(tmp_path,monkeypatch):
    import settings,report_cache
    monkeypatch.setenv('SPOTRACKER_DATA_DIR',str(tmp_path))
    before=report_cache.fingerprint()
    settings.update(track_kde_connect=False)
    assert report_cache.fingerprint()==before
    settings.update(min_listen_seconds=45)
    assert report_cache.fingerprint()!=before


def test_artist_history_compacts_track_identity_and_guest_counts(tmp_path,monkeypatch):
    import get_stats as stats
    monkeypatch.setattr(stats,'output_folder',tmp_path)
    first=stats.TrackEntry('A','Song',30,'01-01-2024','12:00:00')
    first.feats=('Guest',)
    second=stats.TrackEntry('A','Song',40,'02-01-2024','12:00:00')
    second.feats=('Guest',)
    third=stats.TrackEntry('B','Song',50,'02-01-2024','12:00:00')
    monkeypatch.setattr(stats,'data',[first,second,third])
    page=stats.generate_top_artists().read_text()
    payload=json.loads(page.split('const ARTIST_HISTORY = ',1)[1].split(';\n',1)[0])
    assert payload['artists']==['A','Guest','B']
    assert payload['rows']==[[738886,0,0,30,1,1],[738887,0,0,40,1,1],[738887,2,1,50,1]]


def test_track_report_stream_preserves_replay_gap(tmp_path,monkeypatch):
    import get_stats as stats
    monkeypatch.setattr(stats,'output_folder',tmp_path)
    monkeypatch.setattr(stats,'MIN_LISTEN_SECONDS',20)
    monkeypatch.setattr(stats,'data',[
        stats.TrackEntry('A','Song',30,'01-01-2024','12:00:00'),
        stats.TrackEntry('B','Other',35,'01-01-2024','12:01:00'),
        stats.TrackEntry('A','Song',5,'01-01-2024','12:02:00'),
        stats.TrackEntry('A','Song',60,'02-01-2024','12:00:00'),
    ])
    page=stats.generate_tracks_report().read_text()
    rows=json.loads(page.split('const ALL_TRACKS = ',1)[1].split(';\n',1)[0])
    assert rows[0]['totalPlays']==3 and rows[0]['validPlays']==2
    assert rows[0]['gap']==1 and rows[0]['firstPlayed']=='2024-01-01'
    assert rows[0]['perc']==66.67
    assert rows[1]['gap'] is None

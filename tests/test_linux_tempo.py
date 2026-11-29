from datetime import datetime
import json
import subprocess
import zipfile
import platform_utils as pu
import spotify_import as si
import tempo_sync as ts

def test_mpris_playing(monkeypatch):
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: subprocess.CompletedProcess(a, 0, "Playing\tArtist\tSong\n", ""))
    assert pu._now_playing_linux() == pu.NowPlaying("Artist", "Song", True)

def test_tempo_backup(tmp_path):
    p=tmp_path/"backup.zip"
    payload={"tracks":[{"id":7,"artist":"Artist","title":"Song","contentType":"MUSIC"}],"listeningEvents":[{"track_id":7,"timestamp":1700000000000,"playDuration":42000}]}
    with zipfile.ZipFile(p,"w") as z:
        z.writestr("data.json",json.dumps(payload))
    rows,ignored,count=si.read_history(p)
    assert (len(rows),ignored,count,rows[0].seconds)==(1,0,1,42)

def test_spotify_json(tmp_path):
    p=tmp_path/"Streaming_History_Audio.json"
    p.write_text(json.dumps([{"ts":"2024-01-01T00:00:00Z","ms_played":25000,"master_metadata_track_name":"Song","master_metadata_album_artist_name":"Artist"}]))
    assert si.read_history(p)[0][0].seconds==25

def test_tempo_crypto():
    import pytest
    pytest.importorskip("cryptography")
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives.serialization import Encoding,PublicFormat
    a,b=ec.generate_private_key(ec.SECP256R1()),ec.generate_private_key(ec.SECP256R1())
    pub=lambda key:ts.b64(key.public_key().public_bytes(Encoding.X962,PublicFormat.UncompressedPoint))
    token=ts.token_for(a,pub(b))
    assert token==ts.token_for(b,pub(a))
    assert ts.decrypt(ts.encrypt(b'hello',token),token)==b'hello'

def test_queue_unpaired(tmp_path):
    ts.enqueue(tmp_path,"Artist","Track",30,"01-01-2024","12:00:00")
    assert ts.status(tmp_path)=={"paired":False,"queued":0}

def test_queue_skips_short_plays(tmp_path):
    from contextlib import closing
    with closing(ts.db(tmp_path)) as conn, conn:
        conn.execute("INSERT INTO config VALUES ('pairing',?)", (json.dumps({"ip":"192.168.1.2","port":8765,"token":"test","name":"Test"}),))
    ts.enqueue(tmp_path,"Artist","Track",4,"01-01-2024","12:00:00")
    ts.enqueue(tmp_path,"Artist","Track",5,"01-01-2024","12:00:00")
    assert ts.status(tmp_path)=={"paired":True,"queued":1}

from datetime import datetime
import json
import subprocess
import zipfile
import platform_utils as pu
import spotify_import as si
import tempo_sync as ts

def test_mpris_playing(monkeypatch):
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: subprocess.CompletedProcess(a, 0, "spotify\tPlaying\tArtist\tSong\t\t1000000\t200000000\n", ""))
    state=pu._now_playing_linux()
    assert (state.artist,state.title,state.playing,state.source)==("Artist","Song",True,"native")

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


def test_kde_connect_and_source_preference(monkeypatch):
    import settings
    monkeypatch.setattr(settings,"load",lambda:dict(settings.DEFAULTS))
    monkeypatch.setattr(pu,"_source_settings",None)
    monkeypatch.setattr(pu,"_selected_player","")
    remote="kdeconnect.mpris_phone\tPlaying\tThe Marías\tNo One Noticed\t\t68000000\t236000000\n"
    native="spotify\tPaused\tOther\tSong\t\t0\t200000000\n"
    monkeypatch.setattr(subprocess,"run",lambda *a,**kw: subprocess.CompletedProcess(a,0,remote+native,""))
    state=pu._now_playing_linux()
    assert state.source=="remote" and state.position==68
    assert state.title=="No One Noticed"
    monkeypatch.setattr(settings,"load",lambda:dict(settings.DEFAULTS,track_kde_connect=False))
    monkeypatch.setattr(pu,"_source_settings",None)
    assert pu._now_playing_linux().source=="native"

def test_remote_handoff_and_replay():
    import tracker
    records=[]
    t=tracker.Tracker(lambda *args: records.append((t.source,args)))
    native=pu.NowPlaying("A","T",True,"spotify","native",10,30)
    remote=pu.NowPlaying("A","T",True,"kdeconnect.mpris_phone","remote",20,30)
    assert t.update(native,100)
    assert not t.update(remote,110)
    assert t.source=="remote"
    t.update(remote._replace(position=29),119)
    assert t.update(remote._replace(position=1),121)
    assert records[0][0]=="remote"
    assert records[0][1][2]==21


def test_signed_pairing_uses_authenticated_peer():
    import pytest
    import time
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives.serialization import Encoding,PublicFormat
    a,b=ec.generate_private_key(ec.SECP256R1()),ec.generate_private_key(ec.SECP256R1())
    public=lambda k:ts.b64(k.public_key().public_bytes(Encoding.X962,PublicFormat.UncompressedPoint))
    token=ts.token_for(b,public(a))
    body=json.dumps({"phone_pub_key":public(b),"phone_ip":"10.8.0.2","phone_port":8765,"device_name":"Phone"}).encode()
    headers=ts.signed_headers(token,body)
    result=ts.callback_pairing(a,headers,body,"192.168.1.5")
    assert result["ip"]=="192.168.1.5" and result["token"]==token
    with pytest.raises(ValueError):
        ts.callback_pairing(a,dict(headers,Authorization="Bearer wrong"),body,"192.168.1.5")

def test_unpaired_diagnostics(tmp_path):
    assert "not paired" in ts.diagnostics(tmp_path)


def test_encrypted_http_sync_acknowledgement_and_retry(tmp_path,monkeypatch):
    import pytest
    import threading
    import hmac
    from contextlib import closing
    from http.server import BaseHTTPRequestHandler, HTTPServer
    token = 'a'*64
    rotated = 'b'*64
    mode = {'reply':'bad','calls':0}
    class Receiver(BaseHTTPRequestHandler):
        def log_message(self,*args): pass
        def do_POST(self):
            mode['calls'] += 1
            body=self.rfile.read(int(self.headers['Content-Length']))
            assert hmac.compare_digest(self.headers['X-Tempo-Signature'],ts.signature(token,body,self.headers['X-Tempo-Timestamp'],self.headers['X-Tempo-Nonce']))
            data=json.loads(ts.decrypt(body,token))
            assert data['plays'][0]['listened_ms']==30000
            reply=json.dumps({'ok':True,'accepted':1,'duplicates':0,'next_token':rotated}).encode()
            wire=reply if mode['reply']=='bad' else ts.encrypt(reply,token)
            self.send_response(200)
            self.send_header('X-Tempo-Encrypted','1')
            self.send_header('X-Tempo-Compressed','1')
            self.send_header('Content-Length',str(len(wire)))
            self.end_headers()
            self.wfile.write(wire)
    with HTTPServer(('127.0.0.1',0),Receiver) as server:
        # Only the test uses loopback instead of a private phone LAN address.
        monkeypatch.setattr(ts,'private_ip',lambda value:value)
        thread=threading.Thread(target=server.serve_forever,daemon=True)
        thread.start()
        try:
            with closing(ts.db(tmp_path)) as conn, conn:
                conn.execute("INSERT INTO config VALUES ('pairing',?)",(json.dumps(dict(ip='127.0.0.1',port=server.server_port,token=token,name='Test')),))
            ts.enqueue(tmp_path,'Artist','Song',30,'01-01-2024','12:00:00')
            with pytest.raises(ValueError,match='Invalid encrypted acknowledgement'):
                ts.sync_once(tmp_path)
            assert ts.status(tmp_path)['queued']==1
            assert ts.sync_once(tmp_path)=='Retry cooldown'
            assert mode['calls']==1
            with closing(ts.db(tmp_path)) as conn, conn:
                conn.execute("DELETE FROM config WHERE key='retry_at'")
            mode['reply']='valid'
            assert ts.sync_once(tmp_path)=='Synced 1 plays'
            assert ts.status(tmp_path)['queued']==0
            with closing(ts.db(tmp_path)) as conn:
                assert ts.config(conn)['token']==rotated
        finally:
            server.shutdown()
            thread.join(timeout=5)


def test_manual_pairing_signed_callback():
    import pytest
    token='ab'*32
    body=json.dumps(dict(phone_ip='192.168.1.5',phone_port=8765,device_name='Phone')).encode()
    result=ts.callback_pairing(None,ts.signed_headers(token,body),body,'192.168.1.5',manual_token=token)
    assert result['token']==token and result['port']==8765
    with pytest.raises(ValueError):
        ts.callback_pairing(None,ts.signed_headers('cd'*32,body),body,'192.168.1.5',manual_token=token)


def test_pairing_listener_uses_free_port_and_honors_explicit_port(monkeypatch):
    import pytest
    from http.server import BaseHTTPRequestHandler, HTTPServer
    with HTTPServer(('127.0.0.1',0),BaseHTTPRequestHandler) as occupied:
        port=occupied.server_port
        monkeypatch.setattr(ts,'PAIR_PORT',port)
        with pytest.raises(RuntimeError,match='Cannot listen'):
            ts.pairing_listener('127.0.0.1',port,BaseHTTPRequestHandler)
        with ts.pairing_listener('127.0.0.1',None,BaseHTTPRequestHandler) as free:
            assert port < free.server_port <= port+9

def test_duplicate_pairing_is_rejected(tmp_path):
    import pytest
    with pu.FileLock(tmp_path/'tempo-pair.lock'):
        with pytest.raises(RuntimeError,match='already open'):
            ts.pair(tmp_path)


def test_direct_pairing_verifies_encrypted_phone_ping(tmp_path, monkeypatch):
    import pytest
    from contextlib import closing
    from http.server import BaseHTTPRequestHandler, HTTPServer
    import threading
    token='a'*32
    mode={'encrypted':False}
    class Receiver(BaseHTTPRequestHandler):
        def log_message(self,*args): pass
        def do_GET(self):
            assert self.path=='/api/ping'
            assert self.headers['Authorization']=='Bearer '+token
            payload=json.dumps({'ok':True,'device_name':'Phone'}).encode()
            if mode['encrypted']:
                payload=ts.encrypt(payload,token)
            self.send_response(200)
            if mode['encrypted']:
                self.send_header('X-Tempo-Encrypted','1')
                self.send_header('X-Tempo-Compressed','1')
            self.send_header('Content-Length',str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
    with HTTPServer(('127.0.0.1',0),Receiver) as server:
        monkeypatch.setattr(ts,'private_ip',lambda ip:ip)
        thread=threading.Thread(target=server.serve_forever,daemon=True)
        thread.start()
        try:
            with pytest.raises(RuntimeError):
                ts.connect_direct(tmp_path,'127.0.0.1',token,server.server_port)
            assert not ts.status(tmp_path)['paired']
            mode['encrypted']=True
            assert ts.connect_direct(tmp_path,'127.0.0.1',token,server.server_port)=='Connected'
            with closing(ts.db(tmp_path)) as conn:
                assert ts.config(conn)['token']==token
        finally:
            server.shutdown()
            thread.join(timeout=5)


def test_discovery_proof_does_not_send_token(monkeypatch):
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer
    token='ab'*32
    mode={'valid':True}
    class Receiver(BaseHTTPRequestHandler):
        def log_message(self,*args): pass
        def do_GET(self):
            assert self.path=='/api/pair/probe'
            assert not self.headers.get('Authorization')
            nonce=self.headers['X-Tempo-Probe-Nonce']
            assert self.headers['X-Tempo-Probe-Proof']==ts.discovery_proof(token,'request',nonce)
            reply=json.dumps(dict(ok=True,proof=ts.discovery_proof(token,'response',nonce) if mode['valid'] else 'wrong')).encode()
            self.send_response(200)
            self.send_header('Content-Length',str(len(reply)))
            self.end_headers()
            self.wfile.write(reply)
    with HTTPServer(('127.0.0.1',0),Receiver) as server:
        monkeypatch.setattr(ts,'private_ip',lambda ip:ip)
        worker=threading.Thread(target=server.serve_forever,daemon=True)
        worker.start()
        try:
            assert ts.verify_discovery('127.0.0.1',token,server.server_port)
            mode['valid']=False
            assert not ts.verify_discovery('127.0.0.1',token,server.server_port)
        finally:
            server.shutdown()
            worker.join(timeout=5)

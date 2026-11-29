"""Tempo v3 LAN pairing and encrypted, durable outbound listening queue."""
import base64
import gzip
import hashlib
import hmac
import ipaddress
import json
import os
import socket
import sqlite3
import time
import uuid
from datetime import datetime
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.request import Request, build_opener, HTTPRedirectHandler

def b64(data):
    return base64.urlsafe_b64encode(data).decode().rstrip("=")

def unb64(data):
    return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4))

def signature(token, body, ts, nonce):
    return hmac.new(token.encode(), body + b"\n" + str(ts).encode() + b"\n" + nonce.encode(), hashlib.sha256).hexdigest()

def token_for(private, public):
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives.kdf.hkdf import HKDF
    from cryptography.hazmat.primitives import hashes
    key = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), unb64(public))
    secret = private.exchange(ec.ECDH(), key)
    return HKDF(algorithm=hashes.SHA256(), length=32, salt=b"tempo-ecdh-salt-v1", info=b"tempo-sync-auth-v3").derive(secret).hex()

def crypt_key(token):
    return hmac.new(b"tempo-body-encrypt-v1", token.encode(), hashlib.sha256).digest()

def encrypt(body, token):
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    iv = os.urandom(12)
    return b64(iv + AESGCM(crypt_key(token)).encrypt(iv, gzip.compress(body), None)).encode()

def decrypt(body, token):
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    raw = unb64(body.decode())
    return gzip.decompress(AESGCM(crypt_key(token)).decrypt(raw[:12], raw[12:], None))

def db(root):
    path = root / "tempo-sync.sqlite"
    from contextlib import closing
    with closing(sqlite3.connect(path, timeout=10)) as conn, conn:
        conn.execute("CREATE TABLE IF NOT EXISTS queue(id TEXT PRIMARY KEY, payload TEXT NOT NULL)")
        conn.execute("CREATE TABLE IF NOT EXISTS config(key TEXT PRIMARY KEY, value TEXT NOT NULL)")
    if os.name == "posix":
        path.chmod(0o600)
    return sqlite3.connect(path, timeout=10)

def config(conn):
    row = conn.execute("SELECT value FROM config WHERE key='pairing'").fetchone()
    return json.loads(row[0]) if row else None

def enqueue(root, artist, title, seconds, date, hour):
    # Tempo ignores <5s observed plays, so they stay local and never block a batch.
    if seconds < 5:
        return
    from contextlib import closing
    with closing(db(root)) as conn, conn:
        if not config(conn):
            return
        event_id = str(uuid.uuid4())
        stamp = int(datetime.strptime(date + " " + hour, "%d-%m-%Y %H:%M:%S").timestamp()*1000)
        payload = dict(title=title, artist=artist, album="", timestamp_utc=stamp, duration_ms=0, listened_ms=seconds*1000, source_app="com.spotify.music", skipped=seconds<20, replay_count=0, is_muted=False, completion_percentage=0, pause_count=0, seek_count=0, session_id=event_id, site="spotify", content_type="MUSIC", volume_level=1.0, anomalies=[], total_pause_duration_ms=0, position_updates_count=0)
        conn.execute("INSERT INTO queue VALUES (?,?)", (event_id, json.dumps(payload)))

def private_ip(value):
    ip = ipaddress.IPv4Address(value)
    if not any(ip in net for net in map(ipaddress.IPv4Network, ("10.0.0.0/8","172.16.0.0/12","192.168.0.0/16"))):
        raise ValueError("Use a private LAN IPv4 address")
    return str(ip)

def pair(root):
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
    from contextlib import closing
    import qrcode
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.connect(("192.168.0.1", 9))
        default = sock.getsockname()[0]
    ip = private_ip(input(f"Desktop LAN IP [{default}]: ").strip() or default)
    private = ec.generate_private_key(ec.SECP256R1())
    public = b64(private.public_key().public_bytes(Encoding.X962, PublicFormat.UncompressedPoint))
    result = {}
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_): pass
        def do_POST(self):
            try:
                if self.path != "/api/pair/confirm" or result:
                    raise ValueError("unexpected callback")
                length = int(self.headers.get("Content-Length", "0"))
                if not 0 < length <= 8192:
                    raise ValueError("invalid size")
                self.connection.settimeout(5)
                body = self.rfile.read(length)
                data = json.loads(body)
                token = token_for(private, data["phone_pub_key"])
                ts, nonce = self.headers["X-Tempo-Timestamp"], self.headers["X-Tempo-Nonce"]
                if abs(time.time() - int(ts)) > 120 or not hmac.compare_digest(self.headers.get("Authorization",""), "Bearer "+token) or not hmac.compare_digest(self.headers.get("X-Tempo-Signature",""), signature(token, body, ts, nonce)):
                    raise ValueError("invalid signature")
                address = private_ip(data["phone_ip"])
                port = int(data["phone_port"])
                if address != self.client_address[0] or not 1 <= port <= 65535:
                    raise ValueError("unexpected phone endpoint")
                result.update(ip=address, port=port, token=token, name=socket.gethostname())
                self.send_response(200)
                self.end_headers()
            except Exception:
                self.send_response(400)
                self.end_headers()
    with HTTPServer((ip, 0), Handler) as server:
        qr = qrcode.QRCode()
        qr.add_data(json.dumps(dict(ip=ip,port=server.server_port,pub_key=public,device_name=socket.gethostname(),v=3)))
        qr.print_ascii(invert=True)
        print("Scan using Tempo > Desktop Link. Same trusted Wi-Fi. Waiting up to 120 seconds.")
        server.timeout=1
        deadline=time.monotonic()+120
        while not result and time.monotonic()<deadline:
            server.handle_request()
    if not result:
        raise RuntimeError("Pairing timed out")
    import platform_utils as pu
    with pu.FileLock(root / "tempo-sync.lock"), closing(db(root)) as conn, conn:
        conn.execute("INSERT OR REPLACE INTO config VALUES ('pairing',?)",(json.dumps(result),))
        conn.execute("DELETE FROM config WHERE key='retry_at'")
    print("Paired successfully.")

class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs): return None

def sync_once(root):
    from contextlib import closing
    import platform_utils as pu
    with pu.FileLock(root / "tempo-sync.lock"), closing(db(root)) as conn:
        p = config(conn)
        if not p: return "Not paired"
        cooldown = conn.execute("SELECT value FROM config WHERE key='retry_at'").fetchone()
        if cooldown and float(cooldown[0]) > time.time(): return "Retry cooldown"
        rows = conn.execute("SELECT id,payload FROM queue ORDER BY rowid LIMIT 50").fetchall()
        if not rows: return "Queue empty"
        token = p["token"]
        body = encrypt(json.dumps(dict(auth_token=token,device_name=p["name"],plays=[json.loads(r[1]) for r in rows])).encode(),token)
        ts,nonce = int(time.time()),str(uuid.uuid4())
        headers = {"Authorization":"Bearer "+token,"X-Tempo-Signature":signature(token,body,ts,nonce),"X-Tempo-Timestamp":str(ts),"X-Tempo-Nonce":nonce,"X-Tempo-Encrypted":"1","X-Tempo-Compressed":"1","Content-Type":"application/json"}
        request = Request(f"http://{private_ip(p['ip'])}:{int(p['port'])}/api/plays",data=body,headers=headers)
        try:
            with build_opener(NoRedirect()).open(request,timeout=12) as resp:
                raw = resp.read(1024*1024)
                if resp.headers.get("X-Tempo-Encrypted") != "1":
                    raise ValueError("Expected encrypted acknowledgement")
                raw=decrypt(raw,token)
                reply=json.loads(raw)
            if reply.get("ok") is not True or int(reply.get("accepted",0))+int(reply.get("duplicates",0)) != len(rows):
                raise ValueError("Incomplete acknowledgement; retained queue")
            with conn:
                if reply.get("next_token"):
                    p["token"]=reply["next_token"]
                    conn.execute("UPDATE config SET value=? WHERE key='pairing'",(json.dumps(p),))
                conn.executemany("DELETE FROM queue WHERE id=?",[(r[0],) for r in rows])
            return f"Synced {len(rows)} plays"
        except Exception as exc:
            delay=300
            if getattr(exc,"code",None)==429:
                try: delay=max(delay,int(exc.headers.get("Retry-After","300")))
                except (ValueError,TypeError): pass
            with conn: conn.execute("INSERT OR REPLACE INTO config VALUES ('retry_at',?)",(str(time.time()+delay),))
            raise

def unpair(root):
    from contextlib import closing
    import platform_utils as pu
    with pu.FileLock(root / "tempo-sync.lock"), closing(db(root)) as conn, conn:
        conn.execute("DELETE FROM config")
        conn.execute("DELETE FROM queue")

def status(root):
    from contextlib import closing
    with closing(db(root)) as conn:
        return {"paired":bool(config(conn)), "queued":conn.execute("SELECT count(*) FROM queue").fetchone()[0]}

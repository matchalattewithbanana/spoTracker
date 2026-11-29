"""Tempo v3 LAN pairing and encrypted, durable outbound listening queue."""
import base64
import errno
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

def decrypt(body, token, compressed=True):
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    from io import BytesIO
    raw = unb64(body.decode())
    plaintext = AESGCM(crypt_key(token)).decrypt(raw[:12], raw[12:], None)
    if compressed:
        with gzip.GzipFile(fileobj=BytesIO(plaintext)) as stream:
            plaintext = stream.read(1024*1024 + 1)
    if len(plaintext) > 1024*1024:
        raise ValueError("Tempo acknowledgement too large")
    return plaintext

def db(root):
    path = root / "tempo-sync.sqlite"
    # Create privately before sqlite opens it, and avoid a second connection.
    if os.name == "posix":
        fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
        os.close(fd)
        path.chmod(0o600)
    conn = sqlite3.connect(path, timeout=10)
    try:
        with conn:
            conn.execute("CREATE TABLE IF NOT EXISTS queue(id TEXT PRIMARY KEY, payload TEXT NOT NULL)")
            conn.execute("CREATE TABLE IF NOT EXISTS config(key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        return conn
    except Exception:
        conn.close()
        raise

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

PAIR_PORT = 8766

def lan_addresses():
    """Prefer usable physical LAN interfaces over VPN/container addresses."""
    import psutil
    stats = psutil.net_if_stats()
    found = []
    for name, addresses in psutil.net_if_addrs().items():
        if name not in stats or not stats[name].isup:
            continue
        for address in addresses:
            if address.family != socket.AF_INET:
                continue
            try:
                ip = private_ip(address.address)
            except ValueError:
                continue
            priority = 0 if name.startswith(('wl','en','eth')) else 1
            if name.startswith(('tun','tap','wg','docker','br-','virbr','veth','tailscale')):
                priority = 2
            found.append((priority,name,ip))
    return [(name, ip) for _,name,ip in sorted(set(found))]

def signed_headers(token, body=b'{}'):
    ts, nonce = int(time.time()), str(uuid.uuid4())
    return {"Authorization":"Bearer "+token,"X-Tempo-Signature":signature(token,body,ts,nonce),
            "X-Tempo-Timestamp":str(ts),"X-Tempo-Nonce":nonce}

def ping(pairing):
    """Check the authenticated phone receiver, even when there is nothing to sync."""
    from urllib.error import HTTPError, URLError
    try:
        request = Request(f"http://{private_ip(pairing['ip'])}:{int(pairing['port'])}/api/ping",
                          headers=signed_headers(pairing['token']))
        with local_opener().open(request, timeout=4) as response:
            result = json.load(response)
        if result.get("ok") is not True:
            return "Phone returned an invalid ping"
        return "Connected"
    except HTTPError as exc:
        if exc.code in (401,403):
            return "Pairing rejected — another desktop or extension may have replaced it"
        if exc.code == 503:
            return "Phone receiver unavailable (check battery and Tempo Desktop Link)"
        return f"Phone returned HTTP {exc.code}"
    except (URLError, OSError, ValueError):
        return "Phone unreachable — check Wi-Fi, receiver, firewall or changed IP"

def callback_pairing(private, headers, body, peer, manual_token=None):
    """Validate the existing Tempo v3 callback and use the authenticated LAN peer."""
    data = json.loads(body)
    token = manual_token if manual_token is not None else token_for(private, data["phone_pub_key"])
    ts, nonce = headers["X-Tempo-Timestamp"], headers["X-Tempo-Nonce"]
    if abs(time.time() - int(ts)) > 120 or not nonce or not hmac.compare_digest(headers.get("Authorization",""), "Bearer "+token) or not hmac.compare_digest(headers.get("X-Tempo-Signature",""), signature(token,body,ts,nonce)):
        raise ValueError("Invalid pairing signature or device clocks differ")
    # Android may report a different interface (VPN/hotspot). The actual
    # authenticated callback peer is the reachable address to verify.
    address = private_ip(peer)
    port = int(data["phone_port"])
    if not 1 <= port <= 65535:
        raise ValueError("Invalid phone port")
    return dict(ip=address,port=port,token=token,name=socket.gethostname(),phone_name=str(data.get("device_name","Tempo"))[:120])

def connect_direct(root, phone_ip, token, port=8765):
    """Enroll using the token entered into Tempo, without a desktop listener.
    Require a cryptographically verified response before replacing a saved pairing.
    """
    from contextlib import closing
    import platform_utils as pu
    phone_ip = private_ip(phone_ip)
    if not 1 <= int(port) <= 65535 or not 16 <= len(token) <= 128:
        raise ValueError("Invalid phone receiver port or token length")
    headers = signed_headers(token)
    headers["X-Tempo-Encrypted"] = "1"
    request = Request(f"http://{phone_ip}:{port}/api/ping", headers=headers)
    try:
        with local_opener().open(request, timeout=5) as response:
            raw = response.read(1024*1024+1)
            if len(raw) > 1024*1024 or response.headers.get("X-Tempo-Encrypted") != "1":
                raise ValueError("Phone did not return authenticated encrypted data")
            reply = json.loads(decrypt(raw, token, compressed=response.headers.get("X-Tempo-Compressed") == "1"))
        if reply.get("ok") is not True:
            raise ValueError("Phone did not acknowledge connection")
    except Exception as exc:
        raise RuntimeError(f"Direct connection failed ({type(exc).__name__}). Ensure Tempo is Listening on the phone address, the token matches, and both devices are on the same reachable network.") from exc
    pairing = dict(ip=phone_ip,port=int(port),token=token,name=socket.gethostname(),phone_name=str(reply.get("device_name","Tempo"))[:120])
    with pu.FileLock(root / "tempo-sync.lock"), closing(db(root)) as conn, conn:
        conn.execute("INSERT OR REPLACE INTO config VALUES ('pairing',?)",(json.dumps(pairing),))
        conn.execute("DELETE FROM config WHERE key IN ('retry_at','last_error')")
    print(f"Connected to {pairing['phone_name']} at {phone_ip}:{port}. No desktop callback required.",flush=True)
    return "Connected"

def pair_direct(root, phone_ip=None):
    import platform_utils as pu
    lock = pu.FileLock(root / "tempo-pair.lock")
    if not lock.acquire(blocking=False):
        raise RuntimeError("Another pairing session is already open.")
    try:
        token = os.urandom(16).hex()
        print("In Tempo 5.2.4 or newer, open Desktop Link → Manual entry → Direct connection (no desktop callback).",flush=True)
        print(f"Enter this private token in Tempo and tap Connect: {token}",flush=True)
        print("Keep the token private. Do not post it in logs or screenshots.",flush=True)
        input("Once Tempo shows Listening, press Enter here (Ctrl+C to cancel): ")
        phone_ip = phone_ip or input("Enter the PHONE IP shown in Tempo (without :8765): ").strip()
        return connect_direct(root,phone_ip,token)
    finally:
        lock.release()

def discovery_proof(token, direction, nonce):
    return hmac.new(token.encode(), f"tempo-discovery-{direction}-v1\n{nonce}".encode(), hashlib.sha256).hexdigest()

def verify_discovery(phone_ip, token, port=8765):
    """Prove possession of the scanned QR secret without sending it over mDNS/HTTP."""
    nonce = os.urandom(16).hex()
    request = Request(f"http://{private_ip(phone_ip)}:{int(port)}/api/pair/probe",
        headers={"X-Tempo-Probe-Nonce":nonce,"X-Tempo-Probe-Proof":discovery_proof(token,"request",nonce)})
    try:
        with local_opener().open(request,timeout=2) as response:
            body=response.read(4097)
        if len(body)>4096:
            return False
        reply=json.loads(body)
        return reply.get("ok") is True and hmac.compare_digest(reply.get("proof",""),discovery_proof(token,"response",nonce))
    except (OSError,ValueError,TypeError):
        return False

def discover_phone(token, stop, manual_addresses, progress, timeout=150):
    from zeroconf import Zeroconf, ServiceBrowser, ServiceListener, IPVersion
    import queue
    service_type="_tempo._tcp.local."
    events=queue.Queue(maxsize=128)
    class Listener(ServiceListener):
        def add_service(self,zc,kind,name):
            try: events.put_nowait(name)
            except queue.Full: pass
        def update_service(self,zc,kind,name): self.add_service(zc,kind,name)
        def remove_service(self,zc,kind,name): pass
    deadline=time.monotonic()+timeout
    candidates=set()
    with Zeroconf(ip_version=IPVersion.V4Only) as zc:
        browser=ServiceBrowser(zc,service_type,Listener())
        try:
            while not stop.is_set() and time.monotonic()<deadline:
                for _ in range(32):
                    try: name=events.get_nowait()
                    except queue.Empty: break
                    info=zc.get_service_info(service_type,name,timeout=600)
                    if info and info.port==8765:
                        for address in info.parsed_addresses(IPVersion.V4Only):
                            try: candidates.add(private_ip(address))
                            except ValueError: pass
                    if stop.is_set(): return None
                while True:
                    try: address=manual_addresses.get_nowait()
                    except queue.Empty: break
                    candidates.add(address)
                if candidates:
                    progress("Checking discovered Tempo receivers…")
                for address in sorted(candidates):
                    if stop.is_set() or time.monotonic()>=deadline: return None
                    if verify_discovery(address,token):
                        return address
                stop.wait(1.5)
        finally:
            browser.cancel()
    return None

def pair_easy(root, phone_ip=None):
    """One scan: a private QR secret, mDNS discovery and authenticated phone connection.
    No desktop HTTP listener, address or port in the QR.
    """
    import platform_utils as pu
    import threading
    import queue
    import tkinter as tk
    from tkinter import ttk
    from PIL import ImageTk
    import qrcode
    lock=pu.FileLock(root/"tempo-pair.lock")
    if not lock.acquire(blocking=False):
        raise RuntimeError("Another pairing window is already open.")
    stop=threading.Event()
    try:
        token=os.urandom(32).hex()
        qr=qrcode.QRCode(box_size=8,border=5)
        qr.add_data(json.dumps(dict(v=1,token=token,device_name=socket.gethostname()[:32]),separators=(',',':')),optimize=0)
        qr.make(fit=True)
        window=tk.Tk()
        window.title("Connect Tempo")
        picture=ImageTk.PhotoImage(qr.make_image().convert("RGB"))
        ttk.Label(window,text="Scan in Tempo 5.2.5+ → Desktop Link",font=("TkDefaultFont",12,"bold")).pack(padx=20,pady=(16,4))
        ttk.Label(window,image=picture).pack(padx=12,pady=4)
        state=tk.StringVar(value="Waiting for your phone. No address or token to type.")
        ttk.Label(window,textvariable=state,wraplength=420,justify="center").pack(padx=16,pady=8)
        manual=queue.Queue()
        if phone_ip: manual.put(private_ip(phone_ip))
        messages=queue.Queue()
        result={}
        def worker():
            try:
                address=discover_phone(token,stop,manual,lambda msg: messages.put(msg))
                if address and not stop.is_set():
                    connect_direct(root,address,token)
                    result["connected"]=True
                elif not stop.is_set():
                    result["error"]="No verified phone found. Keep Tempo open and check that Wi-Fi permits local device discovery. You can retry with only the phone IP."
            except Exception as exc:
                result["error"]=str(exc)
            finally:
                result["done"]=True
        def submit():
            try:
                manual.put(private_ip(address_var.get().strip()))
                state.set("Checking the phone address…")
            except ValueError:
                state.set("Enter the phone IPv4 address shown in Tempo.")
        fallback=ttk.Frame(window)
        fallback.pack(padx=16,pady=(4,12),fill="x")
        ttk.Label(fallback,text="Discovery blocked? Enter only the phone IP:").pack(anchor="w")
        address_var=tk.StringVar(value=phone_ip or "")
        ttk.Entry(fallback,textvariable=address_var,width=22).pack(side="left",padx=(0,6))
        ttk.Button(fallback,text="Find phone",command=submit).pack(side="left")
        thread=threading.Thread(target=worker,daemon=True)
        def close():
            stop.set()
            window.destroy()
        window.protocol("WM_DELETE_WINDOW",close)
        def poll():
            while True:
                try: state.set(messages.get_nowait())
                except queue.Empty: break
            if result.get("done"):
                window.destroy()
            else: window.after(200,poll)
        thread.start()
        window.after(200,poll)
        window.mainloop()
        stop.set()
        thread.join(timeout=4)
        if result.get("connected"): return "Connected"
        raise RuntimeError(result.get("error","Pairing canceled"))
    finally:
        stop.set()
        lock.release()

def pairing_listener(ip, port, handler):
    """Use the preferred port, or a free nearby port when none was requested.
    Explicit port choices are never silently changed.
    """
    candidates = (port,) if port is not None else range(PAIR_PORT, min(65536, PAIR_PORT+10))
    for candidate in candidates:
        if not 0 <= candidate <= 65535:
            raise ValueError("Pairing port must be between 0 and 65535")
        try:
            return HTTPServer((ip, candidate), handler)
        except OSError as exc:
            if exc.errno != errno.EADDRINUSE or port is not None:
                raise RuntimeError(f"Cannot listen on {ip}:{candidate}: {exc}. Check: ss -ltnp 'sport = :{candidate}'") from exc
    raise RuntimeError("All default pairing ports are occupied. Close previous pairing windows or use --port with a free port.")

def pair(root, ip=None, port=None, gui=False, manual=False):
    import platform_utils as pu
    lock = pu.FileLock(root / "tempo-pair.lock")
    if not lock.acquire(blocking=False):
        raise RuntimeError("A SpoTracker pairing session is already open. Close its QR window or press Ctrl+C in its terminal before retrying.")
    try:
        return _pair(root, ip, port, gui, manual)
    finally:
        lock.release()

def _pair(root, ip, port, gui, manual):
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
    from contextlib import closing
    import qrcode
    addresses = lan_addresses()
    if not ip:
        if not addresses:
            raise RuntimeError("No private LAN address found. Connect to Wi-Fi or Ethernet, then run spotracker pair --ip ADDRESS.")
        ip = addresses[0][1]
    ip = private_ip(ip)
    if manual and gui:
        raise ValueError('Use spotracker pair --manual in a private terminal, or --gui for QR pairing.')
    private = None if manual else ec.generate_private_key(ec.SECP256R1())
    manual_token = os.urandom(32).hex() if manual else None
    public = b64(private.public_key().public_bytes(Encoding.X962, PublicFormat.UncompressedPoint)) if private else None
    result = {}
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_): pass
        def do_POST(self):
            try:
                if self.path != "/api/pair/confirm" or result:
                    raise ValueError("Unexpected callback")
                length = int(self.headers.get("Content-Length", "0"))
                if not 0 < length <= 8192:
                    raise ValueError("Invalid callback size")
                self.connection.settimeout(5)
                body = self.rfile.read(length)
                result.update(callback_pairing(private,self.headers,body,self.client_address[0],manual_token=manual_token))
                self.send_response(200)
                self.end_headers()
            except Exception as exc:
                # Never print raw credentials or payload.
                print(f"Pairing callback rejected ({type(exc).__name__}). Check both device clocks and Tempo version.", flush=True)
                self.send_response(400)
                self.end_headers()
    server = pairing_listener(ip, port, Handler)
    port = server.server_port
    if port != PAIR_PORT:
        print(f"Using pairing port {port}. Enter exactly this desktop port in Tempo; the phone receiver remains on 8765.",flush=True)
    with server:
        if not manual:
            # A conventional black-on-white code with an ample quiet zone.
            # Limit the optional display name to keep the payload compact.
            qr = qrcode.QRCode(box_size=9,border=5,error_correction=qrcode.constants.ERROR_CORRECT_M)
            qr.add_data(json.dumps(dict(v=3,pub_key=public,ip=ip,port=server.server_port,device_name=socket.gethostname()[:32]),ensure_ascii=True,separators=(',',':')),optimize=0)
            qr.make(fit=True)
        print("Available LAN addresses: "+", ".join(f"{name}: {address}" for name,address in addresses),flush=True)
        print(f"Pairing on {ip}:{server.server_port} — open Tempo > Desktop Link. Same trusted network, phone battery above 20%.",flush=True)
        print(f"If pairing times out, allow inbound TCP {server.server_port} from your phone on the desktop firewall (do not disable it).",flush=True)
        deadline=time.monotonic()+180
        if gui:
            import tkinter as tk
            from tkinter import ttk
            from PIL import ImageTk
            window=tk.Tk()
            window.title("Connect SpoTracker to Tempo")
            picture=ImageTk.PhotoImage(qr.make_image().convert("RGB"))
            ttk.Label(window,image=picture).pack(padx=16,pady=12)
            ttk.Label(window,text=f"Scan in Tempo → Desktop Link\n{ip}:{server.server_port}\nBoth devices must be on the same network.",justify="center").pack(pady=8)
            server.timeout=0
            def poll():
                server.handle_request()
                if result or time.monotonic()>=deadline:
                    window.destroy()
                else:
                    window.after(100,poll)
            window.after(100,poll)
            window.mainloop()
        else:
            if manual:
                print("Use Manual entry in Tempo Desktop Link and enter these three values.",flush=True)
                print(f"IP: {ip}\nPort: {server.server_port}\nToken: {manual_token}",flush=True)
                print("Keep this token private. It is an authentication credential; do not share it or post a screenshot.",flush=True)
            else:
                qr.print_ascii(invert=True)
                print("If scanning fails, cancel and run spotracker pair --manual or spotracker pair --gui.",flush=True)
            server.timeout=1
            while not result and time.monotonic()<deadline:
                server.handle_request()
    if not result:
        raise RuntimeError(f"No valid callback received at {ip}:{port}. Check the phone's Desktop Link screen, Wi-Fi, VPN routing and inbound firewall. Use --ip to select another address.")
    import platform_utils as pu
    with pu.FileLock(root / "tempo-sync.lock"), closing(db(root)) as conn, conn:
        conn.execute("INSERT OR REPLACE INTO config VALUES ('pairing',?)",(json.dumps(result),))
        conn.execute("DELETE FROM config WHERE key IN ('retry_at','last_error')")
    connection = ping(result)
    print(f"Paired with {result['phone_name']} ({result['ip']}:{result['port']}). Receiver: {connection}",flush=True)
    return connection

class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs): return None

def local_opener():
    # Never send LAN credentials through a configured HTTP proxy.
    from urllib.request import ProxyHandler
    return build_opener(ProxyHandler({}), NoRedirect())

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
            with local_opener().open(request,timeout=12) as resp:
                raw = resp.read(1024*1024 + 1)
                if len(raw) > 1024*1024:
                    raise ValueError("Tempo acknowledgement too large")
                if resp.headers.get("X-Tempo-Encrypted") != "1":
                    raise ValueError("Expected encrypted acknowledgement; update Tempo on your phone")
                try:
                    # Current Tempo sends the compression header; older encrypted
                    # receivers may omit it for small replies.
                    raw=decrypt(raw,token,compressed=resp.headers.get("X-Tempo-Compressed")=="1")
                    if raw.startswith(b"\x1f\x8b"):
                        from io import BytesIO
                        with gzip.GzipFile(fileobj=BytesIO(raw)) as stream:
                            raw=stream.read(1024*1024+1)
                        if len(raw)>1024*1024:
                            raise ValueError("Tempo acknowledgement too large")
                    reply=json.loads(raw)
                except Exception as exc:
                    raise ValueError("Invalid encrypted acknowledgement; update Tempo on your phone") from exc
            if reply.get("ok") is not True or int(reply.get("accepted",0))+int(reply.get("duplicates",0)) != len(rows):
                raise ValueError("Incomplete acknowledgement; retained queue")
            with conn:
                if reply.get("next_token"):
                    p["token"]=reply["next_token"]
                    conn.execute("UPDATE config SET value=? WHERE key='pairing'",(json.dumps(p),))
                conn.executemany("DELETE FROM queue WHERE id=?",[(r[0],) for r in rows])
                conn.execute("DELETE FROM config WHERE key IN ('last_error','retry_at')")
                conn.execute("INSERT OR REPLACE INTO config VALUES ('last_sync',?)",(str(int(time.time())),))
            return f"Synced {len(rows)} plays"
        except Exception as exc:
            delay=300
            if getattr(exc,"code",None)==429:
                try: delay=max(delay,int(exc.headers.get("Retry-After","300")))
                except (ValueError,TypeError): pass
            with conn:
                conn.execute("INSERT OR REPLACE INTO config VALUES ('retry_at',?)",(str(time.time()+delay),))
                detail = f'HTTP {exc.code}' if getattr(exc,'code',None) else str(exc)[:200] if isinstance(exc,ValueError) else type(exc).__name__
                conn.execute("INSERT OR REPLACE INTO config VALUES ('last_error',?)",(detail,))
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


def diagnostics(root):
    from contextlib import closing
    with closing(db(root)) as conn:
        p = config(conn)
        queued = conn.execute("SELECT count(*) FROM queue").fetchone()[0]
        if not p:
            return f"Tempo: not paired ({queued} queued) — run spotracker pair"
        meta = dict(conn.execute("SELECT key,value FROM config WHERE key IN ('last_error','last_sync','retry_at')"))
    lines = [f"Tempo: {p.get('phone_name','Phone')} at {p['ip']}:{p['port']}", f"Receiver: {ping(p)}", f"Queued plays: {queued}"]
    if meta.get('last_sync'):
        lines.append("Last successful sync: "+datetime.fromtimestamp(int(meta['last_sync'])).isoformat(sep=' ',timespec='seconds'))
    if meta.get('last_error'):
        lines.append("Last sync error: "+meta['last_error'])
    if float(meta.get('retry_at',0)) > time.time():
        lines.append("Retry scheduled: "+datetime.fromtimestamp(float(meta['retry_at'])).isoformat(sep=' ',timespec='seconds'))
    return '\n'.join(lines)

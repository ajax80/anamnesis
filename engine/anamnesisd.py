#!/usr/bin/env python3
# anamnesisd: keeps the embedding model loaded so prompt recall can search by
# meaning in milliseconds; loading the model costs ~1.4s, too slow per prompt.
# It does one thing: text in, query embedding out. Ranking, gates and provenance
# stay in the engine. No network listener, no access to memory, one per user.
#
#   anamnesisd.py serve | stop | status
# The client half (query_vec) is what recall imports; it never starts anything.
import os, sys, json, stat, time, struct, socket, fcntl, signal
import embed as E

PROTO = 1
MAX_REQ = 8192                 # one prompt; anything longer is cut, never buffered unbounded
IDLE = float(os.environ.get("ANAMNESIS_DAEMON_IDLE", 3 * 3600))
CLIENT_TIMEOUT = float(os.environ.get("ANAMNESIS_RECALL_SEM_TIMEOUT", 0.25))


fingerprint = E.fingerprint       # a helper under another model config must not answer this one


def _private(d):
    st = os.lstat(d)
    # a dir someone else owns or can enter could hold a planted socket
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o077:
        raise PermissionError(f"{d}: not a private directory owned by uid {os.getuid()}")


def runtime_dir(create=False):
    base = os.environ.get("XDG_RUNTIME_DIR") or f"/tmp/anamnesis-{os.getuid()}"
    d = os.path.join(base, "anamnesis")
    if create:
        os.makedirs(base, mode=0o700, exist_ok=True)
        os.makedirs(d, mode=0o700, exist_ok=True)
    _private(base)      # in /tmp the parent could be pre-made by another user
    _private(d)
    return d


def paths(create=False):
    d = runtime_dir(create)
    return os.path.join(d, "embed.sock"), os.path.join(d, "embed.lock"), os.path.join(d, "embed.pid")


# ---- client -----------------------------------------------------------------

def _ask(req, timeout):
    sock_path = paths()[0]
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(timeout)
    try:
        s.connect(sock_path)
        if _peer_uid(s) != os.getuid():
            raise PermissionError("socket served by another user")   # whoever is listening, not where
        s.sendall(_encode(req) + b"\n")
        buf = b""
        while not buf.endswith(b"\n"):
            chunk = s.recv(65536)
            if not chunk:
                break
            buf += chunk
        return json.loads(buf)
    finally:
        s.close()


def _encode(req):
    # cut the text, never the encoded JSON: a cut mid-string is invalid JSON
    text = req["text"]
    while True:
        b = json.dumps(dict(req, text=text), ensure_ascii=False).encode()
        if len(b) < MAX_REQ:
            return b
        text = text[: len(text) * 3 // 4]


# None on every failure (no backend, helper down or slow, another model):
# the caller then stays keyword-only
def query_vec(text, timeout=CLIENT_TIMEOUT):
    if E.DISABLED:
        return None
    try:
        if E.BACKEND == "fastembed":
            r = _ask({"v": PROTO, "text": text}, timeout)
            if r.get("v") != PROTO or r.get("fp") != fingerprint():
                return None
            return r["vec"]
        return E.embed(text, timeout=timeout)       # ollama is already a resident daemon
    except Exception:
        return None


# ---- server -----------------------------------------------------------------

def _peer_uid(conn):
    pid, uid, gid = struct.unpack("3i", conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED,
                                                        struct.calcsize("3i")))
    return uid


def _handle(conn):
    conn.settimeout(2.0)
    if _peer_uid(conn) != os.getuid():
        return                                      # the dir is private; this is the second lock
    buf = b""
    while not buf.endswith(b"\n") and len(buf) < MAX_REQ:
        chunk = conn.recv(MAX_REQ - len(buf))
        if not chunk:
            break
        buf += chunk
    try:
        req = json.loads(buf)
        if req.get("v") != PROTO or not isinstance(req.get("text"), str):
            raise ValueError("bad request")
        out = {"v": PROTO, "fp": fingerprint(), "vec": E.embed(req["text"][:MAX_REQ])}
    except Exception as e:
        out = {"v": PROTO, "error": type(e).__name__}
    conn.sendall(json.dumps(out).encode() + b"\n")


def _trim():
    # loading leaves ~300 MB of freed heap that glibc keeps for itself
    try:
        import ctypes                               # not at the top: the recall hook imports this file
        ctypes.CDLL(None).malloc_trim(0)
    except (ImportError, AttributeError):
        pass                                        # no libffi, or not glibc


def serve():
    if E.BACKEND != "fastembed":
        sys.exit(f"[anamnesisd] not needed for backend {E.BACKEND!r}")
    sock_path, lock_path, pid_path = paths(create=True)
    lock = open(lock_path, "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return                                      # one per user: another is already serving
    signal.signal(signal.SIGTERM, lambda *a: sys.exit(0))   # run the finally: remove the socket
    E.embed("warm up")                              # load before binding: early clients fall back
    _trim()
    try:
        os.unlink(sock_path)
    except FileNotFoundError:
        pass
    old = os.umask(0o077)
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    srv.bind(sock_path)
    os.umask(old)
    srv.listen(8)
    srv.settimeout(60)
    with open(pid_path, "w") as f:
        f.write(f"{os.getpid()}\n")
    last = time.monotonic()
    try:
        while time.monotonic() - last < IDLE:
            try:
                conn, _ = srv.accept()
            except socket.timeout:
                continue
            last = time.monotonic()
            with conn:
                try:
                    _handle(conn)
                except OSError:
                    pass
    finally:
        for p in (sock_path, pid_path):
            try:
                os.unlink(p)
            except OSError:
                pass


def _pid():
    try:
        with open(paths()[2]) as f:
            pid = int(f.read())
        with open(f"/proc/{pid}/cmdline", "rb") as f:
            # a stale pid file may name a pid since reused by something else
            return pid if b"anamnesisd" in f.read() else None
    except (OSError, ValueError):
        return None


def main(argv):
    cmd = argv[0] if argv else "status"
    if cmd == "serve":
        serve()
    elif cmd == "stop":
        pid = _pid()
        if pid:
            os.kill(pid, 15)
            print(f"[anamnesisd] stopped {pid}")
    elif cmd == "status":
        t = time.perf_counter()
        ok = query_vec("status check", timeout=2.0) is not None
        ms = (time.perf_counter() - t) * 1000
        print(f"[anamnesisd] {'up' if ok else 'down'} backend={E.BACKEND} pid={_pid()}"
              + (f" query={ms:.0f}ms" if ok else ""))
        sys.exit(0 if ok else 1)
    else:
        sys.exit("usage: anamnesisd.py serve|stop|status")


if __name__ == "__main__":
    main(sys.argv[1:])

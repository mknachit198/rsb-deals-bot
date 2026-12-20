"""Accès HTTP JSON avec diagnostic précis. Bibliothèque standard uniquement.

Chaque échec indique sa catégorie, la phase atteinte, la durée, les adresses
essayées, le statut HTTP et le type de contenu. Aucun en-tête, aucune clé et
aucun paramètre d'URL n'apparaît dans les messages.

La propriété ``sent`` dit si la requête a pu atteindre le serveur. Une requête
non envoyée (DNS, connexion, TLS) peut être répétée sans risque.
"""
import errno
import http.client
import json
import socket
import ssl
import time
from urllib.parse import urlsplit


class Failure(Exception):
    """Arrêt contrôlé. Le message est destiné au journal GitHub."""


class NetError(Failure):
    def __init__(self, category, *, phase, status=None, code="", elapsed=0.0,
                 ctype="", detail="", attempts=(), sent=False, server=""):
        self.category = category
        self.phase = phase
        self.status = status
        self.code = code
        self.elapsed = elapsed
        self.ctype = ctype
        self.detail = detail
        self.attempts = list(attempts)
        self.sent = sent
        self.server = server
        super().__init__(self.describe())

    def describe(self):
        parts = []
        if self.status:
            parts.append(f"HTTP {self.status}" + (f" {self.code}" if self.code else ""))
        parts.append(f"[{self.category}]")
        parts.append(f"phase={self.phase}")
        parts.append(f"{self.elapsed:.1f} s")
        if self.ctype:
            parts.append(f"type={self.ctype}")
        if self.server:
            parts.append(f"serveur={self.server}")
        if self.attempts:
            parts.append("adresses=" + ", ".join(f"{ip}:{res}" for ip, res, _ in self.attempts))
        if self.detail:
            parts.append(self.detail)
        return " ".join(parts)


RETRY_STATUS = (429, 502, 503, 504)
_sleep = time.sleep          # remplacé dans les tests
_resolve = socket.getaddrinfo


def _clean(text, n=100):
    text = " ".join(str(text).split())
    return "".join(c for c in text if c.isprintable())[:n]


def resolve(host, port):
    """Adresses IPv4 d'abord : les runners GitHub n'ont en général pas d'IPv6."""
    infos = _resolve(host, port, 0, socket.SOCK_STREAM)
    seen, out = set(), []
    for family, _, _, _, addr in sorted(infos, key=lambda i: i[0] != socket.AF_INET):
        if addr[0] not in seen:
            seen.add(addr[0])
            out.append((family, addr))
    return out


def _connect(host, port, connect_timeout, started):
    try:
        targets = resolve(host, port)
    except socket.gaierror as e:
        raise NetError("dns", phase="dns", elapsed=time.monotonic()-started,
                       detail=_clean(e.strerror or e)) from None
    attempts = []
    for family, addr in targets:
        t0 = time.monotonic()
        sock = None
        try:
            sock = socket.socket(family, socket.SOCK_STREAM)
            sock.settimeout(connect_timeout)
            sock.connect(addr)
            attempts.append((addr[0], "ok", time.monotonic()-t0))
            return sock, attempts
        except socket.timeout:
            attempts.append((addr[0], "timeout", time.monotonic()-t0))
        except ConnectionRefusedError:
            attempts.append((addr[0], "refused", time.monotonic()-t0))
        except OSError as e:
            name = {errno.ENETUNREACH: "net_unreachable",
                    errno.EHOSTUNREACH: "host_unreachable"}.get(e.errno, "oserror")
            attempts.append((addr[0], name, time.monotonic()-t0))
        if sock is not None:
            sock.close()
    results = {r for _, r, _ in attempts}
    category = ("connect_timeout" if "timeout" in results else
                "connect_refused" if results == {"refused"} else "unreachable")
    raise NetError(category, phase="connect", elapsed=time.monotonic()-started,
                   attempts=attempts)


def request_json(url, data=None, headers=None, *, method=None,
                 timeout=(10, 30), limit=6_000_000):
    """Une seule tentative. Retourne (objet JSON, méta). Lève NetError."""
    started = time.monotonic()
    u = urlsplit(url)
    secure = u.scheme == "https"
    if not secure and u.hostname not in ("127.0.0.1", "localhost"):
        raise NetError("config", phase="url", detail="HTTPS obligatoire")
    port = u.port or (443 if secure else 80)
    connect_timeout, read_timeout = timeout
    head = {"Accept": "application/json", "User-Agent": "RSB-Radar/6.0.3",
            "Connection": "close"}
    head.update(headers or {})
    body = None
    if data is not None:
        head["Content-Type"] = "application/json"
        body = json.dumps(data, allow_nan=False).encode()
    sock, attempts = _connect(u.hostname, port, connect_timeout, started)
    meta = dict(ip=attempts[-1][0], attempts=attempts)

    def fail(category, phase, **kw):
        return NetError(category, phase=phase, elapsed=time.monotonic()-started,
                        attempts=attempts, **kw)

    try:
        sock.settimeout(read_timeout)
        if secure:
            try:
                sock = ssl.create_default_context().wrap_socket(sock, server_hostname=u.hostname)
            except ssl.SSLCertVerificationError as e:
                raise fail("tls_certificate", "tls", detail=_clean(e.verify_message or e)) from None
            except (ssl.SSLError, socket.timeout, OSError) as e:
                cat = "tls_timeout" if isinstance(e, socket.timeout) else "tls"
                raise fail(cat, "tls", detail=_clean(e)) from None
        conn = http.client.HTTPConnection(u.hostname, port, timeout=read_timeout)
        conn.sock = sock
        path = (u.path or "/") + ("?" + u.query if u.query else "")
        try:
            conn.request(method or ("POST" if body is not None else "GET"), path, body, head)
            resp = conn.getresponse()
            raw = resp.read(limit + 1)
        except socket.timeout:
            raise fail("read_timeout", "response", sent=True) from None
        except (ConnectionError, http.client.HTTPException, OSError) as e:
            raise fail("reset", "response", sent=True, detail=type(e).__name__) from None
        finally:
            conn.close()
    finally:
        sock.close()
    ctype = (resp.getheader("Content-Type") or "").split(";")[0].strip()
    # Les corps, chemins de redirection et en-têtes libres peuvent contenir des secrets.
    ctype = ctype.lower() if ctype.lower() in ("application/json", "text/html", "text/plain", "application/problem+json") else "autre"
    server = ""
    meta.update(status=resp.status, ctype=ctype, server=server,
                elapsed=time.monotonic()-started)
    if 300 <= resp.status < 400:
        raise fail("redirect", "http", status=resp.status, ctype=ctype, sent=True,
                   detail="redirection non suivie")
    if len(raw) > limit:
        raise fail("too_large", "body", status=resp.status, ctype=ctype, server=server, sent=True)
    try:
        obj = json.loads(raw)
    except ValueError:
        obj = None
    if resp.status >= 400:
        code = obj.get("code") if isinstance(obj, dict) else ""
        allowed = ("rest_forbidden", "rest_no_route", "rest_not_logged_in", "rsb_busy",
                   "rsb_invalid", "rsb_size", "itinerary_not_found", "rest_invalid_json")
        raise fail("http", "http", status=resp.status, code=code if code in allowed else "",
                   ctype=ctype, sent=True)
    if obj is None:
        raise fail("not_json", "body", status=resp.status, ctype=ctype, sent=True,
                   detail="contenu vide" if not raw else "contenu illisible")
    if not isinstance(obj, dict):
        raise fail("bad_shape", "body", status=resp.status, ctype=ctype, server=server, sent=True,
                   detail="JSON " + type(obj).__name__)
    return obj, meta


def fetch_json(url, data=None, headers=None, *, retries=0, unsent_only=True,
               backoff=(5, 15), log=None, **kw):
    """Tentatives limitées. Avec unsent_only, on ne répète que si le serveur
    n'a rien reçu (DNS, connexion, TLS) : aucun risque de double effet."""
    for attempt in range(retries + 1):
        try:
            return request_json(url, data, headers, **kw)
        except NetError as e:
            retryable = not e.sent or (not unsent_only and
                                       (e.status in RETRY_STATUS or e.category in ("read_timeout", "reset")))
            if e.category in ("config", "tls_certificate") or attempt >= retries or not retryable:
                raise
            wait = backoff[min(attempt, len(backoff)-1)]
            if log:
                log(f"  tentative {attempt+1} échouée : {e} — nouvel essai dans {wait} s")
            _sleep(wait)

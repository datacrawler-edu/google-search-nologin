#!/usr/bin/env python3
"""
Búsqueda en Google por HTTP puro usando las cookies obtenidas por el
Micronavegador (WebView2).

Flujo:
    1. Obtiene las cookies de https://www.google.com sin ventana visible:
         - --cookie-file si se indica;
         - API local http://127.0.0.1:8765/cookies si el micronavegador YA está abierto;
         - output/cookies.json u output/cookie_header.txt guardados.
       Si no hay cookies válidas (o Google bloquea las guardadas), arranca el
       micronavegador en MODO HEADLESS (argumento --headless: WebView2 oculto,
       sin ventana) solo para obtener/renovar cookies; se cierra al terminar.
       Con --show-browser se mostraría la ventana; con --no-launch no se arranca.
       Las cookies Set-Cookie que devuelva Google se fusionan y se guardan de
       vuelta en el archivo usado (rotaciones de NID, __Secure-STRP, etc.).
    2. Si hay micronavegador abierto y el perfil aún no tiene cookie DV, se le
       pide una visita de búsqueda real para primar/renovar cookies (DV, NID, SOCS...).
    3. Realiza la búsqueda con requests.get() por HTTP puro:
         - Página 1 (hasta 10 resultados): versión HTML básica
               https://www.google.com/search?q=...&hl=es&gbv=1
         - Páginas 2-10 (o más de 10 resultados): página moderna con udm=25
               https://www.google.com/search?q=...&hl=es&udm=25&start=30
           Google pone el muro "Inicia sesión para continuar" a la búsqueda web
           normal (sin udm / udm=14 / gbv=1) para start>20, pero con udm=25
           sigue devolviendo los resultados orgánicos reales hasta la página 10.
       Se usa la cabecera Cookie y un User-Agent de navegador real.
    4. Parsea los resultados (título, URL, URL visible, snippet).
    5. Resuelve los enlaces /url?q=CAES... o /goto?url=CAES... de Google
       (incluido el interstitial "Verificando tu solicitud") para obtener la
       URL final de cada resultado.

Requisitos:
    pip install requests beautifulsoup4 lxml

Ejemplos:
    python google_http_search.py "rust webview2"
    python google_http_search.py "inteligencia artificial" --json
    python google_http_search.py "openai api" --no-resolve
    python google_http_search.py "python asyncio" --cookie-file output/cookie_header.txt --no-launch
    # Páginas reales 4-10 de Google sin iniciar sesión (udm=25):
    python google_http_search.py "rust webview2" --page 4 --cookie-file output/cookie_header.txt --no-launch --no-resolve
    python google_http_search.py "rust webview2" --limit 100 --cookie-file output/cookie_header.txt --no-launch --no-resolve
"""

from __future__ import annotations

import argparse
import base64
import html as html_lib
import json
import os
import re
import select
import socket
import subprocess
import sys
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import quote_plus, urljoin, urlparse

try:
    import requests
    from bs4 import BeautifulSoup
except ImportError as exc:  # pragma: no cover
    sys.stderr.write(
        "Faltan dependencias. Instálalas con:\n"
        "    pip install requests beautifulsoup4 lxml\n"
        f"Detalle: {exc}\n"
    )
    raise SystemExit(1)

BRIDGE_DEFAULT = "http://127.0.0.1:8765"
GOOGLE_BASE = "https://www.google.com"
# Google puso el muro "Inicia sesión para continuar" a la búsqueda web normal
# (sin udm, udm=14, gbv=1) para start>20. La página moderna con udm=25 sigue
# devolviendo los resultados orgánicos normales (los de "Todo") hasta la
# página 10 (~100 resultados) sin pedir inicio de sesión.
DEEP_UDM = "25"
DEFAULT_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/143.0.0.0 Safari/537.36 Edg/143.0.0.0"
)
ESSENTIAL_COOKIES = ("SOCS", "NID")
SCRIPT_DIR = Path(__file__).resolve().parent
PACKAGE_ROOT = SCRIPT_DIR.parent
IS_PACKAGED = (PACKAGE_ROOT / "navegador").is_dir() or (PACKAGE_ROOT / "cliente").is_dir()
DEFAULT_OUTPUT_DIR = (PACKAGE_ROOT / "output") if IS_PACKAGED else (SCRIPT_DIR / "output")


# --------------------------------------------------------------------------
# Utilidades
# --------------------------------------------------------------------------

def setup_console() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
        except Exception:
            pass


def log(msg: str, quiet: bool = False) -> None:
    if not quiet:
        print(msg, file=sys.stderr, flush=True)


def cookie_map_from_payload(payload: Dict[str, Any]) -> Dict[str, str]:
    out: Dict[str, str] = {}
    for c in payload.get("cookies") or []:
        name = c.get("name")
        if name:
            out[name] = c.get("value", "")
    return out


def cookie_map_from_header(header: str) -> Dict[str, str]:
    out: Dict[str, str] = {}
    for part in (header or "").split(";"):
        part = part.strip()
        if "=" in part:
            k, v = part.split("=", 1)
            k = k.strip()
            if k:
                out[k] = v.strip()
    return out


def cookie_header_from_payload(payload: Dict[str, Any]) -> str:
    header = payload.get("cookie_header")
    if header:
        return header.strip()
    return "; ".join(f"{c['name']}={c.get('value', '')}" for c in payload.get("cookies") or [])


def load_cookie_file(path: Path) -> Dict[str, Any]:
    """Acepta un cookie_header.txt o un cookies.json (formato del micronavegador)."""
    raw = path.read_text(encoding="utf-8-sig").strip()
    if raw.startswith("{") or path.suffix.lower() == ".json":
        data = json.loads(raw)
        if isinstance(data, dict) and ("cookies" in data or "cookie_header" in data):
            header = cookie_header_from_payload(data)
            if not data.get("cookies") and header:
                cmap = cookie_map_from_header(header)
                data["cookies"] = [{"name": k, "value": v} for k, v in cmap.items()]
                data["count"] = len(cmap)
            return data
        raise ValueError(f"Formato JSON de cookies no reconocido en {path}")
    # Texto plano: una cabecera Cookie completa (posiblemente con saltos de línea)
    header = " ".join(line.strip() for line in raw.splitlines() if line.strip())
    cmap = cookie_map_from_header(header)
    return {
        "count": len(cmap),
        "cookie_header": header,
        "cookies": [{"name": k, "value": v} for k, v in cmap.items()],
    }


def js_unescape(text: str) -> str:
    """Decodifica escapes típicos de literales JS: \\x3d, \\u003d, \\/, etc."""
    def repl(m: re.Match) -> str:
        esc = m.group(1)
        if esc.startswith("x") and len(esc) == 3:
            try:
                return chr(int(esc[1:], 16))
            except ValueError:
                return esc
        if esc.startswith("u") and len(esc) == 5:
            try:
                return chr(int(esc[1:], 16))
            except ValueError:
                return esc
        return {"n": "\n", "r": "\r", "t": "\t", "b": "\b", "f": "\f"}.get(esc, esc)

    return re.sub(r"\\(x[0-9a-fA-F]{2}|u[0-9a-fA-F]{4}|.)", repl, text)


def accept_language_for(hl: str) -> str:
    hl = (hl or "es").lower()
    if hl.startswith("es"):
        return "es-ES,es;q=0.9,en;q=0.8"
    if hl.startswith("en"):
        return "en-US,en;q=0.9"
    return f"{hl},{hl.split('-')[0]};q=0.9,en;q=0.8"


# --------------------------------------------------------------------------
# Proxy residencial (DataImpulse y proxies HTTP genéricos)
# --------------------------------------------------------------------------

def parse_proxy_entry(line: str) -> Optional[Dict[str, str]]:
    """
    Acepta:
      user:pass@host:port              (formato de proxy.txt de DataImpulse)
      http://user:pass@host:port
      host:port:user:pass
      user:pass:host:port
    """
    raw = (line or "").strip()
    if not raw or raw.startswith("#"):
        return None
    scheme = "http"
    if "://" in raw:
        u = urlparse(raw)
        scheme = u.scheme or "http"
        raw_noscheme = raw.split("://", 1)[1]
    else:
        raw_noscheme = raw
    if "@" in raw_noscheme:
        creds, hostport = raw_noscheme.rsplit("@", 1)
        if ":" not in creds or ":" not in hostport:
            return None
        user, pw = creds.split(":", 1)
        host, port = hostport.rsplit(":", 1)
    else:
        parts = raw_noscheme.split(":")
        if len(parts) != 4:
            return None
        a, b, c, d = parts
        if port_like(b) and not port_like(a):
            host, port, user, pw = a, b, c, d
        elif port_like(d) and not port_like(c):
            user, pw, host, port = a, b, c, d
        else:
            return None
    if not user or not host or not port_like(port):
        return None
    return {
        "scheme": scheme if scheme in ("http", "https") else "http",
        "user": user,
        "pw": pw,
        "host": host,
        "port": port,
        "dataimpulse": host.lower().endswith("dataimpulse.com"),
    }


def port_like(s: str) -> bool:
    return bool(s) and s.isdigit() and 0 < int(s) < 65536


class ProxyManager:
    """
    Gestiona uno o varios proxies HTTP y, para DataImpulse, construye el
    usuario con parámetros según su documentación:
        login__cr.<pais>;sessid.<id>:password@gw.dataimpulse.com:823
    - cr.<pais>      : país de salida (p. ej. es). Separar con comas para varios.
    - sessid.<id>    : IP fija ~30 min para ese id (sticky).
    - Sin sessid     : el gateway rota de IP (modo rotating).
    Cada página/reintento usa un sessid distinto => otra IP residencial.
    """

    def __init__(self, entries: List[Dict[str, str]], country: str = "es", mode: str = "sticky",
                 prefix: Optional[str] = None):
        if not entries:
            raise ValueError("Lista de proxies vacía")
        self.entries = entries
        country = (country or "").strip().lower()
        if country in ("none", "no", "-"):
            country = ""
        self.country = re.sub(r"[^a-z,]", "", country)
        self.mode = mode if mode in ("sticky", "rotating") else "sticky"
        self.prefix = (prefix or ("mn" + uuid.uuid4().hex[:6])).strip()
        self._counter = 0
        self._lock = threading.Lock()
        self._dataimpulse = any(e.get("dataimpulse") for e in entries)

    def describe(self) -> Dict[str, Any]:
        return {
            "enabled": True,
            "provider": "dataimpulse" if self._dataimpulse else "http",
            "entries": len(self.entries),
            "country": self.country or None,
            "mode": self.mode,
        }

    def url_for(self, slot: str, attempt: int = 0, force_sticky: bool = False) -> str:
        with self._lock:
            idx = self._counter
            self._counter += 1
        e = self.entries[idx % len(self.entries)]
        login = e["user"]
        # Si el usuario ya trae parámetros propios ("__"...), se respeta tal cual.
        if e.get("dataimpulse") and "__" not in login:
            params: List[str] = []
            if self.country:
                params.append(f"cr.{self.country}")
            if self.mode == "sticky" or force_sticky:
                sid = f"{self.prefix}-{slot}-{attempt}"
                params.append(f"sessid.{sid}")
            if params:
                login = login + "__" + ";".join(params)
        return f"{e['scheme']}://{login}:{e['pw']}@{e['host']}:{e['port']}"


def load_proxy_manager(args: argparse.Namespace) -> Optional[ProxyManager]:
    """Carga los proxies de --proxy, --proxy-file, proxy.txt (junto al script) o entorno."""
    if getattr(args, "no_proxy", False):
        return None
    entries: List[Dict[str, str]] = []
    source = ""
    if getattr(args, "proxy", None):
        e = parse_proxy_entry(args.proxy)
        if not e:
            raise RuntimeError(f"No se pudo interpretar --proxy (formato esperado user:pass@host:port).")
        entries = [e]
        source = "--proxy"
    else:
        explicit = getattr(args, "proxy_file", None)
        if explicit:
            paths = [Path(explicit)]
        else:
            paths = [
                PACKAGE_ROOT / "config" / "proxy.txt",
                PACKAGE_ROOT / "proxy.txt",
                SCRIPT_DIR / "config" / "proxy.txt",
                SCRIPT_DIR / "proxy.txt",
                Path.cwd() / "config" / "proxy.txt",
                Path.cwd() / "proxy.txt",
            ]
        env_val = os.environ.get("DATAIMPULSE_PROXY") or os.environ.get("PROXY_URL")
        found_file: Optional[Path] = None
        for path in paths:
            if not path.is_file():
                continue
            found_file = path
            for line in path.read_text(encoding="utf-8-sig", errors="replace").splitlines():
                e = parse_proxy_entry(line)
                if e:
                    entries.append(e)
            if entries:
                source = str(path)
                break
        if not entries and explicit:
            raise RuntimeError(f"No se encontró el archivo de proxies: {paths[0]}")
        if not entries and env_val:
            for line in env_val.splitlines():
                e = parse_proxy_entry(line)
                if e:
                    entries.append(e)
            if entries:
                source = "entorno (DATAIMPULSE_PROXY/PROXY_URL)"
    if not entries:
        return None
    return ProxyManager(
        entries,
        country=getattr(args, "proxy_country", "es"),
        mode=getattr(args, "proxy_mode", "sticky"),
        prefix=getattr(args, "proxy_session_prefix", None),
    )


class LocalProxyForwarder:
    """
    Proxy HTTP local sin autenticación (127.0.0.1:<puerto aleatorio>) que
    reenvía todo (CONNECT/HTTPS y HTTP) al proxy residencial autenticado
    (DataImpulse u otro) usando Proxy-Authorization.

    Sirve para que WebView2 pueda salir por DataImpulse con
    --proxy-server=http://127.0.0.1:<puerto> (Chromium no admite usuario:pass
    en --proxy-server). Todas las conexiones usan el mismo sessid sticky, así
    el navegador ve una única IP residencial durante el refresco de cookies.
    """

    def __init__(self, upstream_url: str, quiet: bool = True):
        u = urlparse(upstream_url)
        self.host = u.hostname or ""
        self.upstream_port = int(u.port or 80)
        user = u.username or ""
        pw = u.password or ""
        token = base64.b64encode(f"{user}:{pw}".encode("utf-8")).decode("ascii")
        self.auth_header = f"Basic {token}"
        self.quiet = quiet
        self.running = True
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._sock.bind(("127.0.0.1", 0))
        self._sock.listen(128)
        self._sock.settimeout(0.5)
        self.port = self._sock.getsockname()[1]
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()

    def _serve(self) -> None:
        while self.running:
            try:
                client, _ = self._sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            threading.Thread(target=self._handle, args=(client,), daemon=True).start()

    def _handle(self, client: socket.socket) -> None:
        upstream: Optional[socket.socket] = None
        try:
            client.settimeout(15)
            data = b""
            while b"\r\n\r\n" not in data and len(data) < 131072:
                chunk = client.recv(8192)
                if not chunk:
                    return
                data += chunk
            header, _, rest = data.partition(b"\r\n\r\n")
            lines = header.split(b"\r\n")
            if not lines:
                return
            parts = lines[0].decode("latin1", "replace").split()
            if len(parts) < 2:
                return
            method, target = parts[0], parts[1]
            upstream = socket.create_connection((self.host, self.upstream_port), timeout=20)
            if method.upper() == "CONNECT":
                hostport = target
                req = (
                    f"CONNECT {hostport} HTTP/1.1\r\n"
                    f"Host: {hostport}\r\n"
                    f"Proxy-Authorization: {self.auth_header}\r\n\r\n"
                ).encode("latin1")
                upstream.sendall(req)
                resp = b""
                while b"\r\n\r\n" not in resp:
                    chunk = upstream.recv(8192)
                    if not chunk:
                        break
                    resp += chunk
                status_line = resp.split(b"\r\n", 1)[0]
                if b" 200" not in status_line:
                    if not self.quiet:
                        print("[fwd] upstream CONNECT failed:", status_line, file=sys.stderr, flush=True)
                    client.sendall(resp or b"HTTP/1.1 502 Bad Gateway\r\n\r\n")
                    return
                client.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")
                if rest:
                    upstream.sendall(rest)
            else:
                # HTTP normal: asegurar URL absoluta y añadir Proxy-Authorization
                host_hdr = ""
                out_lines = []
                for i, ln in enumerate(lines):
                    low = ln.lower()
                    if i > 0:
                        name = low.split(b":", 1)[0]
                        if name == b"proxy-authorization":
                            continue
                        if name == b"host":
                            host_hdr = ln.split(b":", 1)[1].strip().decode("latin1", "replace")
                    out_lines.append(ln)
                if not target.lower().startswith("http://") and not target.lower().startswith("https://"):
                    out_lines[0] = f"{method} http://{host_hdr}{target} HTTP/1.1".encode("latin1")
                out_lines.append(f"Proxy-Authorization: {self.auth_header}".encode("latin1"))
                upstream.sendall(b"\r\n".join(out_lines) + b"\r\n\r\n" + rest)
            client.settimeout(None)
            upstream.settimeout(None)
            self._relay(client, upstream)
        except Exception as exc:
            if not self.quiet:
                import traceback
                print("[fwd] error:", type(exc).__name__, str(exc)[:160], file=sys.stderr, flush=True)
                traceback.print_exc()
        finally:
            try:
                client.close()
            except Exception:
                pass
            if upstream is not None:
                try:
                    upstream.close()
                except Exception:
                    pass

    def _relay(self, client: socket.socket, upstream: socket.socket) -> None:
        socks = [client, upstream]
        while self.running:
            try:
                ready, _, _ = select.select(socks, [], [], 30)
            except Exception:
                return
            if not ready:
                continue
            for s in ready:
                other = upstream if s is client else client
                try:
                    chunk = s.recv(65536)
                except Exception:
                    chunk = b""
                if not chunk:
                    return
                try:
                    other.sendall(chunk)
                except Exception:
                    return

    def stop(self) -> None:
        self.running = False
        try:
            self._sock.close()
        except Exception:
            pass


def launch_browser_with_proxy(
    exe: Path,
    headless: bool,
    proxy_mgr: Optional[ProxyManager],
    runtime: Dict[str, Any],
    args: argparse.Namespace,
    cookie_slot: str = "cookies",
    cookie_attempt: int = 0,
) -> subprocess.Popen:
    """
    Arranca el micronavegador; si hay proxy, levanta antes el túnel local
    (127.0.0.1:<puerto>) y pasa MICRONAV_PROXY_SERVER para que WebView2 salga
    por DataImpulse (incluido el refresco de cookies).
    """
    env: Optional[Dict[str, str]] = None
    if proxy_mgr is not None:
        try:
            upstream = proxy_mgr.url_for(cookie_slot, cookie_attempt, force_sticky=True)
            forwarder = LocalProxyForwarder(upstream, quiet=args.quiet)
            runtime["forwarder"] = forwarder
            env = os.environ.copy()
            env["MICRONAV_PROXY_SERVER"] = f"http://127.0.0.1:{forwarder.port}"
            log(
                f"[*] Túnel de cookies: WebView2 -> 127.0.0.1:{forwarder.port} -> proxy "
                f"{proxy_mgr.describe()['provider']} (país={proxy_mgr.country or 'aleatorio'}, sessid sticky)",
                args.quiet,
            )
        except Exception as exc:
            log(f"[!] No se pudo crear el túnel proxy del navegador: {exc}", args.quiet)
            env = None
    proc = launch_micro_browser(exe, headless=headless, env=env)
    runtime["proc"] = proc
    return proc


def stop_runtime_browser(runtime: Dict[str, Any]) -> None:
    proc = runtime.get("proc")
    if proc is not None:
        try:
            kill_process_tree(proc)
        except Exception:
            pass
    fwd = runtime.get("forwarder")
    if fwd is not None:
        try:
            fwd.stop()
        except Exception:
            pass


# --------------------------------------------------------------------------
# API local del micronavegador
# --------------------------------------------------------------------------

def bridge_get_json(bridge: str, path: str, params: Optional[Dict[str, str]] = None, timeout: float = 3.0) -> Any:
    r = requests.get(bridge.rstrip("/") + path, params=params, timeout=timeout)
    r.raise_for_status()
    return r.json()


def find_browser_exe(explicit: Optional[str]) -> Optional[Path]:
    candidates: List[Path] = []
    if explicit:
        candidates.append(Path(explicit))
    candidates.extend(
        [
            # Paquete listo para usar: navegador/bin/micronavegador.exe
            PACKAGE_ROOT / "navegador" / "bin" / "micronavegador.exe",
            # Si se compila desde fuente dentro del paquete
            PACKAGE_ROOT / "navegador" / "target" / "release" / "micronavegador.exe",
            PACKAGE_ROOT / "navegador" / "target" / "debug" / "micronavegador.exe",
            PACKAGE_ROOT / "bin" / "micronavegador.exe",
            # Compatibilidad con el proyecto original
            SCRIPT_DIR / "target" / "release" / "micronavegador.exe",
            SCRIPT_DIR / "target" / "debug" / "micronavegador.exe",
            SCRIPT_DIR / "micronavegador.exe",
        ]
    )
    for c in candidates:
        if c.is_file():
            return c.resolve()
    return None


def launch_micro_browser(exe: Path, headless: bool = True, env: Optional[Dict[str, str]] = None) -> subprocess.Popen:
    flags = 0
    if sys.platform == "win32":
        # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
        flags = 0x00000008 | 0x00000200
    args = [str(exe)]
    if headless:
        args.append("--headless")
    return subprocess.Popen(
        args,
        cwd=str(exe.parent),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        env=env,
        close_fds=True,
        creationflags=flags,
    )


def kill_process_tree(proc: Optional[subprocess.Popen]) -> None:
    if proc is None or proc.poll() is not None:
        return
    try:
        if sys.platform == "win32":
            subprocess.run(
                ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
            )
        else:
            proc.terminate()
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


def fetch_cookies_bridge(bridge: str, uri: str = "https://www.google.com", timeout: float = 10.0) -> Dict[str, Any]:
    return bridge_get_json(bridge, "/cookies", params={"uri": uri}, timeout=timeout)


def payload_has_essentials(payload: Dict[str, Any]) -> bool:
    cmap = cookie_map_from_payload(payload) or cookie_map_from_header(cookie_header_from_payload(payload))
    return all(k in cmap and cmap[k] for k in ESSENTIAL_COOKIES)


def find_saved_cookie_file() -> Optional[Path]:
    """Busca cookies guardadas (output/cookies.json o output/cookie_header.txt) sin abrir nada."""
    candidates: List[Path] = []
    for base in (DEFAULT_OUTPUT_DIR, SCRIPT_DIR / "output", PACKAGE_ROOT / "output", Path.cwd() / "output"):
        candidates.extend([
            base / "cookies.json",
            base / "cookie_header.txt",
        ])
    for base in (DEFAULT_OUTPUT_DIR, SCRIPT_DIR, PACKAGE_ROOT, Path.cwd()):
        candidates.extend([
            base / "cookies.json",
            base / "cookie_header.txt",
        ])
    valid: List[Path] = []
    seen = set()
    for p in candidates:
        try:
            rp = p.resolve()
        except Exception:
            continue
        if str(rp).lower() in seen or not rp.is_file():
            continue
        seen.add(str(rp).lower())
        try:
            payload = load_cookie_file(rp)
            if payload_has_essentials(payload):
                valid.append(rp)
        except Exception:
            continue
    if not valid:
        return None
    valid.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    return valid[0]


def ensure_cookies(
    args: argparse.Namespace,
    proxy_mgr: Optional[ProxyManager] = None,
    runtime: Optional[Dict[str, Any]] = None,
) -> Tuple[Dict[str, Any], Optional[subprocess.Popen], bool, Optional[Path]]:
    """
    Devuelve (payload_cookies, proceso_lanzado_o_None, bridge_disponible, archivo_origen).

    Orden por defecto:
      1. --cookie-file si se indicó.
      2. API local si el micronavegador ya está abierto.
      3. output/cookies.json u output/cookie_header.txt guardados (no arranca nada).
      4. Si no hay cookies válidas y no se pasó --no-launch: arranca el
         micronavegador en modo headless (--headless, sin ventana visible)
         solo para obtener las cookies; se cerrará al terminar.
    """
    if args.cookie_file:
        path = Path(args.cookie_file)
        payload = load_cookie_file(path)
        log(f"[*] Cookies cargadas de archivo: {path} ({len(cookie_header_from_payload(payload))} bytes)", args.quiet)
        return payload, None, False, path

    bridge = args.bridge
    proc: Optional[subprocess.Popen] = None
    if runtime is None:
        runtime = {"proc": None, "forwarder": None}

    def try_fetch() -> Optional[Dict[str, Any]]:
        try:
            return fetch_cookies_bridge(bridge, timeout=2.5)
        except Exception:
            return None

    payload = try_fetch()
    if payload is None:
        # Primero intentar cookies guardadas: si sirven, no se arranca nada.
        saved = find_saved_cookie_file()
        if saved is not None:
            try:
                spayload = load_cookie_file(saved)
                cmap = cookie_map_from_payload(spayload) or cookie_map_from_header(cookie_header_from_payload(spayload))
                log(
                    f"[*] Sin micronavegador abierto: usando cookies guardadas de {saved} "
                    f"({len(cmap)} cookies: {', '.join(cmap.keys())}). No se abre el navegador.",
                    args.quiet,
                )
                return spayload, None, False, saved
            except Exception as exc:
                log(f"[!] No se pudieron leer las cookies guardadas ({saved}): {exc}", args.quiet)

        if args.no_launch:
            raise RuntimeError(
                "No hay micronavegador abierto ni cookies guardadas válidas (SOCS y NID) y se pasó --no-launch.\n"
                "Quita --no-launch (se arrancará en modo headless), abre el micronavegador manualmente "
                "o usa --cookie-file <cookie_header.txt|cookies.json>."
            )

        exe = find_browser_exe(args.exe)
        if exe is None:
            raise RuntimeError(
                "No hay cookies guardadas válidas y no se encontró micronavegador.exe.\n"
                "Compila con 'cargo build --release' o indica --exe <ruta>."
            )
        headless = not args.show_browser
        modo = "visible (--show-browser)" if not headless else "headless (oculto, sin ventana)"
        log(f"[*] Sin cookies guardadas válidas; arrancando micronavegador en modo {modo} para obtenerlas...", args.quiet)
        proc = launch_browser_with_proxy(exe, headless, proxy_mgr, runtime, args)

    deadline = time.time() + args.startup_timeout
    last_names: List[str] = []
    next_notice = time.time() + 10.0
    while True:
        if payload is None:
            payload = try_fetch()
            if payload is None and proc is not None and proc.poll() is not None:
                raise RuntimeError(
                    "El micronavegador se cerró inesperadamente antes de exponer la API local.\n"
                    "Prueba a ejecutarlo manualmente para ver el error."
                )
        if payload is not None:
            cmap = cookie_map_from_payload(payload)
            last_names = list(cmap)
            if all(k in cmap and cmap[k] for k in ESSENTIAL_COOKIES):
                break
        if time.time() > deadline:
            stop_runtime_browser(runtime)
            raise RuntimeError(
                "Tiempo agotado esperando las cookies de Google (SOCS y NID) desde el micronavegador.\n"
                f"Cookies vistas: {', '.join(last_names) or 'ninguna'}.\n"
                "Si el perfil es nuevo, la primera carga de WebView2 + consentimiento puede tardar;\n"
                "reintenta o abre la ventana del micronavegador y acepta el consentimiento manualmente."
            )
        if time.time() >= next_notice:
            next_notice = time.time() + 10.0
            log(
                f"[*] Esperando cookies de Google del micronavegador... "
                f"(vistas: {', '.join(last_names) or 'ninguna'})",
                args.quiet,
            )
        time.sleep(0.5)

    cmap = cookie_map_from_payload(payload)
    log(
        f"[*] Cookies obtenidas del micronavegador: {len(cmap)} "
        f"({', '.join(cmap.keys())})",
        args.quiet,
    )
    return payload, proc, True, None


def refresh_cookies_via_browser(
    bridge: str,
    query: str,
    hl: str,
    quiet: bool = False,
    nav_timeout: float = 30.0,
) -> Dict[str, Any]:
    """
    Hace que el micronavegador visite una búsqueda real de Google para que
    WebView2 ejecute el JavaScript de Google y renueve las cookies
    (NID, SOCS, DV, SG_SS...). Después relee las cookies de la API local.
    """
    target = f"{GOOGLE_BASE}/search?q={quote_plus(query)}&hl={quote_plus(hl)}&gbv=1"
    log(f"[*] Refrescando cookies: el micronavegador visita {target}", quiet)
    try:
        # El bridge acepta una URL completa en /search?q=... y navega a ella.
        requests.get(bridge.rstrip("/") + "/search", params={"q": target}, timeout=nav_timeout)
    except Exception:
        # Aunque la extracción tarde o devuelva timeout, la navegación ya se lanzó.
        pass

    # Esperar a que el navegador llegue a la página real de resultados
    # (Google redirige gbv=1 -> gbv=2 con sxsrf/sei cuando ejecuta JS).
    deadline = time.time() + 12.0
    last_url = ""
    saw_results_url = False
    saw_blocked = False
    while time.time() < deadline:
        try:
            st = bridge_get_json(bridge, "/status", timeout=2.0)
            last_url = st.get("url", "") or ""
            if "/sorry/" in last_url or "consent.google." in last_url:
                saw_blocked = True
                break
            if "google.com/search" in last_url and "/sorry/" not in last_url:
                if "sxsrf=" in last_url or "gbv=2" in last_url:
                    saw_results_url = True
                    break
        except Exception:
            pass
        time.sleep(0.25)

    # Margen mínimo para que escriba las cookies nuevas (DV, NID, SOCS, SG_SS...)
    if saw_blocked:
        time.sleep(0.25)
    else:
        time.sleep(1.0 if saw_results_url else 2.5)

    def cookie_signature(p: Dict[str, Any]) -> Tuple[Tuple[str, str], ...]:
        return tuple(sorted(cookie_map_from_payload(p).items()))

    # Leer cookies hasta que la instantánea sea estable entre dos lecturas.
    deadline = time.time() + 3.5
    prev_sig: Optional[Tuple[Tuple[str, str], ...]] = None
    payload: Optional[Dict[str, Any]] = None
    while time.time() < deadline:
        try:
            cur = fetch_cookies_bridge(bridge, timeout=5.0)
        except Exception:
            time.sleep(0.25)
            continue
        sig = cookie_signature(cur)
        payload = cur
        if prev_sig is not None and sig == prev_sig:
            break
        prev_sig = sig
        time.sleep(0.3)

    if payload is None:
        payload = fetch_cookies_bridge(bridge, timeout=10.0)

    cmap = cookie_map_from_payload(payload)
    log(
        f"[*] Cookies refrescadas: {len(cmap)} ({', '.join(cmap.keys())}) "
        f"| url navegador: {last_url[:90]}",
        quiet,
    )
    return payload


# --------------------------------------------------------------------------
# Búsqueda HTTP y parseo
# --------------------------------------------------------------------------

def build_google_headers(cookie_header: str, hl: str) -> Dict[str, str]:
    return {
        "User-Agent": DEFAULT_UA,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": accept_language_for(hl),
        "Cookie": cookie_header,
    }


def http_google_search(
    cookie_header: str,
    query: str,
    hl: str,
    timeout: float,
    extra_params: Optional[Dict[str, str]] = None,
    gbv: bool = True,
    proxy_url: Optional[str] = None,
) -> requests.Response:
    params: Dict[str, str] = {"q": query, "hl": hl}
    if gbv:
        params["gbv"] = "1"
    if extra_params:
        params.update(extra_params)
    sess = requests.Session()
    try:
        # No heredar proxies del entorno: o se usa el proxy indicado o salida directa.
        sess.trust_env = False
        if proxy_url:
            sess.proxies.update({"http": proxy_url, "https": proxy_url})
        return sess.get(
            GOOGLE_BASE + "/search",
            params=params,
            headers=build_google_headers(cookie_header, hl),
            timeout=timeout,
            allow_redirects=True,
        )
    finally:
        sess.close()


def _parse_gbv_blocks(soup: BeautifulSoup) -> List[Dict[str, str]]:
    results: List[Dict[str, str]] = []
    seen = set()
    for block in soup.select("div.Gx5Zad"):
        h3 = block.find("h3")
        a = block.find("a", href=True)
        if not h3 or not a:
            continue
        href = html_lib.unescape(a.get("href", ""))
        title = h3.get_text(" ", strip=True)
        if not title or not href:
            continue
        key = (title, href)
        if key in seen:
            continue
        seen.add(key)
        disp = block.select_one("div.AKfAgb")
        sn = block.select_one("div.H66NU")
        display_url = disp.get_text(" ", strip=True) if disp else ""
        snippet = sn.get_text(" ", strip=True) if sn else ""
        if not snippet:
            # Fallback: texto del bloque quitando título y URL visible
            full = block.get_text(" ", strip=True)
            for part in (title, display_url):
                if part:
                    full = full.replace(part, " ")
            snippet = re.sub(r"\s+", " ", full).strip()
        results.append(
            {
                "title": title,
                "href": href,
                "display_url": display_url,
                "snippet": snippet,
            }
        )
    return results


def _parse_modern_blocks(soup: BeautifulSoup) -> List[Dict[str, str]]:
    """Fallback para cuando Google devuelve la página moderna (sin gbv=1)."""
    results: List[Dict[str, str]] = []
    seen = set()
    seen_blocks = set()
    for h3 in soup.select("h3"):
        a = h3.find_parent("a", href=True)
        if a is None:
            continue
        href = html_lib.unescape(a.get("href", ""))
        if not href or href.startswith("#") or href.startswith("/search"):
            continue
        if not (
            href.startswith("http")
            or href.startswith("/url?")
            or href.startswith("/goto?")
        ):
            continue
        if "google.com/search" in href:
            continue
        title = h3.get_text(" ", strip=True)
        if not title:
            continue
        key = (title, href)
        if key in seen:
            continue

        block = None
        for cls in ("MjjYud", "N54PNb", "tF2Cxc", "Gx5Zad"):
            block = a.find_parent("div", class_=cls)
            if block is not None:
                break
        if block is None:
            # Subir unos niveles desde el enlace
            node = a
            for _ in range(5):
                if node.parent is None:
                    break
                node = node.parent
                if node.name == "div":
                    block = node
                    if len(node.get_text(" ", strip=True)) > 120:
                        break

        # Evitar sitelinks/sub-enlaces dentro del mismo bloque de resultado
        if block is not None:
            if id(block) in seen_blocks:
                continue
            seen_blocks.add(id(block))

        seen.add(key)

        snippet = ""
        display_url = ""
        if block is not None:
            sn = block.select_one("div.VwiC3b, div[data-sncf], span.aCOpRe, div.H66NU")
            if sn is not None:
                snippet = sn.get_text(" ", strip=True)
            cite = block.select_one("cite")
            if cite is not None:
                display_url = cite.get_text(" ", strip=True)
            if not display_url:
                ak = block.select_one("div.AKfAgb")
                if ak is not None:
                    display_url = ak.get_text(" ", strip=True)

        results.append(
            {
                "title": title,
                "href": href,
                "display_url": display_url,
                "snippet": snippet,
            }
        )
    return results


def parse_google_response(
    html_text: str,
    final_url: str,
    status_code: int,
) -> Tuple[str, List[Dict[str, str]]]:
    """
    Devuelve (kind, resultados).
    kind: "ok" | "consent" | "sorry" | "challenge_js" | "rate_limited" | "no_results"
    """
    lowered = html_text.lower()

    if "/sorry/" in final_url or "consent.google." in final_url:
        if "consent.google." in final_url:
            return "consent", []
        return "sorry", []

    try:
        soup = BeautifulSoup(html_text, "lxml")
    except Exception:
        soup = BeautifulSoup(html_text, "html.parser")

    results = _parse_gbv_blocks(soup)
    if not results:
        results = _parse_modern_blocks(soup)
    if results:
        return "ok", results

    title = (soup.title.get_text(strip=True) if soup.title else "").lower()
    # Muro de inicio de sesión de Google ("Inicia sesión para continuar"):
    # aparece en la búsqueda web normal (sin udm, udm=14 o gbv=1) al pedir
    # start>20; no se arregla renovando cookies. La página moderna con
    # udm=25 sí devuelve resultados profundos sin login (ver DEEP_UDM).
    if (
        "inicia sesión para continuar" in title
        or "inicia sesion para continuar" in title
        or "sign in to continue" in title
        or "verificar que eres una persona" in lowered
        or "verify you're a person" in lowered
        or "verify that you're a person" in lowered
    ):
        return "login_required", []

    if status_code == 429:
        return "rate_limited", []
    if "enablejs" in lowered or "sg_ss" in lowered:
        return "challenge_js", []
    if "/httpservice/retry/" in lowered:
        return "challenge_js", []
    if "antes de continuar" in title or "before you continue" in title:
        return "consent", []
    if "unusual traffic" in lowered or "tráfico inusual" in lowered or "trafico inusual" in lowered:
        return "sorry", []
    return "no_results", []


# --------------------------------------------------------------------------
# Resolución de enlaces /url?q=CAES... y /goto?url=CAES...
# --------------------------------------------------------------------------

def is_google_redirect(href: str) -> bool:
    if href.startswith("/url?") or href.startswith("/goto?"):
        return True
    if href.startswith(GOOGLE_BASE):
        return "/url?" in href or "/goto?" in href
    return False


def resolve_result_url(
    session: requests.Session,
    headers: Dict[str, str],
    href: str,
    referer: str,
    timeout: float = 20.0,
    max_rounds: int = 4,
    max_wait: float = 10.0,
) -> Optional[str]:
    """
    Convierte un enlace opaco de Google (/url?q=CAES... o /goto?url=CAES...)
    en la URL final de destino.

    Google puede responder:
      - 302 Location: destino  -> listo
      - 200 con "Verificando tu solicitud": página JS con redirectUrl y
        delayMillis/autoContinueMillis. Se extrae redirectUrl, se espera lo
        indicado y se sigue.
      - 400/429 puntual -> se reintenta desde el enlace original.
    """
    if not is_google_redirect(href):
        if href.startswith("http://") or href.startswith("https://"):
            return href
        return urljoin(GOOGLE_BASE + "/", href)

    original = urljoin(GOOGLE_BASE + "/", href) if href.startswith("/") else href
    url = original
    ref = referer
    challenged = False
    extra_wait = 0.0

    for rnd in range(max_rounds):
        try:
            g = session.get(
                url,
                headers={**headers, "Referer": ref},
                timeout=timeout,
                allow_redirects=False,
            )
        except requests.RequestException:
            time.sleep(1.0 + rnd)
            url, ref, challenged = original, referer, False
            continue

        if g.status_code in (301, 302, 303, 307, 308):
            loc = g.headers.get("Location")
            if loc:
                resolved = urljoin(url, loc)
                if is_google_redirect(resolved) or "/httpservice/retry/" in resolved:
                    url, ref = resolved, GOOGLE_BASE + "/"
                    continue
                return resolved

        if g.status_code == 200:
            m = re.search(r"redirectUrl\s*=\s*(['\"])(.*?)\1", g.text)
            if m:
                target_path = js_unescape(m.group(2))
                dm = re.search(r"delayMillis\s*=\s*(\d+)", g.text)
                # autoContinueMillis es solo el tiempo que espera el botón
                # "Continuar" en el navegador para pulsarse solo; el servidor
                # únicamente exige esperar delayMillis (comprobado: pedir antes
                # devuelve 400). No se suma autoContinueMillis.
                delay_ms = int(dm.group(1)) if dm else 600
                delay_s = min(max(delay_ms / 1000.0, 0.3), 60.0)
                # Si Google pide una espera larga (señal de throttling fuerte),
                # no bloquear el lote: se deja este enlace sin resolver.
                if delay_s > max_wait:
                    return None
                time.sleep(delay_s + 0.4 + extra_wait)
                url = urljoin(GOOGLE_BASE + "/", target_path)
                ref = GOOGLE_BASE + "/"
                challenged = True
                continue

            # Algunos avisos de redirección usan meta refresh
            mm = re.search(
                r'http-equiv=["\']?refresh["\']?[^>]*?url=([^"\'>\s]+)',
                g.text,
                re.I,
            )
            if mm:
                return html_lib.unescape(mm.group(1))

        # 400, 429, 5xx o 200 sin pistas: reintentar con más margen
        if rnd + 1 < max_rounds:
            if challenged:
                extra_wait += 1.5
            time.sleep(1.0 + 0.8 * rnd + extra_wait)
            url, ref, challenged = original, referer, False
            continue

    return None


# --------------------------------------------------------------------------
# Petición de una página de resultados (con reintentos / refresco de cookies)
# --------------------------------------------------------------------------

def persist_cookie_file(path_str: Optional[str], cookie_map: Dict[str, str]) -> None:
    """Actualiza en disco el archivo de cookies usado (txt o json) con los valores nuevos."""
    if not path_str:
        return
    path = Path(path_str)
    try:
        header = "; ".join(f"{name}={value}" for name, value in cookie_map.items())
        if path.suffix.lower() == ".json":
            try:
                data = json.loads(path.read_text(encoding="utf-8-sig"))
                if not isinstance(data, dict):
                    data = {}
            except Exception:
                data = {}
            old_entries = {
                c.get("name"): c for c in (data.get("cookies") or [])
                if isinstance(c, dict) and c.get("name")
            }
            new_cookies = []
            for name, value in cookie_map.items():
                entry = dict(old_entries.get(name) or {"name": name})
                entry["name"] = name
                entry["value"] = value
                new_cookies.append(entry)
            data["cookies"] = new_cookies
            data["count"] = len(new_cookies)
            data["cookie_header"] = header
            path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        else:
            path.write_text(header, encoding="utf-8")
    except Exception:
        pass


def merge_response_cookies(ctx: Dict[str, Any], resp: Optional[requests.Response]) -> None:
    """
    Guarda las cookies Set-Cookie que devuelva Google (rotaciones de NID,
    __Secure-STRP, etc.) en la cabecera en memoria y, si las cookies venían
    de un archivo, lo actualiza para mantenerlo fresco sin abrir el navegador.
    """
    if resp is None:
        return
    try:
        items = list(resp.cookies)
    except Exception:
        return
    if not items:
        return
    with ctx["lock"]:
        cmap = ctx["cookie_map"]
        changed = False
        for c in items:
            name = getattr(c, "name", None)
            value = getattr(c, "value", None)
            if not name or value in (None, ""):
                continue
            if cmap.get(name) != value:
                cmap[name] = value
                changed = True
        if changed:
            ctx["header"] = "; ".join(f"{k}={v}" for k, v in cmap.items())
            ctx["cmap"] = dict(cmap)
            path = ctx.get("cookie_file_path")
            if path:
                persist_cookie_file(str(path), cmap)


def restart_browser_with_new_proxy(ctx: Dict[str, Any], args: argparse.Namespace, attempt: int) -> bool:
    """Cierra el navegador actual y lo relanza con otro sessid (otra IP residencial)."""
    runtime = ctx.get("runtime")
    if runtime is None:
        return False
    stop_runtime_browser(runtime)
    runtime["proc"] = None
    runtime["forwarder"] = None
    exe = find_browser_exe(args.exe)
    if exe is None:
        return False
    headless = not args.show_browser
    proc = launch_browser_with_proxy(
        exe, headless, ctx.get("proxy"), runtime, args,
        cookie_slot="cookies", cookie_attempt=attempt,
    )
    holder = ctx.get("proc_holder")
    if holder is not None:
        holder[0] = proc
    deadline = time.time() + args.startup_timeout
    while time.time() < deadline:
        if proc.poll() is not None:
            return False
        try:
            st = bridge_get_json(args.bridge, "/status", timeout=2.0)
            payload = fetch_cookies_bridge(args.bridge, timeout=2.5)
            cmap = cookie_map_from_payload(payload)
            if st.get("url") and all(k in cmap and cmap[k] for k in ESSENTIAL_COOKIES):
                ctx["bridge_available"] = True
                return True
        except Exception:
            pass
        time.sleep(0.5)
    return False


def refresh_cookies_in_ctx(ctx: Dict[str, Any], args: argparse.Namespace) -> None:
    """
    Refresca cookies con el micronavegador (un hilo a la vez). Si el navegador
    sale por proxy y Google lo manda a /sorry por una IP residencial mala,
    lo relanza con otra IP (nuevo sessid) y reintenta.
    """
    with ctx["refresh_lock"]:
        runtime = ctx.get("runtime") or {}
        can_retry_ip = runtime.get("forwarder") is not None and not args.no_launch
        max_tries = 3 if can_retry_ip else 1
        payload: Optional[Dict[str, Any]] = None
        for attempt in range(max_tries):
            payload = refresh_cookies_via_browser(args.bridge, ctx["refresh_query"], args.hl, args.quiet)
            try:
                st = bridge_get_json(args.bridge, "/status", timeout=2.0)
                url_now = st.get("url", "") or ""
            except Exception:
                url_now = ""
            if "/sorry/" not in url_now or attempt + 1 >= max_tries:
                break
            log(
                "[!] El micronavegador salió por una IP de proxy bloqueada (/sorry); "
                f"reintentando con otra IP residencial ({attempt + 2}/{max_tries})...",
                args.quiet,
            )
            if not restart_browser_with_new_proxy(ctx, args, attempt + 1):
                break
            time.sleep(0.4)
        if payload is not None:
            ctx["payload"] = payload
            ctx["header"] = cookie_header_from_payload(payload)
            ctx["cmap"] = cookie_map_from_payload(payload)
            ctx["cookie_map"] = dict(ctx["cmap"])
            ctx["refreshed"] += 1


def start_browser_for_cookies(ctx: Dict[str, Any], args: argparse.Namespace) -> bool:
    """
    Arranca el micronavegador en modo headless (salvo --show-browser) si no
    está ya abierto, espera a que la API local dé SOCS+NID y lo deja abierto
    para poder refrescar cookies. Devuelve True si la API quedó disponible.
    """
    if args.no_launch:
        return False
    bridge = args.bridge

    def bridge_ready() -> bool:
        try:
            payload = fetch_cookies_bridge(bridge, timeout=2.5)
            cmap = cookie_map_from_payload(payload)
            return all(k in cmap and cmap[k] for k in ESSENTIAL_COOKIES)
        except Exception:
            return False

    if bridge_ready():
        ctx["bridge_available"] = True
        return True

    holder = ctx.get("proc_holder")
    proc: Optional[subprocess.Popen] = None
    if holder is not None and holder[0] is not None and holder[0].poll() is None:
        proc = holder[0]
    else:
        exe = find_browser_exe(args.exe)
        if exe is None:
            return False
        headless = not args.show_browser
        modo = "visible (--show-browser)" if not headless else "headless (oculto, sin ventana)"
        log(f"[*] Arrancando micronavegador en modo {modo} para renovar cookies...", args.quiet)
        runtime = ctx.get("runtime")
        if runtime is None:
            runtime = {"proc": None, "forwarder": None}
            ctx["runtime"] = runtime
        proc = launch_browser_with_proxy(exe, headless, ctx.get("proxy"), runtime, args)
        if holder is not None:
            holder[0] = proc

    deadline = time.time() + args.startup_timeout
    while time.time() < deadline:
        if proc.poll() is not None:
            return False
        if bridge_ready():
            ctx["bridge_available"] = True
            return True
        time.sleep(0.5)

    if holder is not None and holder[0] is proc:
        stop_runtime_browser(ctx.get("runtime") or {})
        holder[0] = None
    return False


def fetch_search_page(
    ctx: Dict[str, Any],
    args: argparse.Namespace,
    query_text: str,
    extra_params: Optional[Dict[str, str]],
    gbv: bool,
    start: int,
    label: str,
    proxy_slot: Optional[str] = None,
) -> Tuple[str, List[Dict[str, str]], Optional[requests.Response]]:
    """
    Pide una página de resultados y gestiona bloqueos:
      - Con proxy: cada intento usa una IP residencial distinta (nuevo sessid
        en DataImpulse); ante 429/sorry/enablejs/red reintenta con otra IP.
      - Con micronavegador disponible y sin más IPs: refresca cookies (visita
        de búsqueda real en WebView2) y reintenta.
      - Sin proxy y sin navegador (--cookie-file / --no-launch): espera
        --retry-wait y reintenta hasta --max-retries veces.
    Devuelve (kind, resultados, response).
    """
    extra = dict(extra_params or {})
    if start:
        extra["start"] = str(start)
    proxy_mgr: Optional[ProxyManager] = ctx.get("proxy")
    use_proxy = proxy_mgr is not None
    proxy_budget = max(1, args.proxy_attempts) if use_proxy else 1
    proxy_i = 0
    refresh_i = 0
    offline_i = 0
    last_kind = "no_results"
    block_kinds = ("challenge_js", "consent", "sorry", "rate_limited")

    while True:
        proxy_url: Optional[str] = None
        if use_proxy:
            proxy_url = proxy_mgr.url_for(proxy_slot or "p", proxy_i)
            proxy_i += 1
        with ctx["lock"]:
            ctx["requests_made"] += 1
            header = ctx["header"]
        req_started = time.time()
        req_timeout = args.proxy_timeout if use_proxy else args.timeout
        try:
            resp = http_google_search(
                header, query_text, args.hl, req_timeout,
                extra_params=extra, gbv=gbv, proxy_url=proxy_url,
            )
        except requests.RequestException as exc:
            last_kind = "network_error"
            tag = f"proxy IP {proxy_i}/{proxy_budget}" if use_proxy else "red"
            log(f"[!] [{label}] error de {tag} ({time.time() - req_started:.1f}s): {str(exc)[:150]}", args.quiet)
            if use_proxy and proxy_i < proxy_budget:
                time.sleep(0.25)
                continue
            if refresh_i < (1 if use_proxy else 2):
                if not ctx["bridge_available"]:
                    start_browser_for_cookies(ctx, args)
                if ctx["bridge_available"]:
                    refresh_i += 1
                    log(f"[*] [{label}] refrescando cookies con el micronavegador...", args.quiet)
                    refresh_cookies_in_ctx(ctx, args)
                    if use_proxy:
                        proxy_i = 0
                    time.sleep(0.5 if use_proxy else 1.2)
                    continue
            if (not use_proxy) and (not ctx["bridge_available"]) and offline_i < args.max_retries and args.retry_wait > 0:
                offline_i += 1
                log(
                    f"[!] [{label}] error de red; esperando {args.retry_wait:.0f}s y reintentando "
                    f"({offline_i}/{args.max_retries})...",
                    args.quiet,
                )
                time.sleep(args.retry_wait)
                continue
            return "network_error", [], None

        merge_response_cookies(ctx, resp)
        kind, results = parse_google_response(resp.text, resp.url, resp.status_code)
        log(
            f"[*] [{label}] HTTP {resp.status_code} | {len(resp.content)} bytes | "
            f"tipo={kind} | resultados={len(results)} | {time.time() - req_started:.2f}s",
            args.quiet,
        )
        last_kind = kind
        if kind == "ok" and results:
            return kind, results, resp
        if kind == "login_required":
            # En udm=25 el muro suele aparecer cuando faltan cookies primadas
            # (DV): probar a obtener/renovar cookies con el micronavegador.
            if refresh_i < (1 if use_proxy else 2):
                if not ctx["bridge_available"]:
                    start_browser_for_cookies(ctx, args)
                if ctx["bridge_available"]:
                    refresh_i += 1
                    log(f"[!] [{label}] muro de login; refrescando cookies con el micronavegador...", args.quiet)
                    refresh_cookies_in_ctx(ctx, args)
                    if use_proxy:
                        proxy_i = 0
                    time.sleep(0.5 if use_proxy else 1.0)
                    continue
            return kind, [], resp
        if kind not in block_kinds:
            return kind, [], resp

        # Bloqueo de Google (enablejs / consent / sorry / 429)
        if use_proxy and proxy_i < proxy_budget:
            log(
                f"[!] [{label}] bloqueo ({kind}); cambio a otra IP de proxy "
                f"({proxy_i + 1}/{proxy_budget})...",
                args.quiet,
            )
            time.sleep(0.35)
            continue
        if refresh_i < (1 if use_proxy else 2):
            if not ctx["bridge_available"]:
                start_browser_for_cookies(ctx, args)
            if ctx["bridge_available"]:
                refresh_i += 1
                log(f"[!] [{label}] bloqueo ({kind}); refrescando cookies con el micronavegador...", args.quiet)
                refresh_cookies_in_ctx(ctx, args)
                if use_proxy:
                    proxy_i = 0
                time.sleep(0.6 if use_proxy else 1.0)
                continue
        if (not use_proxy) and (not ctx["bridge_available"]) and offline_i < args.max_retries and args.retry_wait > 0:
            offline_i += 1
            log(
                f"[!] [{label}] Google bloqueó ({kind}); esperando {args.retry_wait:.0f}s "
                f"y reintentando sin abrir el navegador ({offline_i}/{args.max_retries})...",
                args.quiet,
            )
            time.sleep(args.retry_wait)
            continue
        return kind, [], resp


# --------------------------------------------------------------------------
# Programa principal
# --------------------------------------------------------------------------

def parse_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description=(
            "Busca en Google por HTTP puro usando las cookies (HttpOnly incluidas) "
            "del Micronavegador. El navegador solo se usa para obtener/renovar cookies."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("query", nargs="+", help="Consulta de búsqueda")
    p.add_argument("--hl", default="es", help="Idioma de Google (por defecto: es)")
    p.add_argument(
        "--page",
        type=int,
        default=1,
        help="Página real de Google (1 = puestos 1-10, 2 = 11-20, 3 = 21-30, 4 = 31-40... "
             "hasta la 10). Las páginas 2+ usan la página moderna con udm=25, que no pide login.",
    )
    p.add_argument(
        "--limit",
        type=int,
        default=0,
        help="Máximo de resultados a devolver desde --page (0 = 10; máx. ~100 en total). "
             "Ej.: --limit 50 devuelve los puestos 1-50 reales de Google.",
    )
    p.add_argument("--page-delay", type=float, default=2.0, help="Pausa entre páginas cuando se piden en secuencia sin proxy (s)")
    p.add_argument(
        "--proxy-file",
        default=None,
        help="Archivo de proxies (por defecto proxy.txt junto al script). Formato DataImpulse: user:pass@host:port",
    )
    p.add_argument("--proxy", default=None, help="Un proxy directo user:pass@host:port (sustituye a --proxy-file)")
    p.add_argument("--no-proxy", action="store_true", help="Desactiva el proxy: las búsquedas salen por la IP local")
    p.add_argument(
        "--proxy-mode",
        choices=["sticky", "rotating"],
        default="sticky",
        help="DataImpulse: sticky = sessid por página/intento (IP fija ~30 min); rotating = sin sessid, rota por conexión",
    )
    p.add_argument(
        "--proxy-country",
        default="es",
        help="País de salida DataImpulse (parámetro cr.xx; p. ej. es, o 'none' para no fijar país). Por defecto: es",
    )
    p.add_argument("--proxy-session-prefix", default=None, help="Prefijo de sessid (por defecto aleatorio por ejecución)")
    p.add_argument(
        "--proxy-attempts",
        type=int,
        default=5,
        help="Nº máximo de IPs de proxy a probar por página ante error de red/429/sorry/enablejs (por defecto 5)",
    )
    p.add_argument(
        "--proxy-timeout",
        type=float,
        default=12.0,
        help="Timeout por intento de página a través de proxy (s); si una IP residencial se cuelga se cambia de IP",
    )
    p.add_argument(
        "--page-workers",
        type=int,
        default=0,
        help="Páginas a pedir en paralelo cuando hay proxy (0 = automático: 4 con proxy, 1 sin proxy)",
    )
    p.add_argument(
        "--resolve-workers",
        type=int,
        default=4,
        help="Hilos en paralelo para resolver enlaces (siempre directo, sin proxy; 1 = secuencial). "
             "4 va rápido sin disparar el reto 'Verificando tu solicitud' de Google.",
    )
    p.add_argument(
        "--max-resolve-wait",
        type=float,
        default=10.0,
        help="Espera máxima (s) que se acepta en el reto 'Verificando tu solicitud' para un enlace; "
             "si Google pide más, ese enlace se devuelve sin resolver (google_url) para no frenar el lote",
    )
    p.add_argument(
        "--max-retries",
        type=int,
        default=2,
        help="Reintentos sin proxy y sin navegador (--cookie-file/--no-launch) ante challenge/429/sorry",
    )
    p.add_argument("--retry-wait", type=float, default=45.0, help="Espera entre reintentos sin proxy y sin navegador (s)")
    p.add_argument("--no-resolve", action="store_true", help="No resolver enlaces /url y /goto a la URL final")
    p.add_argument(
        "--resolve-delay",
        type=float,
        default=0.0,
        help="Retardo opcional para escalonar el inicio de cada resolución directa (s)",
    )
    p.add_argument("--timeout", type=float, default=20.0, help="Timeout de cada petición HTTP a Google (s)")
    p.add_argument("--bridge", default=BRIDGE_DEFAULT, help=f"URL de la API local (por defecto: {BRIDGE_DEFAULT})")
    p.add_argument("--exe", default=None, help="Ruta a micronavegador.exe (por defecto se autodetecta)")
    p.add_argument(
        "--show-browser",
        action="store_true",
        help="Si hay que arrancar el micronavegador para cookies, mostrar la ventana. "
             "Por defecto se arranca en modo headless (oculto, sin ventana visible).",
    )
    p.add_argument(
        "--allow-browser",
        action="store_true",
        help="Compatibilidad: ya se permite arrancar el micronavegador en headless si hace falta. "
             "Usa --no-launch para impedir cualquier arranque.",
    )
    p.add_argument(
        "--no-launch",
        action="store_true",
        help="No arrancar nunca el micronavegador (ni en headless): solo API local ya abierta o cookies guardadas",
    )
    p.add_argument("--startup-timeout", type=float, default=180.0, help="Espera máxima a que el micronavegador dé cookies (s)")
    p.add_argument(
        "--cookie-file",
        default=None,
        help="Usar cookies de un archivo (cookie_header.txt o cookies.json) sin hablar con el micronavegador",
    )
    p.add_argument("--save-cookies", default=None, metavar="DIR", help="Guardar cookies.json y cookie_header.txt en DIR")
    p.add_argument(
        "--keep-browser",
        action="store_true",
        help="No cerrar el micronavegador (headless o visible) si lo arrancó este script",
    )
    p.add_argument("--json", action="store_true", help="Imprimir solo JSON por stdout")
    p.add_argument("-o", "--output", default=None, metavar="FILE", help="Guardar el resultado JSON en FILE")
    p.add_argument("--save-html", default=None, metavar="FILE", help="Guardar el HTML crudo de la búsqueda en FILE")
    p.add_argument("-q", "--quiet", action="store_true", help="Ocultar mensajes de progreso")
    return p.parse_args(argv)


def save_cookie_files(directory: Path, payload: Dict[str, Any]) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "cookies.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    (directory / "cookie_header.txt").write_text(
        cookie_header_from_payload(payload), encoding="utf-8"
    )


def main(argv: Optional[List[str]] = None) -> int:
    setup_console()
    args = parse_args(argv)
    query = " ".join(args.query).strip()
    if not query:
        sys.stderr.write("La consulta está vacía.\n")
        return 2

    page = max(1, args.page)
    per_page = args.limit if args.limit > 0 else 10
    slice_start = (page - 1) * 10
    if slice_start > 90:
        sys.stderr.write("ERROR: Google solo devuelve hasta ~100 resultados (páginas 1-10).\n")
        return 1
    per_page = max(1, min(per_page, 100 - slice_start))

    proc_launched: Optional[subprocess.Popen] = None
    proc_holder: List[Optional[subprocess.Popen]] = [None]
    runtime: Dict[str, Any] = {"proc": None, "forwarder": None}
    bridge_available = False

    try:
        proxy_mgr = load_proxy_manager(args)
        payload, proc_launched, bridge_available, cookie_file_path = ensure_cookies(args, proxy_mgr, runtime)
        proc_holder[0] = proc_launched
        header = cookie_header_from_payload(payload)
        cmap = cookie_map_from_payload(payload) or cookie_map_from_header(header)
        cookie_source_desc = (
            f"archivo ({cookie_file_path})" if cookie_file_path else f"micronavegador ({args.bridge})"
        )

        if proxy_mgr is not None:
            pdesc = proxy_mgr.describe()
            log(
                f"[*] Proxy {pdesc['provider']} activo: {pdesc['entries']} entrada(s), "
                f"país={pdesc['country'] or 'aleatorio'}, modo={pdesc['mode']} "
                f"(búsqueda/paginación y túnel del navegador si se arranca; enlaces directos).",
                args.quiet,
            )
        else:
            log("[*] Sin proxy: búsqueda/paginación por la IP local.", args.quiet)

        ctx: Dict[str, Any] = {
            "header": header,
            "payload": payload,
            "cmap": cmap,
            "cookie_map": dict(cmap),
            "cookie_file_path": str(cookie_file_path) if cookie_file_path else None,
            "bridge_available": bridge_available,
            "refreshed": 0,
            "requests_made": 0,
            "refresh_query": query,
            "proxy": proxy_mgr,
            "proc_holder": proc_holder,
            "runtime": runtime,
            "lock": threading.Lock(),
            "refresh_lock": threading.Lock(),
        }

        # Si el perfil aún no ha hecho ninguna búsqueda real (sin cookie DV),
        # pedimos al micronavegador que haga una visita de búsqueda para que
        # Google entregue cookies "primed" (NID/SOCS/DV) válidas para HTTP.
        # Se hace ANTES de la primera petición HTTP para no gastar reintentos
        # de proxy y para que el navegador solo intervenga una vez (cookies).
        # Si el navegador salió por una IP de proxy bloqueada (/sorry), se
        # relanza con otra IP residencial y se reintenta.
        if "DV" not in ctx["cmap"] and not args.no_launch and not args.cookie_file:
            if not ctx["bridge_available"]:
                start_browser_for_cookies(ctx, args)
            if ctx["bridge_available"]:
                log(
                    "[*] Cookies sin primar (falta DV); renovando cookies con el micronavegador "
                    "antes de la primera petición HTTP...",
                    args.quiet,
                )
                refresh_cookies_in_ctx(ctx, args)
        header = ctx["header"]
        cmap = ctx["cmap"]

        # Página 1 con --limit <= 10: HTML básico gbv=1 (compacto y rápido).
        # Cualquier otra cosa (página 2+, o más de 10 resultados): página
        # moderna con udm=25, que devuelve los resultados orgánicos reales
        # (los de "Todo") también para start>20 sin pedir inicio de sesión.
        deep_mode = slice_start > 0 or per_page > 10

        collected: List[Dict[str, Any]] = []
        queries_used: List[str] = []
        stop_reason: Optional[str] = None
        first_html: Optional[str] = None
        last_status: Optional[int] = None
        last_url: str = ""
        last_request_ts = [0.0]

        def pace() -> None:
            if last_request_ts[0] > 0 and args.page_delay > 0:
                remain = args.page_delay - (time.time() - last_request_ts[0])
                if remain > 0:
                    time.sleep(remain)
            last_request_ts[0] = time.time()

        def consume(start: int, label: str, kind: str, res: List[Dict[str, str]], resp: Optional[requests.Response]) -> int:
            nonlocal first_html, last_status, last_url, stop_reason
            queries_used.append(label)
            if resp is not None:
                last_status = resp.status_code
                last_url = resp.url
                if first_html is None and kind == "ok":
                    first_html = resp.text
            if kind == "ok" and res:
                for pos, it in enumerate(res):
                    item = dict(it)
                    item["_rank"] = start + pos + 1  # puesto real de Google
                    item["_page_url"] = resp.url if resp is not None else ""
                    item["source"] = label
                    item["query_used"] = query
                    collected.append(item)
                log(f"[*] [{label}] {len(res)} resultados (total {len(collected)}/{per_page})", args.quiet)
                return len(res)
            if kind == "login_required":
                stop_reason = "login_required"
            elif kind != "ok":
                stop_reason = f"blocked:{kind}"
            else:
                stop_reason = stop_reason or "end_of_results"
            return 0

        def fetch_one(start: int, gbv: bool, extra: Optional[Dict[str, str]], label: str):
            # Con proxy cada página sale por su propia sesión/IP (sessid p<start>);
            # sin proxy se mantiene la pausa secuencial --page-delay.
            if proxy_mgr is None:
                pace()
            return fetch_search_page(ctx, args, query, extra, gbv, start, label, proxy_slot=f"p{start}")

        page_workers_used = 1
        if not deep_mode:
            kind, res, resp = fetch_one(0, True, None, "gbv=1 start=0")
            consume(0, "gbv=1 start=0", kind, res, resp)
        else:
            all_starts = list(range(slice_start, 91, 10))
            planned_n = min(len(all_starts), max(1, (per_page + 9) // 10))
            planned_starts = all_starts[:planned_n]
            remaining_starts = all_starts[planned_n:]
            workers = args.page_workers if args.page_workers > 0 else (4 if proxy_mgr is not None else 1)
            if proxy_mgr is None:
                workers = 1
            page_workers_used = max(1, min(workers, len(planned_starts), 10))

            def label_for(st: int) -> str:
                return f"udm={DEEP_UDM} start={st}"

            if page_workers_used > 1 and len(planned_starts) > 1:
                outcomes: Dict[int, Tuple[str, List[Dict[str, str]], Optional[requests.Response]]] = {}
                with ThreadPoolExecutor(max_workers=page_workers_used) as ex:
                    futs = {
                        ex.submit(fetch_one, st, False, {"udm": DEEP_UDM}, label_for(st)): st
                        for st in planned_starts
                    }
                    for fut in as_completed(futs):
                        st = futs[fut]
                        try:
                            outcomes[st] = fut.result()
                        except Exception as exc:
                            log(f"[!] [{label_for(st)}] error inesperado: {type(exc).__name__}: {exc}", args.quiet)
                            outcomes[st] = ("task_error", [], None)
                for st in planned_starts:
                    if len(collected) >= per_page or stop_reason is not None:
                        break
                    kind, res, resp = outcomes.get(st, ("network_error", [], None))
                    consume(st, label_for(st), kind, res, resp)
            else:
                for st in planned_starts:
                    if len(collected) >= per_page or stop_reason is not None:
                        break
                    kind, res, resp = fetch_one(st, False, {"udm": DEEP_UDM}, label_for(st))
                    consume(st, label_for(st), kind, res, resp)

            # Si las páginas planificadas trajeron menos de 10 resultados cada
            # una, completar con las siguientes hasta --limit o fin de Google.
            # Para --page N puro (sin --limit) no se mezclan páginas siguientes.
            fill_more = args.limit > 0 or page == 1
            if fill_more:
                for st in remaining_starts:
                    if len(collected) >= per_page or stop_reason is not None:
                        break
                    kind, res, resp = fetch_one(st, False, {"udm": DEEP_UDM}, label_for(st))
                    consume(st, label_for(st), kind, res, resp)

            if len(collected) < per_page and stop_reason is None and not remaining_starts:
                stop_reason = "max_google_depth"

        if args.save_html and first_html is not None:
            Path(args.save_html).write_text(first_html, encoding="utf-8")

        if len(collected) == 0:
            hint = ""
            if stop_reason == "login_required":
                hint = (
                    "\nGoogle mostró el muro de inicio de sesión. Renueva las cookies con el micronavegador "
                    "(por defecto se arranca en headless si hace falta; usa --show-browser para verlo, "
                    "o quita --no-launch) y revisa que la consulta/UDM sigan funcionando."
                )
            elif stop_reason and stop_reason.startswith("blocked:"):
                if not bridge_available:
                    hint = (
                        "\nSugerencia: espera unos minutos (o sube --retry-wait / usa --max-retries); si sigue "
                        "bloqueado quita --no-launch para que renueve cookies en headless (o ábrelo con --show-browser)."
                    )
                else:
                    hint = "\nSugerencia: abre el micronavegador, comprueba que google.com carga sin captcha y reintenta."
            raise RuntimeError(
                f"Google no devolvió resultados (tipo={stop_reason or 'no_results'}, HTTP {last_status}, "
                f"url final={last_url}).{hint}"
            )

        selected = collected[:per_page]
        header = ctx["header"]
        cmap = ctx["cmap"]

        final_results: List[Dict[str, Any]] = []
        resolve_headers = build_google_headers(header, args.hl)
        # Cabeceras de navegación real para /goto; la resolución es siempre directa (sin proxy).
        resolve_headers.update({
            "Upgrade-Insecure-Requests": "1",
            "Sec-Fetch-Site": "same-origin",
            "Sec-Fetch-Mode": "navigate",
            "Sec-Fetch-User": "?1",
            "Sec-Fetch-Dest": "document",
        })
        link_base = last_url or (GOOGLE_BASE + "/")
        resolve_tls = threading.local()

        def direct_session() -> requests.Session:
            """Sesión para resolver enlaces: SIEMPRE directa, nunca usa proxy."""
            sess = getattr(resolve_tls, "session", None)
            if sess is None:
                sess = requests.Session()
                sess.trust_env = False
                sess.proxies = {}
                resolve_tls.session = sess
            return sess

        def resolve_slot(i: int, item: Dict[str, Any]) -> Tuple[int, Dict[str, Any]]:
            rank = int(item.get("_rank", slice_start + i + 1))
            href = item["href"]
            item_ref = item.get("_page_url") or link_base
            google_url = urljoin(item_ref, html_lib.unescape(href)) if href.startswith("/") else html_lib.unescape(href)
            final_url = google_url
            resolved = False
            if not args.no_resolve and is_google_redirect(href):
                if args.resolve_delay > 0:
                    time.sleep(args.resolve_delay * i)
                try:
                    target = resolve_result_url(
                        direct_session(), resolve_headers, href, item_ref,
                        timeout=args.timeout, max_wait=args.max_resolve_wait,
                    )
                except Exception as exc:
                    log(f"[!] Error resolviendo puesto {rank}: {type(exc).__name__}: {exc}", args.quiet)
                    target = None
                if target:
                    final_url = target
                    resolved = True
            elif not is_google_redirect(href) and href.startswith("http"):
                resolved = True
            return i, {
                "rank": rank,
                "title": item["title"],
                "url": final_url,
                "resolved": resolved,
                "google_url": google_url,
                "display_url": item.get("display_url", ""),
                "snippet": item.get("snippet", ""),
                "source": item.get("source", ""),
            }

        resolve_workers_used = 1
        if not args.no_resolve and selected:
            resolve_workers_used = max(1, min(args.resolve_workers, len(selected)))
            if resolve_workers_used <= 1:
                for i, item in enumerate(selected):
                    if is_google_redirect(item["href"]):
                        log(f"[*] Resolviendo URL {i + 1}/{len(selected)} (puesto {item.get('_rank', slice_start + i + 1)}) [directo]...", args.quiet)
                    _, entry = resolve_slot(i, item)
                    final_results.append(entry)
            else:
                slots: Dict[int, Dict[str, Any]] = {}
                done = 0
                with ThreadPoolExecutor(max_workers=resolve_workers_used) as ex:
                    futs = {ex.submit(resolve_slot, i, item): i for i, item in enumerate(selected)}
                    for fut in as_completed(futs):
                        i, entry = fut.result()
                        slots[i] = entry
                        done += 1
                        log(
                            f"[*] Enlaces resueltos {done}/{len(selected)} (puesto {entry['rank']}) "
                            f"[directo]: {entry['url'][:90]}",
                            args.quiet,
                        )
                final_results = [slots[i] for i in range(len(selected))]
        else:
            for i, item in enumerate(selected):
                _, entry = resolve_slot(i, item)
                final_results.append(entry)
        resolved_count = sum(1 for r in final_results if r["resolved"])

        save_dir: Optional[Path] = None
        if args.save_cookies and not args.cookie_file:
            save_dir = Path(args.save_cookies)
        elif (not args.cookie_file) and ctx.get("bridge_available") and cookie_file_path is None:
            # Cookies recién obtenidas del micronavegador (p. ej. arranque headless):
            # guardarlas para que las próximas ejecuciones no tengan que arrancarlo.
            save_dir = DEFAULT_OUTPUT_DIR
        if save_dir is not None:
            saved_payload = dict(ctx["payload"])
            saved_payload["cookie_header"] = ctx["header"]
            saved_payload["count"] = len(ctx["cookie_map"])
            saved_payload["cookies"] = [
                {"name": k, "value": v} for k, v in ctx["cookie_map"].items()
            ]
            save_cookie_files(save_dir, saved_payload)
            log(f"[*] Cookies guardadas en {save_dir}", args.quiet)

        mode = f"udm={DEEP_UDM}" if deep_mode else "gbv=1"
        request_params = f"q={quote_plus(query)}&hl={quote_plus(args.hl)}"
        if deep_mode:
            request_params += f"&udm={DEEP_UDM}"
            if slice_start:
                request_params += f"&start={slice_start}"
        else:
            request_params += "&gbv=1"

        output = {
            "query": query,
            "hl": args.hl,
            "page": page,
            "mode": mode,
            "fetched_via": "HTTP puro (requests) usando cookies del micronavegador",
            "request_url": f"{GOOGLE_BASE}/search?{request_params}",
            "final_url": last_url,
            "http_status": last_status,
            "cookie_source": cookie_source_desc,
            "proxy": proxy_mgr.describe() if proxy_mgr is not None else {"enabled": False},
            "page_workers": page_workers_used,
            "resolve_workers": resolve_workers_used,
            "resolve_via_proxy": False,
            "cookies_sent": list(cmap.keys()),
            "essential_cookies_present": {k: (k in cmap and bool(cmap[k])) for k in ESSENTIAL_COOKIES},
            "requests_made": ctx["requests_made"],
            "cookie_refreshes": ctx["refreshed"],
            "queries_used": queries_used,
            "stop_reason": stop_reason,
            "results_count": len(final_results),
            "resolved_urls": 0 if args.no_resolve else resolved_count,
            "results": final_results,
        }

        if args.output:
            Path(args.output).write_text(json.dumps(output, ensure_ascii=False, indent=2), encoding="utf-8")
            log(f"[*] JSON guardado en {args.output}", args.quiet)

        if args.json:
            print(json.dumps(output, ensure_ascii=False, indent=2))
        else:
            print(f"Consulta: {query}  (HTTP {last_status}, {len(final_results)} resultados, página {page}, modo {mode})")
            if stop_reason and len(final_results) < per_page:
                print(f"[aviso] Se pidieron {per_page} resultados y solo hay {len(final_results)} ({stop_reason}).")
            for r in final_results:
                print(f"\n{r['rank']}. {r['title']}")
                print(f"   URL: {r['url']}" + ("" if r["resolved"] or args.no_resolve else "  [sin resolver]"))
                if r.get("display_url"):
                    print(f"   Visible: {r['display_url']}")
                if r.get("snippet"):
                    print(f"   {r['snippet']}")
        return 0

    except RuntimeError as exc:
        sys.stderr.write(f"ERROR: {exc}\n")
        return 1
    except KeyboardInterrupt:
        sys.stderr.write("Cancelado.\n")
        return 130
    finally:
        launched_now = proc_holder[0] or runtime.get("proc")
        if launched_now is not None and not args.keep_browser:
            log("[*] Cerrando el micronavegador (solo se usó para las cookies)...", args.quiet)
            stop_runtime_browser(runtime)
        else:
            fwd = runtime.get("forwarder")
            if fwd is not None:
                try:
                    fwd.stop()
                except Exception:
                    pass


if __name__ == "__main__":
    raise SystemExit(main())

#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
DEMO LOCAL (para el vendedor, NO forma parte del paquete que se vende):
muestra en la terminal cómo se obtienen las 10 páginas de Google Search
sin inicio de sesión, una página detrás de otra, imprimiendo los resultados
según llegan y guardando una transcripción (.log) y un JSON (.json).

Uso:
    python demo_10_paginas.py "rust webview2"
    python demo_10_paginas.py "inteligencia artificial" --delay 1.5
    python demo_10_paginas.py "docker compose" --pages 10 --resolve --snippets
    python demo_10_paginas.py "python asyncio" --no-proxy --delay 2

Estrategia real que se muestra:
    Página 1  -> GET /search?q=...&hl=es&gbv=1                       (HTML básico)
    Páginas 2..10 -> GET /search?q=...&hl=es&udm=25&start=10..90     (página moderna)

Usa automáticamente:
    - proxy.txt de la raíz del proyecto (DataImpulse sticky; --no-proxy para directo)
    - cookies de output/cookies.json o output/cookie_header.txt
    - si no hay cookies válidas: arranca target/release/micronavegador.exe --headless
      (se cierra al terminar)
"""

from __future__ import annotations

import argparse
import html as html_lib
import os
import re
import shutil
import sys
import threading
import time
import json
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import quote_plus

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import google_http_search as g  # noqa: E402

# ---------------------------------------------------------------------------
# Colores ANSI y grabación de la sesión
# ---------------------------------------------------------------------------
RESET = "\x1b[0m"
BOLD = "\x1b[1m"
DIM = "\x1b[2m"
CYAN = "\x1b[96m"
GREEN = "\x1b[92m"
YELLOW = "\x1b[93m"
MAGENTA = "\x1b[95m"
BLUE = "\x1b[94m"
RED = "\x1b[91m"
WHITE = "\x1b[97m"
ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")


def enable_ansi() -> None:
    """Activa secuencias ANSI (colores) en la consola de Windows."""
    if os.name != "nt":
        return
    try:
        import ctypes

        kernel32 = ctypes.windll.kernel32
        for std_id in (-11, -12):  # STD_OUTPUT_HANDLE, STD_ERROR_HANDLE
            handle = kernel32.GetStdHandle(std_id)
            mode = ctypes.c_ulong()
            if kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
                kernel32.SetConsoleMode(handle, mode.value | 0x0004)
    except Exception:
        pass


class Recorder:
    """Escribe a la terminal (con color) y al archivo .log (texto plano)."""

    def __init__(self, log_path: Optional[Path], use_color: bool, width: int) -> None:
        self.log_path = log_path
        self.use_color = use_color
        self.width = width
        self._fh = None
        if log_path is not None:
            log_path.parent.mkdir(parents=True, exist_ok=True)
            self._fh = open(log_path, "w", encoding="utf-8")

    def emit(self, text: str = "", style: str = "") -> None:
        if self.use_color and style:
            out = f"{style}{text}{RESET}"
        else:
            out = text
        try:
            print(out, flush=True)
        except UnicodeEncodeError:
            print(text.encode("ascii", "replace").decode("ascii"), flush=True)
        if self._fh is not None:
            clean_line = ANSI_RE.sub("", text)
            self._fh.write(clean_line + "\n")
            self._fh.flush()

    def close(self) -> None:
        if self._fh is not None:
            try:
                self._fh.close()
            except Exception:
                pass
            self._fh = None


def clean_text(s: str) -> str:
    return re.sub(r"\s+", " ", (s or "")).strip()


def fit(text: str, max_len: int) -> str:
    text = clean_text(text)
    if max_len < 8:
        max_len = 8
    if len(text) <= max_len:
        return text
    return text[: max_len - 1].rstrip() + "…"


def fmt_kb(num_bytes: int) -> str:
    if num_bytes >= 1024 * 1024:
        return f"{num_bytes / (1024 * 1024):.2f} MB"
    return f"{num_bytes / 1024:.1f} KB"


def fmt_secs(seconds: float) -> str:
    if seconds < 60:
        return f"{seconds:.2f} s"
    return f"{int(seconds // 60)}m {seconds % 60:.1f}s"


# ---------------------------------------------------------------------------
# Argumentos de la demo (los de proxy/cookies se reenvían a google_http_search)
# ---------------------------------------------------------------------------
def parse_demo_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description=(
            "Demo local: muestra en la terminal las 10 páginas de Google Search "
            "apareciendo una a una (pág. 1 con gbv=1; págs. 2-10 con udm=25)."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Ejemplos:\n"
            '  python demo_10_paginas.py "rust webview2"\n'
            '  python demo_10_paginas.py "inteligencia artificial" --delay 1.5\n'
            '  python demo_10_paginas.py "docker compose" --resolve --snippets\n'
            '  python demo_10_paginas.py "python asyncio" --no-proxy --delay 2\n'
        ),
    )
    p.add_argument("query", nargs="+", help="Consulta de búsqueda (entre comillas)")
    p.add_argument("--pages", type=int, default=10, help="Nº de páginas a mostrar (1-10; por defecto 10)")
    p.add_argument("--page-tries", type=int, default=3, help="Reintentos por página con otra IP de proxy si falla (por defecto 3)")
    p.add_argument("--delay", type=float, default=1.2, help="Pausa entre páginas para que se vea la grabación (s; por defecto 1.2)")
    p.add_argument("--hl", default="es", help="Idioma de Google (por defecto es)")
    p.add_argument("--resolve", action="store_true", help="Resolver también la URL final de cada enlace (directo, sin proxy; más lento)")
    p.add_argument("--snippets", action="store_true", help="Mostrar también el snippet de cada resultado")
    p.add_argument("--verbose", action="store_true", help="Mostrar mensajes técnicos internos (reintentos de proxy, refresco de cookies, etc.)")
    p.add_argument("--max-resolve-wait", type=float, default=10.0, help="Espera máxima del reto 'Verificando tu solicitud' al resolver (s)")
    p.add_argument("--timeout", type=float, default=20.0, help="Timeout de peticiones HTTP (s)")
    p.add_argument("--out-dir", default=str(SCRIPT_DIR / "demos"), help="Carpeta para guardar .log y .json (por defecto demos\\)")
    p.add_argument("--no-record", action="store_true", help="No guardar el archivo .log de la sesión")
    p.add_argument("--no-color", action="store_true", help="Quitar colores ANSI")
    # Opciones reenviadas al cliente HTTP
    p.add_argument("--proxy-file", default=None, help="Archivo de proxies (por defecto proxy.txt de la raíz)")
    p.add_argument("--proxy", default=None, help="Un proxy directo user:pass@host:port")
    p.add_argument("--no-proxy", action="store_true", help="Sin proxy (sale por la IP local)")
    p.add_argument("--proxy-mode", choices=["sticky", "rotating"], default="sticky", help="Modo DataImpulse (por defecto sticky)")
    p.add_argument("--proxy-country", default="es", help="País de salida DataImpulse (por defecto es)")
    p.add_argument("--proxy-attempts", type=int, default=5, help="IPs de proxy a probar por página (por defecto 5)")
    p.add_argument("--proxy-timeout", type=float, default=12.0, help="Timeout por intento de proxy (s)")
    p.add_argument("--proxy-session-prefix", default=None, help="Prefijo de sessid (opcional)")
    p.add_argument("--cookie-file", default=None, help="Archivo de cookies concreto (cookie_header.txt o cookies.json)")
    p.add_argument("--show-browser", action="store_true", help="Si hay que arrancar el micronavegador para cookies, mostrar la ventana")
    p.add_argument("--no-launch", action="store_true", help="No arrancar nunca el micronavegador (solo cookies guardadas/API)")
    p.add_argument("--keep-browser", action="store_true", help="No cerrar el micronavegador si lo arrancó la demo")
    p.add_argument("--startup-timeout", type=float, default=180.0, help="Espera máxima a las cookies del navegador (s)")
    p.add_argument("--exe", default=None, help="Ruta a micronavegador.exe (por defecto autodetecta)")
    p.add_argument("--bridge", default=g.BRIDGE_DEFAULT, help="URL de la API local del micronavegador")
    return p.parse_args(argv)


def build_client_args(a: argparse.Namespace, query: str) -> argparse.Namespace:
    gv: List[str] = [query, "--hl", a.hl, "--no-resolve", "--timeout", str(a.timeout),
                     "--max-resolve-wait", str(a.max_resolve_wait),
                     "--proxy-mode", a.proxy_mode, "--proxy-country", a.proxy_country,
                     "--proxy-attempts", str(a.proxy_attempts),
                     "--proxy-timeout", str(a.proxy_timeout),
                     "--startup-timeout", str(a.startup_timeout),
                     "--bridge", a.bridge]
    if a.proxy_file:
        gv += ["--proxy-file", a.proxy_file]
    if a.proxy:
        gv += ["--proxy", a.proxy]
    if a.no_proxy:
        gv += ["--no-proxy"]
    if a.proxy_session_prefix:
        gv += ["--proxy-session-prefix", a.proxy_session_prefix]
    if a.cookie_file:
        gv += ["--cookie-file", a.cookie_file]
    if a.show_browser:
        gv += ["--show-browser"]
    if a.no_launch:
        gv += ["--no-launch"]
    if a.keep_browser:
        gv += ["--keep-browser"]
    if a.exe:
        gv += ["--exe", a.exe]
    gargs = g.parse_args(gv)
    gargs.quiet = False
    return gargs


# ---------------------------------------------------------------------------
# Programa principal
# ---------------------------------------------------------------------------
def main(argv: Optional[List[str]] = None) -> int:
    a = parse_demo_args(argv)
    g.setup_console()
    if sys.stdout.isatty():
        enable_ansi()

    query = " ".join(a.query).strip()
    if not query:
        sys.stderr.write("La consulta está vacía.\n")
        return 2
    pages = max(1, min(int(a.pages), 10))
    if a.delay < 0:
        a.delay = 0.0

    use_color = (not a.no_color) and (not os.environ.get("NO_COLOR")) and sys.stdout.isatty()
    try:
        term_w = shutil.get_terminal_size((100, 30)).columns
    except Exception:
        term_w = 100
    width = max(84, min(int(term_w), 118))

    stamp = time.strftime("%Y%m%d_%H%M%S")
    out_dir = Path(a.out_dir)
    log_path: Optional[Path] = None if a.no_record else (out_dir / f"demo_10_paginas_{stamp}.log")
    json_path = out_dir / f"demo_10_paginas_{stamp}.json"
    rec = Recorder(log_path, use_color, width)

    gargs = build_client_args(a, query)

    # Log interno del módulo (reintentos de proxy, refresco de cookies, etc.):
    # oculto por defecto para que la grabación quede limpia; con --verbose se muestra.
    def hooked_log(msg: str, quiet: bool = False) -> None:
        if quiet or not a.verbose:
            return
        rec.emit(f"  · {msg}", DIM)

    orig_log = g.log

    def silent_log(msg: str, quiet: bool = False) -> None:
        return

    g.log = hooked_log if a.verbose else silent_log  # type: ignore[assignment]

    proc_holder: List[Optional[Any]] = [None]
    runtime: Dict[str, Any] = {"proc": None, "forwarder": None}
    exit_code = 1

    try:
        # ------------------------- Cabecera -------------------------
        rec.emit("")
        rec.emit("═" * width, CYAN)
        rec.emit("  GOOGLE SEARCH  ·  DEMO 10 PÁGINAS", BOLD + CYAN)
        rec.emit(f'  Consulta: "{query}"', BOLD + WHITE)
        rec.emit("  Resultados reales de Google, página a página (puestos 1-100)", DIM)
        rec.emit("  Transporte:  HTTP puro con requests + cookies del micronavegador (WebView2)", DIM)
        if not proxy_or_env(a):
            rec.emit("  Proxy:       sin proxy (IP local)", DIM)
        rec.emit("═" * width, CYAN)

        # ---------------- Proxy y cookies (fase previa) ----------------
        proxy_mgr = g.load_proxy_manager(gargs)
        if proxy_mgr is not None:
            pd = proxy_mgr.describe()
            rec.emit(
                f"  Proxy {pd.get('provider')} · {pd.get('entries')} entrada(s) · "
                f"país={pd.get('country') or 'aleatorio'} · modo={pd.get('mode')}",
                DIM,
            )
        else:
            rec.emit("  Sin proxy: peticiones por la IP local.", DIM)

        payload, proc_launched, bridge_available, cookie_file_path = g.ensure_cookies(
            gargs, proxy_mgr, runtime
        )
        proc_holder[0] = proc_launched
        header = g.cookie_header_from_payload(payload)
        cmap = g.cookie_map_from_payload(payload) or g.cookie_map_from_header(header)
        cookie_source_desc = (
            f"archivo ({cookie_file_path.name})" if cookie_file_path else f"API local ({gargs.bridge})"
        )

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

        # Si faltan cookies primadas (DV), obtenerlas con el navegador AHORA una
        # sola vez antes de empezar las peticiones HTTP (luego se guardan en
        # output\ y las siguientes ejecuciones no arrancan el navegador).
        if "DV" not in ctx["cmap"] and (not gargs.no_launch) and (not gargs.cookie_file):
            if not ctx["bridge_available"]:
                g.start_browser_for_cookies(ctx, gargs)
            if ctx["bridge_available"]:
                rec.emit("  Preparando cookies de sesión...", DIM)
                g.refresh_cookies_in_ctx(ctx, gargs)

        def mark(name: str) -> str:
            ok = name in ctx["cmap"] and bool(ctx["cmap"].get(name))
            return f"{name} {'✓' if ok else '✗'}"

        rec.emit(
            f"  Cookies: {cookie_source_desc} · "
            + " · ".join(mark(k) for k in ("SOCS", "NID", "DV", "AEC", "__Secure-STRP")),
            DIM,
        )
        if a.delay > 0:
            time.sleep(min(0.8, a.delay))

        # ---------------- Resolución directa (opcional) ----------------
        resolve_session = None
        resolve_headers: Dict[str, str] = {}
        if a.resolve:
            import requests  # import local para no cargar nada si no se resuelve enlaces

            resolve_session = requests.Session()
            resolve_session.trust_env = False
            resolve_session.proxies = {}
            resolve_headers = g.build_google_headers(ctx["header"], gargs.hl)
            resolve_headers.update(
                {
                    "Upgrade-Insecure-Requests": "1",
                    "Sec-Fetch-Site": "same-origin",
                    "Sec-Fetch-Mode": "navigate",
                    "Sec-Fetch-User": "?1",
                    "Sec-Fetch-Dest": "document",
                }
            )

        def resolve_link(item: Dict[str, str], page_url: str) -> Tuple[str, bool]:
            href = html_lib.unescape(item.get("href", ""))
            ref = page_url or (g.GOOGLE_BASE + "/")
            google_url = g.urljoin(ref, href) if href.startswith("/") else href
            try:
                if not resolve_session or not g.is_google_redirect(href):
                    return google_url, href.startswith("http")
                target = g.resolve_result_url(
                    resolve_session,
                    resolve_headers,
                    href,
                    ref,
                    timeout=gargs.timeout,
                    max_wait=gargs.max_resolve_wait,
                )
                if target:
                    return target, True
            except Exception:
                pass
            return google_url, False

        # --------------------- Bucle de páginas ---------------------
        all_results: List[Dict[str, Any]] = []
        pages_ok = 0
        stop_reason: Optional[str] = None
        total_t0 = time.time()

        for page_no in range(1, pages + 1):
            if page_no > 1 and a.delay > 0:
                time.sleep(a.delay)

            start = (page_no - 1) * 10
            is_first = page_no == 1
            gbv = is_first
            extra: Optional[Dict[str, str]] = None if is_first else {"udm": g.DEEP_UDM}
            mode_label = "gbv=1" if is_first else f"udm={g.DEEP_UDM}"
            label = f"{mode_label} start={start}"

            # URL visible (sin mostrar parámetros internos de la técnica)
            shown_params = f"q={quote_plus(query)}&hl={quote_plus(gargs.hl)}"
            if not is_first:
                shown_params += f"&start={start}"
            shown_url = f"{g.GOOGLE_BASE}/search?{shown_params}"
            rank_from = start + 1
            rank_to = start + 10

            rec.emit("")
            rec.emit("─" * width, BLUE)
            rec.emit(
                f"  PÁGINA {page_no} / {pages}   ·   puestos {rank_from}-{rank_to}",
                BOLD + YELLOW,
            )
            rec.emit(f"  GET {shown_url}", DIM)
            rec.emit("─" * width, BLUE)

            t0 = time.time()
            kind, items, resp = "no_results", [], None
            for try_no in range(max(1, int(a.page_tries))):
                slot = f"p{start}" if try_no == 0 else f"p{start}r{try_no}"
                try:
                    kind, items, resp = g.fetch_search_page(
                        ctx, gargs, query, extra, gbv, start, label, proxy_slot=slot
                    )
                except Exception as exc:
                    rec.emit(f"  ✗ Error inesperado: {type(exc).__name__}: {exc}", RED)
                    stop_reason = "error"
                    break
                if kind == "ok" and items:
                    break
                if proxy_mgr is not None and try_no + 1 < max(1, int(a.page_tries)):
                    rec.emit("  ↻ Reintentando la página...", DIM)
                    time.sleep(0.4)
                else:
                    break
            elapsed = time.time() - t0
            if stop_reason == "error":
                break

            status = resp.status_code if resp is not None else "---"
            size_bytes = len(resp.content) if resp is not None else 0
            page_url = resp.url if resp is not None else ""

            if kind == "ok" and items:
                pages_ok += 1
                rec.emit(
                    f"  ✓ HTTP {status}  ·  {fmt_kb(size_bytes)}  ·  {elapsed:.2f} s  ·  "
                    f"{len(items)} resultados",
                    GREEN,
                )
                rec.emit("")
                for pos, it in enumerate(items):
                    rank = start + pos + 1
                    title = fit(it.get("title", "(sin título)"), width - 10)
                    rec.emit(f"  {rank:>3}. {title}", BOLD)
                    if a.resolve:
                        final_url, ok_res = resolve_link(it, page_url)
                        suffix = "" if ok_res else "  [sin resolver]"
                        rec.emit(f"       → {fit(final_url, width - 12)}{suffix}", CYAN)
                    else:
                        disp = clean_text(it.get("display_url", ""))
                        if disp:
                            rec.emit(f"       {fit(disp, width - 10)}", DIM)
                    if a.snippets:
                        sn = clean_text(it.get("snippet", ""))
                        if sn:
                            rec.emit(f"       {fit(sn, width - 10)}", DIM)
                    all_results.append(
                        {
                            "rank": rank,
                            "title": it.get("title", ""),
                            "display_url": it.get("display_url", ""),
                            "snippet": it.get("snippet", ""),
                            "href": it.get("href", ""),
                            "page": page_no,
                        }
                    )
                rec.emit("")
                rec.emit(
                    f"  ── Página {page_no}: {len(items)} resultados  ·  "
                    f"acumulado {len(all_results)}  ·  {elapsed:.2f} s",
                    MAGENTA,
                )
            else:
                rec.emit(
                    f"  ✗ HTTP {status}  ·  sin resultados  ·  {elapsed:.2f} s",
                    RED,
                )
                rec.emit(f"     url final: {fit(page_url or '(desconocida)', width - 14)}", DIM)
                stop_reason = kind
                break

        total_elapsed = time.time() - total_t0

        # ------------------------- Resumen -------------------------
        rec.emit("")
        rec.emit("═" * width, CYAN)
        rec.emit("  RESUMEN DE LA DEMO", BOLD + CYAN)
        rec.emit(f"  Páginas obtenidas : {pages_ok} / {pages}", WHITE)
        rec.emit(f"  Resultados        : {len(all_results)}", BOLD + GREEN)
        rec.emit(f"  Peticiones HTTP   : {ctx['requests_made']}", WHITE)
        rec.emit(f"  Tiempo total      : {fmt_secs(total_elapsed)}", WHITE)
        if stop_reason:
            friendly = {
                "login_required": "inicio de sesión requerido",
                "no_results": "sin más resultados",
                "consent": "consentimiento de cookies",
                "sorry": "bloqueo temporal de Google",
                "rate_limited": "demasiadas peticiones",
                "challenge_js": "bloqueo temporal de Google",
                "network_error": "error de red",
                "error": "error inesperado",
            }.get(stop_reason)
            if friendly is None and stop_reason.startswith("blocked:"):
                friendly = "bloqueo temporal de Google"
            rec.emit(
                f"  Motivo de parada  : {friendly or 'incidencia técnica'}",
                YELLOW if stop_reason != "error" else RED,
            )
        if pages_ok == 10 and len(all_results) < 100:
            rec.emit("  Nota: Google corta el total real en ~93-100 resultados (la página 10 suele traer 3-4).", DIM)
        rec.emit("═" * width, CYAN)

        if all_results:
            exit_code = 0
        else:
            exit_code = 1

        # Si las cookies se renovaron con el navegador (o se obtuvieron ahora),
        # guardarlas en output\ para que las próximas ejecuciones vayan directas.
        try:
            if ("ctx" in locals()) and (not gargs.cookie_file) and (
                ctx.get("refreshed", 0) > 0 or (bridge_available and cookie_file_path is None)
            ):
                saved_payload = dict(ctx["payload"])
                saved_payload["cookie_header"] = ctx["header"]
                saved_payload["count"] = len(ctx["cookie_map"])
                saved_payload["cookies"] = [
                    {"name": k, "value": v} for k, v in ctx["cookie_map"].items()
                ]
                g.save_cookie_files(g.DEFAULT_OUTPUT_DIR, saved_payload)
                try:
                    shown_dir = g.DEFAULT_OUTPUT_DIR.resolve().relative_to(SCRIPT_DIR.resolve())
                except Exception:
                    shown_dir = g.DEFAULT_OUTPUT_DIR
                rec.emit(f"  Cookies renovadas guardadas en: {shown_dir}", DIM)
        except Exception:
            pass

    except KeyboardInterrupt:
        rec.emit("\n  Cancelado por el usuario (Ctrl+C).", YELLOW)
        exit_code = 130
    except RuntimeError as exc:
        rec.emit("")
        rec.emit(f"  ERROR: {exc}", RED)
        exit_code = 1
    except Exception as exc:
        rec.emit("")
        rec.emit(f"  ERROR inesperado: {type(exc).__name__}: {exc}", RED)
        exit_code = 1
    finally:
        # Guardar JSON (si se llegó a construir)
        try:
            if "all_results" in locals():
                out_dir.mkdir(parents=True, exist_ok=True)
                summary = {
                    "demo": "10 paginas Google Search sin login",
                    "query": query,
                    "hl": gargs.hl,
                    "pages_requested": pages,
                    "pages_ok": pages_ok,
                    "results_count": len(all_results),
                    "elapsed_seconds": round(total_elapsed, 2) if "total_elapsed" in locals() else None,
                    "stop_reason": stop_reason if "stop_reason" in locals() else None,
                    "proxy": (
                        proxy_mgr.describe() if ("proxy_mgr" in locals() and proxy_mgr is not None) else {"enabled": False}
                    ),
                    "cookie_source": cookie_source_desc if "cookie_source_desc" in locals() else None,
                    "cookie_names": sorted(ctx["cmap"].keys()) if "ctx" in locals() else [],
                    "requests_made": ctx["requests_made"] if "ctx" in locals() else 0,
                    "results": all_results,
                }
                json_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
                rec.emit("")

                def shown(p: Path) -> str:
                    try:
                        return str(p.resolve().relative_to(SCRIPT_DIR.resolve()))
                    except Exception:
                        return str(p)

                rec.emit(f"  JSON guardado      : {shown(json_path)}", DIM)
                if rec.log_path is not None:
                    rec.emit(f"  Grabación (.log)   : {shown(rec.log_path)}", DIM)
        except Exception:
            pass

        # Cerrar navegador lanzado (solo se usó para cookies)
        try:
            launched_now = proc_holder[0] or runtime.get("proc")
            if launched_now is not None and not gargs.keep_browser:
                g.log = orig_log  # type: ignore[assignment]
                rec.emit("  Cerrando navegador auxiliar...", DIM)
                g.stop_runtime_browser(runtime)
            else:
                fwd = runtime.get("forwarder")
                if fwd is not None:
                    try:
                        fwd.stop()
                    except Exception:
                        pass
        except Exception:
            pass
        try:
            g.log = orig_log  # type: ignore[assignment]
        except Exception:
            pass
        rec.close()

    return exit_code


def proxy_or_env(a: argparse.Namespace) -> bool:
    if a.no_proxy:
        return False
    if a.proxy or a.proxy_file:
        return True
    if os.environ.get("DATAIMPULSE_PROXY") or os.environ.get("PROXY_URL"):
        return True
    for p in (SCRIPT_DIR / "proxy.txt", SCRIPT_DIR / "config" / "proxy.txt"):
        if p.is_file():
            return True
    return False


if __name__ == "__main__":
    raise SystemExit(main())

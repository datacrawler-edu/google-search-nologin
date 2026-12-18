#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Modo estable con proxy: obtiene las 10 páginas de Google usando la estrategia
que dio mejor resultado en las pruebas:

  1. Una MISMA IP sticky (un solo sessid de DataImpulse) para toda la sesión:
     el micronavegador obtiene/renueva las cookies por esa IP y las 10 páginas
     HTTP salen también por esa misma IP.
  2. El micronavegador se lanza con un PERFIL NUEVO (copia temporal del .exe)
     para no arrastrar cookies/perfil flagrados; solo se usa para las cookies.
  3. Las páginas se piden por HTTP puro con curl_cffi (impersonate=chrome),
     secuencialmente y con una pequeña pausa.
  4. Si el navegador cae en /sorry, se prueba otra IP sticky (otro sessid).
     Si una página falla (reto, login o bloqueo), se rota la sesión completa:
     nueva IP sticky + nuevo perfil de navegador + cookies nuevas.

Uso (desde la raíz del paquete):
    python cliente\\modo_estable.py "rust webview2"
    python cliente\\modo_estable.py "docker compose" --delay 0.5 --browser-tries 10
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import google_http_search as g  # noqa: E402

try:
    from curl_cffi import requests as creq  # type: ignore
except Exception:
    creq = None

BRIDGE = g.BRIDGE_DEFAULT


def kill_browsers() -> None:
    if sys.platform == "win32":
        os.system("taskkill /IM micronavegador.exe /F >NUL 2>NUL")
    time.sleep(0.35)


def browser_get_cookies(
    exe_src: Path, upstream_url: str, query: str, hl: str, timeout: float = 35.0
) -> Tuple[Tuple[Dict[str, Any], str, bool], bool]:
    """
    Lanza una copia temporal del micronavegador (perfil nuevo) por el túnel
    proxy `upstream_url`, espera cookies esenciales y hace que visite la
    búsqueda. Devuelve ((payload, url_final, ok_sin_sorry), hubo_api).
    """
    tmp_base = Path(tempfile.gettempdir()) / "micronavegador"
    tmp_base.mkdir(parents=True, exist_ok=True)
    tmpdir = Path(tempfile.mkdtemp(prefix="mn_estable_", dir=str(tmp_base)))
    exe = tmpdir / "micronavegador.exe"
    shutil.copy2(exe_src, exe)
    fwd = None
    proc = None
    try:
        fwd = g.LocalProxyForwarder(upstream_url, quiet=True)
        env = os.environ.copy()
        env["MICRONAV_PROXY_SERVER"] = f"http://127.0.0.1:{fwd.port}"
        proc = g.launch_micro_browser(exe, headless=True, env=env)
        deadline = time.time() + timeout
        got: Optional[Dict[str, Any]] = None
        while time.time() < deadline:
            if proc.poll() is not None:
                break
            try:
                p = g.fetch_cookies_bridge(BRIDGE, timeout=2.0)
                cm = g.cookie_map_from_payload(p)
                if all(k in cm and cm[k] for k in g.ESSENTIAL_COOKIES):
                    got = p
                    break
            except Exception:
                pass
            time.sleep(0.35)
        if got is None:
            return ({}, "", False), False
        payload = g.refresh_cookies_via_browser(BRIDGE, query, hl, quiet=True)
        try:
            st = g.bridge_get_json(BRIDGE, "/status", timeout=2.0)
            final_url = st.get("url", "") or ""
        except Exception:
            final_url = ""
        ok = ("/sorry/" not in final_url) and ("google.com/search" in final_url)
        return (payload, final_url, ok), True
    finally:
        if proc is not None:
            try:
                g.kill_process_tree(proc)
            except Exception:
                pass
        if fwd is not None:
            try:
                fwd.stop()
            except Exception:
                pass
        kill_browsers()
        shutil.rmtree(tmpdir, ignore_errors=True)


def browser_get_cookies_direct(
    exe_src: Path, query: str, hl: str, timeout: float = 30.0
) -> Tuple[Dict[str, Any], str, bool]:
    """Cookies con copia temporal del micronavegador (perfil nuevo) SIN proxy."""
    tmp_base = Path(tempfile.gettempdir()) / "micronavegador"
    tmp_base.mkdir(parents=True, exist_ok=True)
    tmpdir = Path(tempfile.mkdtemp(prefix="mn_estable_dir_", dir=str(tmp_base)))
    exe = tmpdir / "micronavegador.exe"
    shutil.copy2(exe_src, exe)
    proc = None
    try:
        proc = g.launch_micro_browser(exe, headless=True, env=None)
        deadline = time.time() + timeout
        got: Optional[Dict[str, Any]] = None
        while time.time() < deadline:
            if proc.poll() is not None:
                break
            try:
                p = g.fetch_cookies_bridge(BRIDGE, timeout=2.0)
                cm = g.cookie_map_from_payload(p)
                if all(k in cm and cm[k] for k in g.ESSENTIAL_COOKIES):
                    got = p
                    break
            except Exception:
                pass
            time.sleep(0.35)
        if got is None:
            return {}, "", False
        payload = g.refresh_cookies_via_browser(BRIDGE, query, hl, quiet=True)
        try:
            st = g.bridge_get_json(BRIDGE, "/status", timeout=2.0)
            final_url = st.get("url", "") or ""
        except Exception:
            final_url = ""
        ok = ("/sorry/" not in final_url) and ("google.com/search" in final_url)
        return payload, final_url, ok
    finally:
        if proc is not None:
            try:
                g.kill_process_tree(proc)
            except Exception:
                pass
        kill_browsers()
        shutil.rmtree(tmpdir, ignore_errors=True)


def fetch_page_curl(header: str, query: str, hl: str, page: int, proxy_url: str, timeout: float) -> Dict[str, Any]:
    params: Dict[str, str] = {"q": query, "hl": hl}
    if page == 1:
        params["gbv"] = "1"
    else:
        params["udm"] = str(g.DEEP_UDM)
        params["start"] = str((page - 1) * 10)
    t0 = time.perf_counter()
    try:
        s = creq.Session(impersonate="chrome")
        try:
            r = s.get(
                g.GOOGLE_BASE + "/search",
                params=params,
                headers={
                    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                    "Accept-Language": g.accept_language_for(hl),
                    "Cookie": header,
                },
                proxies={"http": proxy_url, "https": proxy_url},
                timeout=timeout,
                allow_redirects=True,
            )
        finally:
            s.close()
        dt = time.perf_counter() - t0
        kind, results = g.parse_google_response(r.text, str(r.url), r.status_code)
        rank0 = (page - 1) * 10
        items = [
            {
                "rank": rank0 + idx + 1,
                "title": it.get("title", ""),
                "display_url": it.get("display_url", ""),
                "snippet": it.get("snippet", ""),
                "href": it.get("href", ""),
            }
            for idx, it in enumerate(results)
        ] if (kind == "ok" and results) else []
        return {
            "ok": kind == "ok" and bool(results),
            "status": r.status_code,
            "kind": kind,
            "n": len(results),
            "bytes": len(r.content),
            "seconds": round(dt, 3),
            "final_url": str(r.url)[:160],
            "items": items,
        }
    except Exception as exc:
        return {
            "ok": False,
            "status": 0,
            "kind": "network_error",
            "n": 0,
            "bytes": 0,
            "seconds": round(time.perf_counter() - t0, 3),
            "final_url": "",
            "items": [],
            "error": f"{type(exc).__name__}: {str(exc)[:120]}",
        }


def main() -> int:
    ap = argparse.ArgumentParser(description="Conseguir 10 páginas de Google de forma estable con el proxy")
    ap.add_argument("query", nargs="+", help="Consulta (entre comillas)")
    ap.add_argument("--pages", type=int, default=10)
    ap.add_argument("--hl", default="es")
    ap.add_argument("--delay", type=float, default=0.5, help="Pausa entre páginas (s)")
    ap.add_argument("--timeout", type=float, default=15.0)
    ap.add_argument("--browser-tries", type=int, default=10, help="IPs sticky a probar con el navegador si da /sorry")
    ap.add_argument("--direct-tries", type=int, default=3, help="Intentos con navegador directo (sin proxy) si el proxy da /sorry en todos")
    ap.add_argument("--no-direct-fallback", action="store_true", help="Desactivar el fallback de obtener cookies con navegador directo")
    ap.add_argument("--ip-tries", type=int, default=8, help="IPs sticky a probar para las páginas si las cookies vinieron del navegador directo")
    ap.add_argument("--session-tries", type=int, default=3, help="Sesiones completas (IP+perfil nuevos) si falla una página")
    ap.add_argument("--proxy-file", default=None)
    ap.add_argument("--proxy-country", default="es")
    ap.add_argument("--save-cookies", action="store_true", help="Guardar cookies de la sesión ganadora en output/")
    ap.add_argument("--out-dir", default=str(g.DEFAULT_OUTPUT_DIR / "modo_estable"), help="Carpeta para el JSON de resultado")
    ap.add_argument("--quiet", action="store_true")
    a = ap.parse_args()
    g.setup_console()
    if creq is None:
        print("ERROR: curl_cffi no instalado (python -m pip install curl_cffi)")
        return 1
    query = " ".join(a.query).strip()
    pages = max(1, min(10, a.pages))
    gargs = g.parse_args(["stable", "--hl", a.hl, "--proxy-mode", "sticky", "--proxy-country", a.proxy_country])
    if a.proxy_file:
        gargs.proxy_file = a.proxy_file
    pm = g.load_proxy_manager(gargs)
    if pm is None:
        print("ERROR: sin proxy configurado")
        return 1
    exe_src = g.find_browser_exe(None)
    if exe_src is None:
        print("ERROR: no se encontró micronavegador.exe")
        return 1

    stamp = time.strftime("%Y%m%d_%H%M%S")
    run_tag = f"est{stamp[6:]}"
    sessions_log: List[Dict[str, Any]] = []
    final_rows: List[Dict[str, Any]] = []
    success = False
    saved_header: Optional[str] = None
    saved_payload: Optional[Dict[str, Any]] = None
    winner_ip: Optional[str] = None

    t_all = time.perf_counter()
    for sess in range(1, max(1, a.session_tries) + 1):
        if not a.quiet:
            print(f"\n=== Sesión {sess}/{a.session_tries} · '{query}' ===", flush=True)
        # 1) Encontrar IP sticky limpia para el navegador
        clean_proxy_url: Optional[str] = None
        cookies: Optional[Dict[str, Any]] = None
        tries_used = 0
        for attempt in range(max(1, a.browser_tries)):
            tries_used += 1
            cand_url = pm.url_for(f"{run_tag}s{sess}", attempt, force_sticky=True)
            t0 = time.perf_counter()
            (payload, final_url, ok), api_ok = browser_get_cookies(exe_src, cand_url, query, a.hl, timeout=35.0)
            cm = g.cookie_map_from_payload(payload)
            if not a.quiet:
                print(
                    f"  Navegador intento {attempt + 1}/{a.browser_tries}: "
                    f"{'OK' if ok else ('sin API' if not api_ok else 'bloqueada')} "
                    f"({time.perf_counter() - t0:.1f}s) cookies={','.join(sorted(cm.keys()))}",
                    flush=True,
                )
            if ok:
                clean_proxy_url = cand_url
                cookies = payload
                break
            time.sleep(0.25)

        sess_info: Dict[str, Any] = {
            "session": sess,
            "browser_tries": tries_used,
            "browser_ok": cookies is not None,
            "pages_ok": 0,
            "pages": [],
        }
        sessions_log.append(sess_info)

        # Fallback: si el navegador por proxy no encontró IP limpia, probar
        # navegador directo (solo para cookies) y luego buscar IP sticky limpia
        # para las páginas HTTP con esas cookies frescas.
        cookies_direct = False
        if cookies is None and sess == 1 and not a.no_direct_fallback:
            for dt in range(max(1, a.direct_tries)):
                t0 = time.perf_counter()
                payload, final_url, ok = browser_get_cookies_direct(exe_src, query, a.hl, timeout=30.0)
                cm = g.cookie_map_from_payload(payload)
                if not a.quiet:
                    print(
                        f"  Navegador directo intento {dt + 1}/{a.direct_tries}: "
                        f"{'OK' if ok else 'bloqueada'} ({time.perf_counter() - t0:.1f}s) "
                        f"cookies={','.join(sorted(cm.keys()))}",
                        flush=True,
                    )
                if ok:
                    cookies = payload
                    cookies_direct = True
                    break
                time.sleep(0.25)

        if cookies is None:
            sess_info["error"] = "no se encontró IP limpia para el navegador"
            continue

        header = g.cookie_header_from_payload(cookies)
        rows: List[Dict[str, Any]] = []
        all_ok = True

        if cookies_direct:
            # Elegir IP sticky limpia probando la página 1 con estas cookies
            chosen: Optional[str] = None
            first_res: Optional[Dict[str, Any]] = None
            for ip_att in range(max(1, a.ip_tries)):
                cand = pm.url_for(f"{run_tag}s{sess}ip", ip_att, force_sticky=True)
                r = fetch_page_curl(header, query, a.hl, 1, cand, a.timeout)
                if not a.quiet:
                    print(f"  Buscar IP para páginas, intento {ip_att + 1}/{a.ip_tries}: {r['kind']}", flush=True)
                if r["ok"]:
                    chosen = cand
                    first_res = r
                    break
                time.sleep(0.2)
            if chosen is None or first_res is None:
                sess_info["error"] = "cookies directas OK pero ninguna IP de proxy dio resultados"
                continue
            clean_proxy_url = chosen
            first_res = dict(first_res)
            first_res["page"] = 1
            rows.append(first_res)
            if not a.quiet:
                print(
                    f"  Página  1/{pages}: {first_res['kind']:<13} HTTP {first_res['status']:>3} "
                    f"{first_res['seconds']:.2f}s · {first_res['n']} resultados",
                    flush=True,
                )
            start_page = 2
        else:
            start_page = 1

        # 2) Pedir las páginas por HTTP con curl_cffi por la MISMA IP sticky
        for page in range(start_page, pages + 1):
            if rows and a.delay > 0:
                time.sleep(a.delay)
            elif page > 1 and a.delay > 0:
                time.sleep(a.delay)
            r = fetch_page_curl(header, query, a.hl, page, clean_proxy_url, a.timeout)
            r["page"] = page
            rows.append(r)
            if not a.quiet:
                snippet = ""
                if r["ok"]:
                    snippet = f" · {r['n']} resultados"
                print(
                    f"  Página {page:>2}/{pages}: {r['kind']:<13} HTTP {r['status']:>3} "
                    f"{r['seconds']:.2f}s{snippet}",
                    flush=True,
                )
            if not r["ok"]:
                all_ok = False
                break
        sess_info["pages"] = rows
        sess_info["pages_ok"] = sum(1 for r in rows if r["ok"])
        sess_info["cookies_direct"] = cookies_direct
        if all_ok and len(rows) == pages:
            success = True
            final_rows = rows
            saved_header = header
            saved_payload = cookies
            winner_ip = clean_proxy_url
            break
        if not a.quiet:
            bad = [r for r in rows if not r["ok"]]
            print(
                f"  Sesión fallida en página {bad[0]['page'] if bad else '?'} ({bad[0]['kind'] if bad else '?'}); "
                "rotando sesión completa (nueva IP + perfil nuevo)...",
                flush=True,
            )
        time.sleep(0.4)

    total_elapsed = time.perf_counter() - t_all
    out_dir = Path(a.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / f"modo_estable_{stamp}.json"
    all_results = [item for row in final_rows for item in row.get("items", [])]
    result = {
        "timestamp": stamp,
        "query": query,
        "hl": a.hl,
        "pages_requested": pages,
        "success": success,
        "pages_ok": len(final_rows),
        "results_count": len(all_results),
        "elapsed_seconds": round(total_elapsed, 2),
        "proxy": pm.describe(),
        "strategy": "same sticky IP for browser cookies + all HTTP pages, fresh temp profile, curl_cffi chrome",
        "sessions": sessions_log,
        "results": all_results,
    }
    out_path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")

    if saved_payload is not None and a.save_cookies:
        saved = dict(saved_payload)
        saved["cookie_header"] = saved_header or g.cookie_header_from_payload(saved_payload)
        cm = g.cookie_map_from_payload(saved_payload)
        saved["count"] = len(cm)
        saved["cookies"] = [{"name": k, "value": v} for k, v in cm.items()]
        g.save_cookie_files(g.DEFAULT_OUTPUT_DIR, saved)
        if not a.quiet:
            print(f"Cookies de la sesión ganadora guardadas en: {g.DEFAULT_OUTPUT_DIR}", flush=True)

    print("\n" + "=" * 96)
    if success:
        print(f"ÉXITO: {len(final_rows)}/{pages} páginas · {len(all_results)} resultados por HTTP (curl_cffi) · {total_elapsed:.1f}s total")
        print(f"  Sesiones usadas: {len(sessions_log)} · intentos de navegador en la última: {sessions_log[-1]['browser_tries']}")
        print(f"  Cookies: {', '.join(sorted(g.cookie_map_from_payload(saved_payload or {}).keys()))}")
    else:
        print(f"FALLÓ tras {len(sessions_log)} sesión(es) · {total_elapsed:.1f}s · revisa {out_path}")
    print(f"  JSON: {out_path}")
    return 0 if success else 1


if __name__ == "__main__":
    raise SystemExit(main())

#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Experimento local (para el vendedor, NO va en el paquete):
prueba estrategias de sesión con el proxy para conseguir las 10 páginas de
forma estable, comparando:

  - same_ip:      el micronavegador obtiene/renueva cookies por una IP sticky
                  y las 10 páginas HTTP salen por ESA MISMA IP sticky.
  - separate_ip:  el navegador usa una IP sticky y cada página HTTP usa otra IP
                  sticky distinta (comportamiento actual del cliente).
  - rotating:     el navegador usa una IP sticky y las páginas salen por el
                  modo rotating del proxy (IP distinta por conexión).

Clientes HTTP soportados: curl (curl_cffi impersonate=chrome) y requests.
Si el navegador cae en /sorry con una IP, se prueba otra IP sticky nueva
(hasta --browser-tries) para encontrar una sesión limpia.

Uso:
    python test_proxy_estable.py --strategy same_ip --client curl --trials 2
    python test_proxy_estable.py --strategy separate_ip --client requests --trials 2
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import google_http_search as g  # noqa: E402
import requests  # noqa: E402

try:
    from curl_cffi import requests as creq  # type: ignore
except Exception:
    creq = None

BRIDGE = g.BRIDGE_DEFAULT


# ---------------------------------------------------------------------------
# Navegador auxiliar: obtener cookies por una IP sticky concreta
# ---------------------------------------------------------------------------
def stop_browser(proc: Optional[Any], fwd: Optional[Any]) -> None:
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
    time.sleep(0.5)


def browser_refresh_via_sticky_ip(exe: Path, upstream_url: str, query: str, hl: str, timeout: float = 45.0) -> Tuple[Dict[str, Any], str, bool]:
    """
    Lanza el micronavegador headless con túnel hacia `upstream_url`, hace que
    visite una búsqueda real y devuelve (payload_cookies, url_final_navegador,
    ok_sin_sorry). Cierra el navegador al terminar.
    """
    fwd = g.LocalProxyForwarder(upstream_url, quiet=True)
    env = os.environ.copy()
    env["MICRONAV_PROXY_SERVER"] = f"http://127.0.0.1:{fwd.port}"
    proc = None
    try:
        proc = g.launch_micro_browser(exe, headless=True, env=env)
        # Esperar API y cookies esenciales
        deadline = time.time() + timeout
        got_payload: Optional[Dict[str, Any]] = None
        while time.time() < deadline:
            if proc.poll() is not None:
                break
            try:
                p = g.fetch_cookies_bridge(BRIDGE, timeout=2.0)
                cmap = g.cookie_map_from_payload(p)
                if all(k in cmap and cmap[k] for k in g.ESSENTIAL_COOKIES):
                    got_payload = p
                    break
            except Exception:
                pass
            time.sleep(0.4)
        if got_payload is None:
            return {}, "", False
        # Navegar a una búsqueda real para primar DV/NID/SOCS
        payload = g.refresh_cookies_via_browser(BRIDGE, query, hl, quiet=True)
        try:
            st = g.bridge_get_json(BRIDGE, "/status", timeout=2.0)
            final_url = st.get("url", "") or ""
        except Exception:
            final_url = ""
        ok = ("/sorry/" not in final_url) and ("google.com/search" in final_url)
        return payload, final_url, ok
    finally:
        stop_browser(proc, fwd)


def browser_refresh_direct(exe: Path, query: str, hl: str, timeout: float = 30.0) -> Tuple[Dict[str, Any], str, bool]:
    """
    Igual que browser_refresh_via_sticky_ip pero el navegador sale SIN proxy
    (IP local directa): solo se usa para obtener cookies frescas y limpias.
    """
    proc = None
    try:
        proc = g.launch_micro_browser(exe, headless=True, env=None)
        deadline = time.time() + timeout
        got_payload: Optional[Dict[str, Any]] = None
        while time.time() < deadline:
            if proc.poll() is not None:
                break
            try:
                p = g.fetch_cookies_bridge(BRIDGE, timeout=2.0)
                cmap = g.cookie_map_from_payload(p)
                if all(k in cmap and cmap[k] for k in g.ESSENTIAL_COOKIES):
                    got_payload = p
                    break
            except Exception:
                pass
            time.sleep(0.35)
        if got_payload is None:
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
        stop_browser(proc, None)
        close_any_browser()


def close_any_browser() -> None:
    """Asegura que no queda un micronavegador abierto antes de cada prueba."""
    if sys.platform == "win32":
        os.system("taskkill /IM micronavegador.exe /F >NUL 2>NUL")
    time.sleep(0.4)


# ---------------------------------------------------------------------------
# Peticiones HTTP
# ---------------------------------------------------------------------------
def page_params(query: str, hl: str, page: int) -> Dict[str, str]:
    p: Dict[str, str] = {"q": query, "hl": hl}
    if page == 1:
        p["gbv"] = "1"
    else:
        p["udm"] = str(g.DEEP_UDM)
        p["start"] = str((page - 1) * 10)
    return p


def fetch_page(client: str, header: str, query: str, hl: str, page: int, proxy_url: str, timeout: float) -> Dict[str, Any]:
    params = page_params(query, hl, page)
    t0 = time.perf_counter()
    try:
        if client == "requests":
            s = requests.Session()
            try:
                s.trust_env = False
                s.proxies.update({"http": proxy_url, "https": proxy_url})
                r = s.get(
                    g.GOOGLE_BASE + "/search",
                    params=params,
                    headers={
                        "User-Agent": g.DEFAULT_UA,
                        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                        "Accept-Language": g.accept_language_for(hl),
                        "Cookie": header,
                    },
                    timeout=timeout,
                    allow_redirects=True,
                )
            finally:
                s.close()
        else:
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
        return {
            "ok": kind == "ok" and bool(results),
            "status": r.status_code,
            "kind": kind,
            "n": len(results),
            "bytes": len(r.content),
            "seconds": round(dt, 3),
            "final_url": str(r.url)[:140],
            "error": "",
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
            "error": f"{type(exc).__name__}: {str(exc)[:120]}",
        }


# ---------------------------------------------------------------------------
# Un ensayo completo (10 páginas)
# ---------------------------------------------------------------------------
def run_trial(
    strategy: str,
    client: str,
    query: str,
    hl: str,
    pm: g.ProxyManager,
    trial_no: int,
    pages: int,
    delay: float,
    timeout: float,
    browser_tries: int,
    verbose: bool,
    browser_mode: str = "proxy",
) -> Dict[str, Any]:
    close_any_browser()
    started = time.perf_counter()

    # 1) Encontrar una IP sticky limpia para el navegador (cookies primadas)
    # Cada intento usa una copia temporal del .exe con PERFIL NUEVO (sin cookies
    # viejas flagradas) y una IP sticky distinta.
    chosen_group = f"t{trial_no}-{int(time.time()) % 100000}"
    browser_slot = f"{chosen_group}b"
    clean_proxy_url: Optional[str] = None
    cookies_payload: Optional[Dict[str, Any]] = None
    browser_attempts: List[Dict[str, Any]] = []
    src_exe = g.find_browser_exe(None)
    if src_exe is None:
        raise RuntimeError("No se encontró micronavegador.exe")
    tmp_base = Path(tempfile.gettempdir()) / "micronavegador"
    tmp_base.mkdir(parents=True, exist_ok=True)
    for attempt in range(browser_tries):
        slot = browser_slot
        cand_url = pm.url_for(slot, attempt, force_sticky=True)
        tmpdir = Path(tempfile.mkdtemp(prefix=f"mn_trial{trial_no}_{attempt}_", dir=str(tmp_base)))
        exe_tmp = tmpdir / "micronavegador.exe"
        shutil.copy2(src_exe, exe_tmp)
        t0 = time.perf_counter()
        try:
            if browser_mode == "direct":
                payload, final_url, ok = browser_refresh_direct(exe_tmp, query, hl, timeout=30.0)
            else:
                payload, final_url, ok = browser_refresh_via_sticky_ip(exe_tmp, cand_url, query, hl, timeout=45.0)
        finally:
            close_any_browser()
            shutil.rmtree(tmpdir, ignore_errors=True)
        cmap = g.cookie_map_from_payload(payload)
        browser_attempts.append(
            {
                "attempt": attempt,
                "seconds": round(time.perf_counter() - t0, 2),
                "ok": ok,
                "final_url": final_url[:140],
                "cookies": sorted(cmap.keys()),
            }
        )
        if verbose:
            print(
                f"    navegador intento {attempt + 1}/{browser_tries}: ok={ok} "
                f"({round(time.perf_counter() - t0, 1)}s) url={final_url[:95]} cookies={sorted(cmap.keys())}",
                flush=True,
            )
        if ok:
            if browser_mode == "direct":
                # El navegador directo no usó proxy; elegir una IP sticky para las páginas
                clean_proxy_url = pm.url_for(f"{chosen_group}p", 0, force_sticky=True)
            else:
                clean_proxy_url = cand_url
            cookies_payload = payload
            break
        time.sleep(0.3)

    result: Dict[str, Any] = {
        "trial": trial_no,
        "strategy": strategy,
        "client": client,
        "query": query,
        "browser_mode": browser_mode,
        "pages_requested": pages,
        "browser_attempts": browser_attempts,
        "browser_ok": cookies_payload is not None,
        "pages": [],
        "pages_ok": 0,
        "completed_10": False,
        "seconds": None,
    }
    if cookies_payload is None:
        result["seconds"] = round(time.perf_counter() - started, 2)
        return result

    header = g.cookie_header_from_payload(cookies_payload)
    assert clean_proxy_url is not None

    # 2) Preparar URL(s) de proxy para las páginas HTTP
    if strategy == "same_ip":
        page_urls = [clean_proxy_url] * pages
    elif strategy == "separate_ip":
        page_urls = [
            pm.url_for(f"{chosen_group}p{p}", 0, force_sticky=True) for p in range(1, pages + 1)
        ]
    elif strategy == "rotating":
        # Mismo gateway sin sessid -> rotating por conexión
        rot = g.ProxyManager(pm.entries, country=pm.country, mode="rotating", prefix=pm.prefix)
        url_rot = rot.url_for("rot", 0)
        page_urls = [url_rot] * pages
    else:
        raise ValueError(strategy)

    # 3) Pedir las páginas en secuencia por HTTP (sin navegador)
    page_rows: List[Dict[str, Any]] = []
    for page in range(1, pages + 1):
        if page > 1 and delay > 0:
            time.sleep(delay)
        r = fetch_page(client, header, query, hl, page, page_urls[page - 1], timeout)
        r["page"] = page
        page_rows.append(r)
        if verbose:
            print(
                f"    p{page:>2} {client:3s} {r['kind']:<12} HTTP {r['status']:>3} n={r['n']:<2} {r['seconds']:5.2f}s",
                flush=True,
            )

    result["pages"] = page_rows
    result["pages_ok"] = sum(1 for r in page_rows if r["ok"])
    result["completed_10"] = pages == 10 and result["pages_ok"] == 10
    result["seconds"] = round(time.perf_counter() - started, 2)
    close_any_browser()
    return result


def main() -> int:
    ap = argparse.ArgumentParser(description="Probar estrategias de sesión proxy para 10 páginas estables")
    ap.add_argument("--strategy", choices=["same_ip", "separate_ip", "rotating"], default="same_ip")
    ap.add_argument("--client", choices=["curl", "requests"], default="curl")
    ap.add_argument("--browser-mode", choices=["proxy", "direct"], default="proxy", help="proxy: navegador por túnel proxy; direct: navegador sin proxy solo para cookies")
    ap.add_argument("--trials", type=int, default=2)
    ap.add_argument("--pages", type=int, default=10)
    ap.add_argument("--queries", nargs="+", default=["rust webview2", "docker compose", "python asyncio", "inteligencia artificial"])
    ap.add_argument("--hl", default="es")
    ap.add_argument("--delay", type=float, default=0.6, help="Pausa entre páginas (s)")
    ap.add_argument("--timeout", type=float, default=15.0)
    ap.add_argument("--browser-tries", type=int, default=4, help="IPs sticky a probar con el navegador si da /sorry")
    ap.add_argument("--proxy-file", default=None)
    ap.add_argument("--proxy-country", default="es")
    ap.add_argument("--out-dir", default=str(SCRIPT_DIR / "bench"))
    ap.add_argument("--verbose", action="store_true")
    a = ap.parse_args()
    g.setup_console()
    if a.client == "curl" and creq is None:
        print("ERROR: curl_cffi no instalado")
        return 1

    gargs = g.parse_args(
        ["probe", "--hl", a.hl, "--proxy-mode", "sticky", "--proxy-country", a.proxy_country]
    )
    if a.proxy_file:
        gargs.proxy_file = a.proxy_file
    pm = g.load_proxy_manager(gargs)
    if pm is None:
        print("ERROR: sin proxy configurado")
        return 1

    pages = max(1, min(10, a.pages))
    stamp = time.strftime("%Y%m%d_%H%M%S")
    out_dir = Path(a.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / f"estrategias_{a.strategy}_{a.client}_{stamp}.json"

    print("=" * 100)
    print(f"ESTRATEGIA: {a.strategy} · cliente HTTP: {a.client} · navegador: {a.browser_mode} · país: {pm.country} · "
          f"ensayos: {a.trials} · páginas: {pages} · pausa entre páginas: {a.delay}s")
    print("=" * 100)

    trials: List[Dict[str, Any]] = []
    for i in range(1, a.trials + 1):
        query = a.queries[(i - 1) % len(a.queries)]
        print(f"\n--- Ensayo {i}/{a.trials}: consulta '{query}' ---", flush=True)
        r = run_trial(
            a.strategy, a.client, query, a.hl, pm, i, pages, a.delay, a.timeout,
            a.browser_tries, a.verbose, browser_mode=a.browser_mode,
        )
        trials.append(r)
        b = r["browser_attempts"]
        print(
            f"  Navegador: {'OK' if r['browser_ok'] else 'FALLÓ'} en {len(b)} intento(s) "
            f"[{', '.join('ok' if x['ok'] else 'bloqueada' for x in b)}] · "
            f"páginas OK {r['pages_ok']}/{pages} · completado 10/10: {r['completed_10']} · {r['seconds']}s",
            flush=True,
        )
        # Resumen de tipos por página
        kinds: Dict[str, int] = {}
        for pr in r["pages"]:
            kinds[pr["kind"]] = kinds.get(pr["kind"], 0) + 1
        if r["pages"]:
            print(f"  Tipos por página: {kinds}", flush=True)

    total_trials = len(trials)
    completed = sum(1 for t in trials if t["completed_10"])
    browser_ok = sum(1 for t in trials if t["browser_ok"])
    pages_total = sum(len(t["pages"]) for t in trials)
    pages_ok = sum(t["pages_ok"] for t in trials)
    out = {
        "timestamp": stamp,
        "strategy": a.strategy,
        "client": a.client,
        "proxy": pm.describe(),
        "delay": a.delay,
        "pages": pages,
        "trials": trials,
        "summary": {
            "trials": total_trials,
            "browser_ok_trials": browser_ok,
            "completed_10_of_10": completed,
            "pages_ok": pages_ok,
            "pages_total": pages_total,
            "pages_success_rate": round(100.0 * pages_ok / pages_total, 1) if pages_total else 0.0,
        },
    }
    out_path.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print("\n" + "=" * 100)
    print(f"RESUMEN: ensayos con navegador OK={browser_ok}/{total_trials} · "
          f"completados 10/10={completed}/{total_trials} · "
          f"páginas OK={pages_ok}/{pages_total} ({out['summary']['pages_success_rate']}%)")
    print(f"JSON: {out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

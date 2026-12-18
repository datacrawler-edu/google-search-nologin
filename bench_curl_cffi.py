#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Benchmark local (para el vendedor, NO va en el paquete):
compara el cliente HTTP actual con `requests` frente a `curl_cffi`
(impersonación TLS/HTTP de Chrome) para las búsquedas de Google por proxy.

Por cada ronda y página (1..10):
  - Se elige una IP sticky de proxy (mismo sessid) para ambos clientes.
  - Se pide la misma página con requests y con curl_cffi, alternando el orden.
  - Se registra HTTP, tipo (ok/challenge_js/sorry/...), resultados, bytes y latencia.
  - Si un cliente falla en el primer intento, se reintenta con IPs nuevas
    (hasta --retries) para medir también el éxito eventual y su coste.

Uso:
    python bench_curl_cffi.py --rounds 2 --pages 10
    python bench_curl_cffi.py --rounds 1 --pages 4 --verbose
"""

from __future__ import annotations

import argparse
import json
import os
import statistics
import sys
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
except Exception as exc:  # pragma: no cover
    creq = None
    CURL_IMPORT_ERROR = str(exc)
else:
    CURL_IMPORT_ERROR = ""

DEFAULT_QUERIES = ["rust webview2", "docker compose"]


def load_cookie_header() -> Tuple[str, str]:
    path = g.find_saved_cookie_file()
    if path is None:
        raise RuntimeError("No hay cookies guardadas válidas en output/. Ejecuta antes demo_10_paginas.py o google_http_search.py --limit 1.")
    payload = g.load_cookie_file(path)
    header = g.cookie_header_from_payload(payload)
    cmap = g.cookie_map_from_payload(payload) or g.cookie_map_from_header(header)
    names = [k for k in ("SOCS", "NID", "DV", "AEC", "__Secure-STRP") if cmap.get(k)]
    return header, f"{path.name} ({', '.join(names)})"


def refresh_cookies_with_browser(gargs: Any, pm: Any) -> None:
    """Obtiene cookies primadas frescas con el micronavegador headless (una vez) y las guarda."""
    runtime: Dict[str, Any] = {"proc": None, "forwarder": None}
    proc_holder: List[Optional[Any]] = [None]
    payload, proc_launched, bridge_available, cookie_file_path = g.ensure_cookies(gargs, pm, runtime)
    proc_holder[0] = proc_launched
    header = g.cookie_header_from_payload(payload)
    cmap = g.cookie_map_from_payload(payload) or g.cookie_map_from_header(header)
    ctx: Dict[str, Any] = {
        "header": header,
        "payload": payload,
        "cmap": cmap,
        "cookie_map": dict(cmap),
        "cookie_file_path": str(cookie_file_path) if cookie_file_path else None,
        "bridge_available": bridge_available,
        "refreshed": 0,
        "requests_made": 0,
        "refresh_query": "rust webview2",
        "proxy": pm,
        "proc_holder": proc_holder,
        "runtime": runtime,
        "lock": threading.Lock(),
        "refresh_lock": threading.Lock(),
    }
    try:
        if not ctx["bridge_available"]:
            g.start_browser_for_cookies(ctx, gargs)
        if ctx["bridge_available"]:
            g.refresh_cookies_in_ctx(ctx, gargs)
        saved = dict(ctx["payload"])
        saved["cookie_header"] = ctx["header"]
        saved["count"] = len(ctx["cookie_map"])
        saved["cookies"] = [{"name": k, "value": v} for k, v in ctx["cookie_map"].items()]
        g.save_cookie_files(g.DEFAULT_OUTPUT_DIR, saved)
        print(f"  Cookies renovadas con el micronavegador: {', '.join(sorted(ctx['cookie_map'].keys()))}")
    finally:
        launched = proc_holder[0] or runtime.get("proc")
        if launched is not None:
            g.stop_runtime_browser(runtime)
        else:
            fwd = runtime.get("forwarder")
            if fwd is not None:
                try:
                    fwd.stop()
                except Exception:
                    pass


def build_params(query: str, hl: str, page: int) -> Tuple[Dict[str, str], bool]:
    params: Dict[str, str] = {"q": query, "hl": hl}
    if page == 1:
        params["gbv"] = "1"
        return params, True
    params["udm"] = str(g.DEEP_UDM)
    params["start"] = str((page - 1) * 10)
    return params, False


def do_requests(header: str, params: Dict[str, str], proxy_url: str, timeout: float) -> Dict[str, Any]:
    t0 = time.perf_counter()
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
                "Accept-Language": g.accept_language_for(params.get("hl", "es")),
                "Cookie": header,
            },
            timeout=timeout,
            allow_redirects=True,
        )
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
            "error": f"{type(exc).__name__}: {str(exc)[:140]}",
        }
    finally:
        s.close()


def do_curl_cffi(header: str, params: Dict[str, str], proxy_url: str, timeout: float, impersonate: str) -> Dict[str, Any]:
    t0 = time.perf_counter()
    s = creq.Session(impersonate=impersonate)
    try:
        r = s.get(
            g.GOOGLE_BASE + "/search",
            params=params,
            headers={
                # UA/TLS/HTTP2 los pone curl_cffi según la impersonación elegida
                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                "Accept-Language": g.accept_language_for(params.get("hl", "es")),
                "Cookie": header,
            },
            proxies={"http": proxy_url, "https": proxy_url},
            timeout=timeout,
            allow_redirects=True,
        )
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
            "error": f"{type(exc).__name__}: {str(exc)[:140]}",
        }
    finally:
        s.close()


def pct(vals: List[float], p: float) -> Optional[float]:
    if not vals:
        return None
    xs = sorted(vals)
    if len(xs) == 1:
        return round(xs[0], 3)
    idx = (len(xs) - 1) * p
    lo = int(idx)
    hi = min(lo + 1, len(xs) - 1)
    frac = idx - lo
    return round(xs[lo] * (1 - frac) + xs[hi] * frac, 3)


def summarize(rows: List[Dict[str, Any]], label: str) -> Dict[str, Any]:
    n = len(rows)
    ok_rows = [r for r in rows if r["ok"]]
    lat_all = [r["seconds"] for r in rows]
    lat_ok = [r["seconds"] for r in ok_rows]
    kinds: Dict[str, int] = {}
    for r in rows:
        kinds[str(r["kind"])] = kinds.get(str(r["kind"]), 0) + 1
    return {
        "label": label,
        "attempts": n,
        "ok": len(ok_rows),
        "success_rate": round(100.0 * len(ok_rows) / n, 1) if n else 0.0,
        "kinds": dict(sorted(kinds.items(), key=lambda kv: -kv[1])),
        "avg_s_all": round(statistics.mean(lat_all), 3) if lat_all else None,
        "avg_s_ok": round(statistics.mean(lat_ok), 3) if lat_ok else None,
        "median_s_ok": round(statistics.median(lat_ok), 3) if lat_ok else None,
        "p90_s_ok": pct(lat_ok, 0.9),
        "min_s_ok": round(min(lat_ok), 3) if lat_ok else None,
        "max_s_ok": round(max(lat_ok), 3) if lat_ok else None,
        "avg_bytes_ok": int(statistics.mean([r["bytes"] for r in ok_rows])) if ok_rows else 0,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="Benchmark requests vs curl_cffi para Google Search por proxy")
    ap.add_argument("--rounds", type=int, default=2, help="Rondas (cada ronda usa una consulta distinta si hay varias)")
    ap.add_argument("--pages", type=int, default=10, help="Páginas por ronda (1..10)")
    ap.add_argument("--timeout", type=float, default=15.0, help="Timeout por petición (s)")
    ap.add_argument("--retries", type=int, default=3, help="Reintentos con IP nueva por cliente si falla el primer intento")
    ap.add_argument("--hl", default="es")
    ap.add_argument("--impersonate", default="chrome", help="Impersonación curl_cffi (por defecto chrome)")
    ap.add_argument("--queries", nargs="+", default=DEFAULT_QUERIES, help="Consultas por ronda")
    ap.add_argument("--proxy-file", default=None)
    ap.add_argument("--proxy-country", default="es")
    ap.add_argument("--proxy-mode", choices=["sticky", "rotating"], default="sticky")
    ap.add_argument("--out-dir", default=str(SCRIPT_DIR / "bench"))
    ap.add_argument("--refresh-cookies", action="store_true", help="Renovar cookies con el micronavegador headless antes de medir")
    ap.add_argument("--verbose", action="store_true")
    a = ap.parse_args()
    g.setup_console()

    if creq is None:
        print(f"ERROR: curl_cffi no está instalado ({CURL_IMPORT_ERROR}). Instala con: python -m pip install curl_cffi")
        return 1

    gargs = g.parse_args(["bench", "--hl", a.hl, "--proxy-mode", a.proxy_mode, "--proxy-country", a.proxy_country])
    if a.proxy_file:
        gargs.proxy_file = a.proxy_file
    pm = g.load_proxy_manager(gargs)
    if pm is None:
        print("ERROR: no hay proxy configurado (se necesita proxy para el benchmark).")
        return 1
    if a.refresh_cookies:
        print("Renovando cookies frescas con el micronavegador (headless)...")
        refresh_cookies_with_browser(gargs, pm)
    header, cookie_info = load_cookie_header()

    pages = max(1, min(10, a.pages))
    rounds = max(1, a.rounds)
    queries = list(a.queries)
    while len(queries) < rounds:
        queries.append(queries[(len(queries) - 1) % max(1, len(queries))] if queries else "test")

    stamp = time.strftime("%Y%m%d_%H%M%S")
    out_dir = Path(a.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    result_path = out_dir / f"bench_curl_cffi_{stamp}.json"

    print("=" * 100)
    print("BENCHMARK: requests vs curl_cffi (impersonate=%s) · Google Search por proxy" % a.impersonate)
    print(f"Cookies: {cookie_info} · Proxy: {pm.describe()} · rondas={rounds}, páginas={pages}, reintentos={a.retries}")
    print("=" * 100)

    pairs: List[Dict[str, Any]] = []
    t_all = time.perf_counter()

    for rnd in range(1, rounds + 1):
        query = queries[rnd - 1]
        for page in range(1, pages + 1):
            params, _ = build_params(query, a.hl, page)
            slot = f"r{rnd}p{page}"
            proxy_url = pm.url_for(slot, 0)
            # Alternar qué cliente va primero en la misma IP para no sesgar el orden
            order = ["requests", "curl"] if ((rnd + page) % 2 == 0) else ["curl", "requests"]
            row: Dict[str, Any] = {
                "round": rnd,
                "query": query,
                "page": page,
                "order": order,
            }
            for who in order:
                if who == "requests":
                    res = do_requests(header, params, proxy_url, a.timeout)
                else:
                    res = do_curl_cffi(header, params, proxy_url, a.timeout, a.impersonate)
                row[who] = res
                if a.verbose:
                    print(f"  r{rnd} p{page} {who:8s} HTTP {res['status']:>3} {res['kind']:<13} "
                          f"n={res['n']:<2} {res['bytes']/1024:7.1f} KB {res['seconds']:6.2f}s"
                          + (f"  {res['error']}" if res["error"] else ""))

            # Si algún cliente falló en el primer intento, medir éxito eventual con IPs nuevas
            for who in ("requests", "curl"):
                first = row[who]
                eventual = {
                    "needed_retry": not first["ok"],
                    "extra_attempts": 0,
                    "extra_seconds": 0.0,
                    "eventually_ok": bool(first["ok"]),
                    "attempts_total": 1,
                    "total_seconds": first["seconds"],
                }
                if not first["ok"]:
                    for k in range(1, max(0, a.retries) + 1):
                        # IP nueva e independiente por cliente para los reintentos
                        retry_url = pm.url_for(f"{slot}-{who[0]}{k}", 0)
                        if who == "requests":
                            rr = do_requests(header, params, retry_url, a.timeout)
                        else:
                            rr = do_curl_cffi(header, params, retry_url, a.timeout, a.impersonate)
                        eventual["extra_attempts"] += 1
                        eventual["attempts_total"] += 1
                        eventual["extra_seconds"] = round(eventual["extra_seconds"] + rr["seconds"], 3)
                        eventual["total_seconds"] = round(first["seconds"] + eventual["extra_seconds"], 3)
                        if rr["ok"]:
                            eventual["eventually_ok"] = True
                            break
                row[who + "_eventual"] = eventual

            pairs.append(row)
            print(
                f"  r{rnd} p{page:>2} [{query[:18]:<18}] "
                f"requests={row['requests']['kind']:<12}({row['requests']['seconds']:.2f}s) "
                f"curl={row['curl']['kind']:<12}({row['curl']['seconds']:.2f}s) "
                f"eventual req={int(row['requests_eventual']['eventually_ok'])}/{row['requests_eventual']['attempts_total']} "
                f"curl={int(row['curl_eventual']['eventually_ok'])}/{row['curl_eventual']['attempts_total']}",
                flush=True,
            )
            time.sleep(0.15)

    total_elapsed = time.perf_counter() - t_all

    req_rows = [p["requests"] for p in pairs]
    curl_rows = [p["curl"] for p in pairs]
    summary = {
        "requests_first": summarize(req_rows, "requests (primer intento)"),
        "curl_cffi_first": summarize(curl_rows, "curl_cffi (primer intento)"),
    }

    # Métricas de éxito eventual y coste de reintentos
    for key, who in (("requests_eventual", "requests"), ("curl_cffi_eventual", "curl")):
        ev = [p[who + "_eventual"] for p in pairs]
        summary[key] = {
            "pages": len(ev),
            "eventually_ok": sum(1 for e in ev if e["eventually_ok"]),
            "success_rate": round(100.0 * sum(1 for e in ev if e["eventually_ok"]) / len(ev), 1) if ev else 0.0,
            "avg_attempts_to_ok": round(statistics.mean([e["attempts_total"] for e in ev if e["eventually_ok"]]), 2)
            if any(e["eventually_ok"] for e in ev) else None,
            "avg_total_s_when_ok": round(statistics.mean([e["total_seconds"] for e in ev if e["eventually_ok"]]), 2)
            if any(e["eventually_ok"] for e in ev) else None,
            "needed_retry": sum(1 for e in ev if e["needed_retry"]),
            "avg_retries_when_needed": round(
                statistics.mean([e["extra_attempts"] for e in ev if e["needed_retry"] and e["eventually_ok"]]), 2
            ) if any(e["needed_retry"] and e["eventually_ok"] for e in ev) else None,
        }

    payload = {
        "timestamp": stamp,
        "curl_cffi_version": getattr(creq, "__version__", "?"),
        "impersonate": a.impersonate,
        "requests_version": getattr(requests, "__version__", "?"),
        "cookie_info": cookie_info,
        "proxy": pm.describe(),
        "rounds": rounds,
        "pages": pages,
        "queries": queries[:rounds],
        "total_elapsed_seconds": round(total_elapsed, 2),
        "summary": summary,
        "pairs": pairs,
    }
    result_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    print()
    print("=" * 100)
    print("RESUMEN (primer intento, misma IP sticky para ambos clientes por página)")
    print("=" * 100)
    def fnum(x: Any, suffix: str = "") -> str:
        return "—" if x is None else f"{x}{suffix}"

    for key in ("requests_first", "curl_cffi_first"):
        s = summary[key]
        print(f"{s['label']}:")
        print(f"  éxito: {s['ok']}/{s['attempts']} ({s['success_rate']}%) · tipos: {s['kinds']}")
        print(f"  latencia OK: media={fnum(s['avg_s_ok'], 's')} mediana={fnum(s['median_s_ok'], 's')} "
              f"p90={fnum(s['p90_s_ok'], 's')} min={fnum(s['min_s_ok'], 's')} max={fnum(s['max_s_ok'], 's')} "
              f"· media todas={fnum(s['avg_s_all'], 's')}")
        print(f"  bytes OK: {s['avg_bytes_ok']}")
    print("-" * 100)
    print("ÉXITO EVENTUAL (con reintentos usando IPs nuevas si el primer intento falló)")
    for key, label in (("requests_eventual", "requests"), ("curl_cffi_eventual", "curl_cffi")):
        s = summary[key]
        print(f"  {label}: {s['eventually_ok']}/{s['pages']} ({s['success_rate']}%) · "
              f"intentos medios para OK={fnum(s['avg_attempts_to_ok'])} · "
              f"tiempo medio total OK={fnum(s['avg_total_s_when_ok'], 's')} · "
              f"necesitaron reintento={s['needed_retry']} · reintentos medios={fnum(s['avg_retries_when_needed'])}")
    print("-" * 100)
    print(f"Tiempo total del benchmark: {total_elapsed:.1f}s")
    print(f"JSON guardado: {result_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

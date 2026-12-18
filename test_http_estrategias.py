#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Experimento local: compara estrategias de IP con cookies frescas ya obtenidas
(no lanza navegador), para ver cuál es más estable con el proxy.

Estrategias:
  same_ip    : encuentra una IP sticky limpia con la página 1 y usa ESA MISMA
               IP para las 10 páginas.
  separate_ip: cada página usa una IP sticky nueva; si falla, prueba otra IP
               (hasta --ip-tries).
  rotating   : cada página sale por el gateway rotating (IP por conexión);
               si falla, reintenta (hasta --ip-tries).

Uso:
    python test_http_estrategias.py --header-file output/_diag_fresh_header2.txt --client curl --trials 1 --strategies same_ip separate_ip rotating
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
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


def fetch_page(client: str, header: str, query: str, hl: str, page: int, proxy_url: str, timeout: float) -> Dict[str, Any]:
    params: Dict[str, str] = {"q": query, "hl": hl}
    if page == 1:
        params["gbv"] = "1"
    else:
        params["udm"] = str(g.DEEP_UDM)
        params["start"] = str((page - 1) * 10)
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
            "seconds": round(dt, 3),
            "error": "",
        }
    except Exception as exc:
        return {
            "ok": False,
            "status": 0,
            "kind": "network_error",
            "n": 0,
            "seconds": round(time.perf_counter() - t0, 3),
            "error": f"{type(exc).__name__}: {str(exc)[:100]}",
        }


def run_strategy(
    strategy: str, client: str, header: str, query: str, hl: str,
    pm: g.ProxyManager, pages: int, delay: float, timeout: float, ip_tries: int,
    tag: str, verbose: bool,
) -> Dict[str, Any]:
    row: Dict[str, Any] = {
        "strategy": strategy,
        "client": client,
        "query": query,
        "pages": [],
        "pages_ok_first_try": 0,
        "pages_ok_final": 0,
        "requests_made": 0,
        "seconds": 0.0,
        "completed": False,
    }
    t0 = time.perf_counter()

    def first_try_counts(page_res: Dict[str, Any]) -> None:
        row["pages"].append(page_res)
        row["requests_made"] += int(page_res.get("tries", 1))

    if strategy == "same_ip":
        # 1) Encontrar IP limpia con la página 1
        chosen_url: Optional[str] = None
        first_res: Optional[Dict[str, Any]] = None
        tries = 0
        for a in range(ip_tries):
            tries += 1
            url = pm.url_for(f"{tag}-p1", a, force_sticky=True)
            r = fetch_page(client, header, query, hl, 1, url, timeout)
            if verbose:
                print(f"    [{strategy}] buscar IP p1 intento {a+1}: {r['kind']} ({r['seconds']}s)", flush=True)
            if r["ok"]:
                chosen_url = url
                first_res = r
                break
        if first_res is None:
            row["seconds"] = round(time.perf_counter() - t0, 2)
            return row
        first_res = dict(first_res)
        first_res.update({"page": 1, "tries": tries, "ok_first": tries == 1})
        first_try_counts(first_res)
        if first_res["ok"]:
            row["pages_ok_first_try"] += 1
            row["pages_ok_final"] += 1
        assert chosen_url is not None
        for p in range(2, pages + 1):
            if delay > 0:
                time.sleep(delay)
            r = fetch_page(client, header, query, hl, p, chosen_url, timeout)
            r2 = dict(r); r2.update({"page": p, "tries": 1, "ok_first": r["ok"]})
            first_try_counts(r2)
            if r["ok"]:
                row["pages_ok_first_try"] += 1
                row["pages_ok_final"] += 1
            if verbose:
                print(f"    [{strategy}] p{p:>2} {client} {r['kind']:<13} {r['seconds']:5.2f}s", flush=True)

    elif strategy == "separate_ip":
        for p in range(1, pages + 1):
            if p > 1 and delay > 0:
                time.sleep(delay)
            res = None
            tries = 0
            for a in range(ip_tries):
                tries += 1
                url = pm.url_for(f"{tag}-p{p}", a, force_sticky=True)
                r = fetch_page(client, header, query, hl, p, url, timeout)
                if res is None:
                    res = r
                if r["ok"]:
                    res = r
                    break
            assert res is not None
            r2 = dict(res); r2.update({"page": p, "tries": tries, "ok_first": tries == 1})
            first_try_counts(r2)
            if r2["ok_first"]:
                row["pages_ok_first_try"] += 1
            if res["ok"]:
                row["pages_ok_final"] += 1
            if verbose:
                print(f"    [{strategy}] p{p:>2} {client} {res['kind']:<13} tries={tries} {res['seconds']:5.2f}s", flush=True)

    elif strategy == "rotating":
        rot = g.ProxyManager(pm.entries, country=pm.country, mode="rotating", prefix=pm.prefix)
        url_rot = rot.url_for("x", 0)
        for p in range(1, pages + 1):
            if p > 1 and delay > 0:
                time.sleep(delay)
            res = None
            tries = 0
            for a in range(ip_tries):
                tries += 1
                r = fetch_page(client, header, query, hl, p, url_rot, timeout)
                if res is None:
                    res = r
                if r["ok"]:
                    res = r
                    break
            assert res is not None
            r2 = dict(res); r2.update({"page": p, "tries": tries, "ok_first": tries == 1})
            first_try_counts(r2)
            if r2["ok_first"]:
                row["pages_ok_first_try"] += 1
            if res["ok"]:
                row["pages_ok_final"] += 1
            if verbose:
                print(f"    [{strategy}] p{p:>2} {client} {res['kind']:<13} tries={tries} {res['seconds']:5.2f}s", flush=True)

    row["seconds"] = round(time.perf_counter() - t0, 2)
    row["completed"] = row["pages_ok_final"] == pages
    return row


def main() -> int:
    ap = argparse.ArgumentParser(description="Comparar estrategias de IP con cookies frescas")
    ap.add_argument("--header-file", required=True, help="Archivo cookie_header.txt con cookies frescas")
    ap.add_argument("--client", choices=["curl", "requests"], default="curl")
    ap.add_argument("--strategies", nargs="+", default=["same_ip", "separate_ip", "rotating"])
    ap.add_argument("--trials", type=int, default=1)
    ap.add_argument("--pages", type=int, default=10)
    ap.add_argument("--queries", nargs="+", default=["rust webview2", "docker compose", "python asyncio"])
    ap.add_argument("--hl", default="es")
    ap.add_argument("--delay", type=float, default=0.5)
    ap.add_argument("--timeout", type=float, default=15.0)
    ap.add_argument("--ip-tries", type=int, default=4)
    ap.add_argument("--proxy-file", default=None)
    ap.add_argument("--proxy-country", default="es")
    ap.add_argument("--out-dir", default=str(SCRIPT_DIR / "bench"))
    ap.add_argument("--tag", default=None)
    ap.add_argument("--verbose", action="store_true")
    a = ap.parse_args()
    g.setup_console()
    if a.client == "curl" and creq is None:
        print("ERROR: curl_cffi no instalado")
        return 1
    header = Path(a.header_file).read_text(encoding="utf-8").strip()
    gargs = g.parse_args(["probe", "--hl", a.hl, "--proxy-mode", "sticky", "--proxy-country", a.proxy_country])
    if a.proxy_file:
        gargs.proxy_file = a.proxy_file
    pm = g.load_proxy_manager(gargs)
    if pm is None:
        print("ERROR: sin proxy")
        return 1
    stamp = time.strftime("%Y%m%d_%H%M%S")
    tag = a.tag or ("ht" + stamp[6:])
    rows: List[Dict[str, Any]] = []
    for strategy in a.strategies:
        for t in range(1, a.trials + 1):
            q = a.queries[(t - 1) % len(a.queries)]
            print(f"\n=== {strategy} · {a.client} · ensayo {t}/{a.trials} · '{q}' ===", flush=True)
            r = run_strategy(strategy, a.client, header, q, a.hl, pm, min(10, a.pages), a.delay, a.timeout, a.ip_tries, f"{tag}-{strategy}-{t}", a.verbose)
            rows.append(r)
            print(
                f"  -> OK primer intento: {r['pages_ok_first_try']}/{a.pages} · OK final: {r['pages_ok_final']}/{a.pages} · "
                f"completado: {r['completed']} · peticiones: {r['requests_made']} · {r['seconds']}s",
                flush=True,
            )
            if r["pages_ok_final"] < a.pages:
                fails = [(x["page"], x["kind"], x["tries"]) for x in r["pages"] if not x["ok"]]
                print(f"     fallos: {fails}", flush=True)
    out_dir = Path(a.out_dir); out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / f"http_estrategias_{a.client}_{stamp}.json"
    summary = {}
    for strategy in a.strategies:
        srows = [r for r in rows if r["strategy"] == strategy]
        summary[strategy] = {
            "trials": len(srows),
            "completed": sum(1 for r in srows if r["completed"]),
            "pages_ok_first_try": sum(r["pages_ok_first_try"] for r in srows),
            "pages_ok_final": sum(r["pages_ok_final"] for r in srows),
            "pages_total": sum(len(r["pages"]) for r in srows),
            "requests_made": sum(r["requests_made"] for r in srows),
            "avg_seconds": round(statistics.mean([r["seconds"] for r in srows]), 2) if srows else None,
        }
    payload = {"timestamp": stamp, "header_file": a.header_file, "client": a.client, "proxy": pm.describe(), "delay": a.delay, "summary": summary, "rows": rows}
    out_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print("\n" + "=" * 100)
    for st, s in summary.items():
        tot = s["pages_total"] or 1
        print(f"{st:12s}: completados {s['completed']}/{s['trials']} · OK final {s['pages_ok_final']}/{s['pages_total']} "
              f"({round(100*s['pages_ok_final']/tot,1)}%) · OK primer intento {s['pages_ok_first_try']}/{s['pages_total']} · "
              f"peticiones {s['requests_made']} · media {s['avg_seconds']}s")
    print(f"JSON: {out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

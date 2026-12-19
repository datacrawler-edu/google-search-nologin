# Google Search No-Login (`udm=25`) + Rust WebView2 Helper

![Platform](https://img.shields.io/badge/platform-Windows%2010%2F11-0078D6?logo=windows&logoColor=white)
![Rust](https://img.shields.io/badge/Rust-WebView2-orange?logo=rust&logoColor=white)
![Python](https://img.shields.io/badge/Python-3.10%2B-3776AB?logo=python&logoColor=white)
![License](https://img.shields.io/badge/license-MIT-green)

<p align="center">
  <a href="https://dataimpulse.com/?aff=bac5d002-33e1-491f-858a-6ca850abbbb0&utm_source=github&utm_medium=banner&utm_campaign=google-search-nologin">
    <img src="assets/dataimpulse-banner.png" alt="DataImpulse — Web scraping with Fast Residential Proxies ($1 per 1 GB)" width="520" />
  </a>
</p>

A lightweight native **Windows micro-browser (Rust + Win32 + WebView2)** paired with a **pure-HTTP Python client (`curl_cffi` / `requests`)** to retrieve up to **10 real Google Search pages (~93–100 organic results)** without logging in.

Since **December 16, 2026**, Google enforces a *"Sign in to continue"* wall starting at `start=20/30` on standard web search (no `udm`, `udm=14`, or `gbv=1`). This repository documents and implements a hybrid workaround using **`udm=25`** plus primed `HttpOnly` cookies extracted via WebView2.

## Architecture

```mermaid
flowchart LR
    A["Rust + Win32 + WebView2 Helper\n(fresh temp profile, --headless)"] -->|"Primed HttpOnly cookies\n(SOCS, NID, DV)"| B["Python + curl_cffi\n(impersonate='chrome')"]
    P["Residential Proxy\n(1 sticky IP per session)"] -.-> A
    P -.->|"Page 1: gbv=1\nPages 2-10: udm=25"| B
    B -->|"Organic HTML"| C["Dual Parser\n(_parse_gbv / _parse_modern)"]
    C -->|"Opaque /goto?url=CAES... links"| D["Direct Resolution\n(no proxy, parallel)"]
```

## Micro-browser Metrics

- **Release binary size:** `319.0 KB` (`326,656` bytes).
- **Host process idle RAM:** `~2.6 MB` working set (`~2.9 MB` private) after `SetProcessWorkingSetSize`.
- **Associated WebView2 (`--headless`):** 6 processes (no GPU process), `~110–123 MB` total private memory.
- **Active optimizations:** size-optimized release profile (`opt-level = "z"`, LTO, `codegen-units = 1`, `panic = "abort"`, `strip = true`), `--renderer-process-limit=1`, `--js-flags=--max-old-space-size=64`, `--disable-gpu`, and image/video/font blocking via `WebResourceRequested` (*RAM Saver* mode).

## Requirements

- **Windows 10/11** with the **Microsoft Edge WebView2** runtime.
- **Rust** (`cargo`) to compile the binary.
- **Python 3.10+**.

## Quick Start

```powershell
# 0. Clone the repository
git clone https://github.com/datacrawler-edu/google-search-nologin.git
cd google-search-nologin

# 1. Build the micro-browser (outputs target\release\micronavegador.exe)
cargo build --release

# 2. Install Python dependencies
pip install -r requirements.txt

# 3. (Optional) Configure a residential proxy
Copy-Item proxy.txt.example proxy.txt
# Edit proxy.txt with your local credentials (excluded by .gitignore)
```

### Residential Proxy (Optional)

To reliably extract all 10 pages without triggering `/sorry/`, this project is tested with sticky residential proxies from **[DataImpulse](https://dataimpulse.com/?aff=bac5d002-33e1-491f-858a-6ca850abbbb0&utm_source=github-google-search-nologin)** *(affiliate link)*. Copy `proxy.txt.example` to `proxy.txt` and add your local credentials. See [docs/PROXY_AND_STABILITY.md](docs/PROXY_AND_STABILITY.md) for full details and parameters.

## Usage

### Recommended Stable Mode (`modo_estable.py`)

Implements the most reliable strategy observed in testing: **1 session = 1 sticky IP + fresh temporary WebView2 profile + cookies primed with a real search + sequential `curl_cffi` (`impersonate="chrome"`)**.

```powershell
python modo_estable.py "rust webview2"
python modo_estable.py "docker compose" --browser-tries 10 --session-tries 3 --delay 0.4 --save-cookies
```

### Main HTTP Client (`google_http_search.py`)

```powershell
# Full search (page 1)
python google_http_search.py "rust webview2"

# Real page 4 (ranks 31-40) using saved cookies
python google_http_search.py "rust webview2" --page 4 --cookie-file output\cookie_header.txt --no-launch --no-resolve

# Up to ~100 real results (pages 1-10)
python google_http_search.py "rust webview2" --limit 100 --no-resolve --json -o output\search.json

# Direct connection (no proxy)
python google_http_search.py "rust webview2" --no-proxy
```

### Included Demo & Benchmarks

- `demo_10_paginas.py` — Interactive page-by-page terminal demo (ranks 1–100).
- `bench_curl_cffi.py` — Controlled benchmark comparing `requests` vs `curl_cffi` over the same sticky IP and identical cookies.
- `test_http_estrategias.py` & `test_proxy_estable.py` — Proxy strategy experiments (`same_ip`, `separate_ip`, `rotating`).

## Benchmark Summary

| Metric (`requests` vs `curl_cffi`, 20 pairs) | `requests` | `curl_cffi` (`chrome`) |
| :--- | :---: | :---: |
| First-attempt success rate | 16/20 (80.0%) | **17/20 (85.0%)** |
| Mean latency (OK pages) | 1.522 s | **0.923 s** (−39%) |
| Median latency (OK pages) | 1.440 s | **0.866 s** (−40%) |
| Faster in | — | **20/20 pairs** (median 1.72×) |

Full numbers in [bench/RESULTS.md](bench/RESULTS.md) and [bench/PROXY_STRATEGIES.md](bench/PROXY_STRATEGIES.md).

## Local HTTP API (`127.0.0.1:8765`)

| Endpoint | Description |
| :--- | :--- |
| `GET /status` | Micro-browser status, current URL, and *RAM Saver* flag. |
| `GET /cookies` | All Google cookies (including `HttpOnly`: `NID`, `AEC`, `SG_SS`, `__Secure-ENID`) plus a ready-to-use `cookie_header`. |
| `GET /html` | Current rendered HTML. |
| `GET /results` | JSON with `url`, `title`, `requires_user_action`, `results`, and `html`. |
| `GET /search?q=...` | Navigates to Google Search in WebView2 and returns parsed results and HTML. |

Pass `--headless` (`--hidden` / `--silent`) to run with no visible window or taskbar icon.

## Documentation

- [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) — Rust + Win32 + WebView2 design, RAM/size optimizations, and `--headless` mode.
- [docs/COOKIES_AND_HTTP.md](docs/COOKIES_AND_HTTP.md) — `udm=25` workaround, `HttpOnly` cookies, exact HTTP request, dual parser, and fast `/goto` link resolution.
- [docs/PROXY_AND_STABILITY.md](docs/PROXY_AND_STABILITY.md) — `proxy.txt` setup, `same_ip` strategy (`modo_estable.py`), and CLI options.
- [docs/LOCAL_API.md](docs/LOCAL_API.md) — Local `127.0.0.1:8765` API reference with PowerShell and Python examples.
- [bench/RESULTS.md](bench/RESULTS.md) — Full `requests` vs `curl_cffi` benchmark.
- [bench/PROXY_STRATEGIES.md](bench/PROXY_STRATEGIES.md) — Proxy strategy findings.

## Disclaimer & Responsible Use

This project is published for educational and technical research purposes. `udm=25` is an undocumented internal Google parameter and may change or stop working at any time. Always respect the terms of service of any website you query, and never commit real cookies or proxy credentials (`proxy.txt`).

## License

Released under the [MIT License](LICENSE).

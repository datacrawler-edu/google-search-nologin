# Architecture

This project decouples **`HttpOnly` session cookie acquisition** from **pure-HTTP SERP extraction**, avoiding the overhead of running a full browser instance for every search query.

```mermaid
flowchart LR
    A["Rust + Win32 + WebView2 Helper\n(fresh temp profile, --headless)"] -->|"GET /cookies\n(SOCS, NID, DV...)"| B["Python Client\n(curl_cffi impersonate='chrome')"]
    P["Residential Proxy\n(1 sticky IP per session)"] -.->|"LocalProxyForwarder\n(MICRONAV_PROXY_SERVER)"| A
    P -.->|"Page 1: gbv=1\nPages 2-10: udm=25"| B
    B -->|"Organic HTML"| C["Dual Parser\n(_parse_gbv / _parse_modern)"]
    C -->|"Opaque /url & /goto links"| D["Direct Resolution\n(no proxy, parallel)"]
```

## Components

| Component | File | Responsibility |
| :--- | :--- | :--- |
| **Micro-browser (UI / WebView2)** | `src/main.rs` | Minimal Win32 window (or `--headless` with `SW_HIDE`), low-memory WebView2 flags, heavy-resource blocking, automatic cookie consent acceptance, and cookie extraction via `ICoreWebView2CookieManager`. |
| **Local HTTP Bridge** | `src/http_bridge.rs` | Lightweight TCP server on `127.0.0.1:8765` communicating with the Win32 UI thread via `mpsc::sync_channel` and `PostMessageW`. |
| **Models** | `src/models.rs` | JSON structs (`serde`), URL decoding, and internal `UiCommand` enum. |
| **Main HTTP Client** | `google_http_search.py` | Cookie lifecycle, proxy management (sticky/rotating), `gbv=1` + `udm=25` pagination, dual HTML parser, and parallel opaque-link resolution. |
| **Stable Mode Runner** | `modo_estable.py` | `same_ip` strategy: 1 sticky IP + temporary copy of the `.exe` with a fresh WebView2 profile + primed cookies + sequential `curl_cffi`. |
| **Demo & Benchmarks** | `demo_10_paginas.py`, `bench_curl_cffi.py`, `test_http_estrategias.py`, `test_proxy_estable.py` | Reproducible scripts to test 10-page extraction and compare HTTP clients / proxy strategies. |

## Rust + WebView2 Optimizations

- **Release binary size:** `319.0 KB` (`326,656` bytes).
  ```toml
  [profile.release]
  opt-level = "z"
  lto = true
  codegen-units = 1
  panic = "abort"
  strip = true
  ```
- **Host process idle RAM:** `~2.6 MB` working set (`~2.9 MB` private), trimmed via `SetProcessWorkingSetSize` on startup, once WebView2 is ready, and after each local API request.
- **WebView2 processes (`--headless`):** 6 processes (no GPU process), `~110–123 MB` total private memory.
- **Default Chromium/WebView2 flags:**
  - `--renderer-process-limit=1`
  - `--js-flags=--max-old-space-size=64`
  - `--blink-settings=imagesEnabled=false`
  - `--disable-gpu --disable-software-rasterizer --in-process-gpu --disable-accelerated-2d-canvas`
  - Disables extensions, sync, component updates, crash reporter, phishing checks, and background Edge services.
- **RAM Saver mode:** intercepts `WebResourceRequested` to block images, videos, and fonts while keeping HTML, JS, and XHR/Fetch intact.

## `--headless` Mode

```powershell
.\target\release\micronavegador.exe --headless
```

Also accepts `--hidden` and `--silent`. Starts the exact same WebView2 runtime, profile, and `127.0.0.1:8765` API, but hides the window (`SW_HIDE`) with no taskbar presence.

# Proxy Configuration & Stability (`modo_estable.py`)

## `proxy.txt` Setup

Copy `proxy.txt.example` to `proxy.txt` and add your local proxy credentials. `proxy.txt` is listed in `.gitignore` and **must never be committed**.

Supported formats:

```text
username:password@gw.dataimpulse.com:823
http://username:password@host:port
host:port:username:password
```

For DataImpulse proxies, parameters are appended to the username after `__`:

```text
username__cr.es;sessid.<id>:password@gw.dataimpulse.com:823
```

- `cr.<country>`: exit country (`es` by default; `--proxy-country none` to disable; supports comma-separated lists like `es,pt`).
- `sessid.<id>`: sticky IP (~30 minutes) for that session identifier.
- `--proxy-mode rotating`: omits `sessid` so the gateway rotates IPs per connection.

## Most Stable Strategy (`same_ip` in `modo_estable.py`)

1. **Temporary `.exe` copy + fresh WebView2 profile:** avoids reusing a persistent profile flagged after heavy testing. The helper runs in `--headless` with `MICRONAV_PROXY_SERVER` pointing to a local forwarder (`LocalProxyForwarder`) for a single sticky IP.
2. **Real search cookie priming:** cookies collected from the Google homepage alone do not prime the session (they trigger `challenge_js`). The micro-browser must visit an actual search query (`SOCS`, `NID`, `DV`...). If `/sorry` appears, discard that IP and try a new `sessid`.
3. **All 10 pages over the same sticky IP:** `curl_cffi` (`impersonate="chrome"`) requests page 1 with `gbv=1` and pages 2–10 with `udm=25&start=...` sequentially with a short pause (`--delay 0.5`).
4. **Full session rotation on failure:** if any page returns `challenge_js`, `sorry`, or `login_required`, rotate the entire session (new sticky IP + fresh temporary profile + newly primed cookies).

## Key CLI Options

### `modo_estable.py`

```powershell
python modo_estable.py "rust webview2"
python modo_estable.py "docker compose" --browser-tries 10 --session-tries 3 --delay 0.4 --save-cookies
```

- `--browser-tries N`: sticky IPs to test with the browser on `/sorry` (default `10`).
- `--direct-tries N`: direct browser fallback attempts (default `3`; `--no-direct-fallback` disables it).
- `--ip-tries N`: sticky IPs to try for HTTP pages when cookies came from the direct browser.
- `--session-tries N`: full session rotations if a page fails (default `3`).
- `--delay S`: delay in seconds between pages (default `0.5`).
- `--save-cookies`: saves winning session cookies to `output/`.

### `google_http_search.py`

```powershell
# Parallel pagination with a distinct sessid per page and attempt
python google_http_search.py "rust webview2" --limit 100 --no-resolve --page-workers 6 --proxy-attempts 5 --proxy-timeout 12

# Custom proxy file / country / rotating mode / no proxy
python google_http_search.py "rust webview2" --proxy-file path\proxies.txt --proxy-country es
python google_http_search.py "rust webview2" --proxy "user:pass@host:port" --proxy-mode rotating
python google_http_search.py "rust webview2" --no-proxy
```

## Direct Link Resolution (No Proxy)

Resolving `/url?q=CAES...` and `/goto?url=CAES...` links is **always direct, without proxy** (`trust_env=False`, `proxies={}`), reserving residential proxy bandwidth exclusively for `/search` requests.

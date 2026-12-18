# HTTP Protocol, Cookies, and the `udm=25` Workaround

## 1. The Login Wall & `udm=25`

Since **December 16, 2026**, Google shows *"Sign in to continue"* starting at `start=20/30` on standard web search (no `udm`, `udm=14`, or `gbv=1`).

Passing **`udm=25`** on the modern results page continues to return the real organic results of the *"All"* tab across all pages (`start=0, 10, ..., 90`; ~92–100 total results, with 3–4 on the last page) without logging in.

Hybrid pagination strategy used by the scripts:

- **Page 1 (up to 10 results):** `gbv=1` (~55–65 KB, clean `div.Gx5Zad` blocks).
- **Pages 2–10 (`start=10..90`):** `udm=25` (~350–400 KB, full modern page).
- **Do not combine `udm=25` with `gbv=1`:** the workaround only works on the modern page.

### Exact HTTP Request

```http
GET /search?q=rust+webview2&hl=es&udm=25&start=30 HTTP/1.1
Host: www.google.com
User-Agent: Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/143.0.0.0 Safari/537.36 Edg/143.0.0.0
Accept: text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8
Accept-Language: es-ES,es;q=0.9,en;q=0.8
Cookie: SOCS=...; NID=...; DV=...; AEC=...; SEARCH_SAMESITE=...; __Secure-STRP=...
```

Quick `curl` test in PowerShell (page 1):

```powershell
$cookie = (Get-Content output\cookie_header.txt -Raw).Trim()
curl.exe -s "https://www.google.com/search?q=rust+webview2&hl=es&gbv=1" `
  -H "User-Agent: Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/143.0.0.0 Safari/537.36 Edg/143.0.0.0" `
  -H "Accept-Language: es-ES,es;q=0.9,en;q=0.8" `
  -H "Cookie: $cookie" -o output\curl_search.html
```

## 2. Required Cookies (`HttpOnly`)

| Cookie | Required? | Notes |
| :--- | :---: | :--- |
| `SOCS` | **Yes** | Cookie consent. Without it, Google redirects to `consent.google.com`. |
| `NID` | **Yes** | `HttpOnly` session/preferences cookie. Missing or expired `NID` triggers `enablejs` with 0 results. |
| `DV` | Strongly recommended | Set **after a real search inside the browser**. Without `DV`, fresh profiles often hit `enablejs` or `429`. |
| `AEC`, `SEARCH_SAMESITE`, `__Secure-STRP`, `SG_SS` | Contextual | Generated during navigation and JS challenges (`SG_SS`). Sending all `.google.com` cookies is most reliable. |

`document.cookie` cannot read `HttpOnly` cookies (`NID`, `AEC`, `SG_SS`, `__Secure-ENID`), which is why the helper reads them through `ICoreWebView2CookieManager`.

When using a cookie file, `google_http_search.py` automatically merges incoming `Set-Cookie` headers from Google and rewrites the file to keep cookies fresh.

## 3. Dual HTML Parser & Response Classification

`parse_google_response(html_text, final_url, status_code)` classifies every response into:

- `ok` — organic results parsed.
- `login_required` — *"Sign in to continue"* wall.
- `challenge_js` — `enablejs`, `SG_SS`, or `/httpservice/retry/`.
- `rate_limited` — HTTP `429`.
- `sorry` — `/sorry/` redirect or unusual traffic page.
- `consent` — `consent.google.*` redirect or consent screen.
- `no_results` — no organic blocks and no known block signature.

HTML parsers:

- **`_parse_gbv_blocks` (`gbv=1`):** parses `div.Gx5Zad` blocks (`h3`, `a[href]`, `div.AKfAgb`, `div.H66NU`).
- **`_parse_modern_blocks` (`udm=25`):** starts from `h3` inside `a[href]` (`http`, `/url?`, `/goto?`), walks up to the parent container (`MjjYud`, `N54PNb`, `tF2Cxc`, or `Gx5Zad`), deduplicates per block to skip sitelinks, and extracts `cite` and snippet (`div.VwiC3b, div[data-sncf], span.aCOpRe`).

## 4. Resolving Opaque Links (`/url?q=CAES...` & `/goto?url=CAES...`)

Organic links are opaque and resolved via `GET` (`allow_redirects=False`) using the same cookies and the `Referer` of the originating results page:

1. **HTTP `302` (`Location`):** directly returns the destination URL.
2. **HTTP `200` (verification interstitial):** embeds `redirectUrl`, `delayMillis`, and `autoContinueMillis` in JS.
   - Only **`delayMillis`** must be awaited (requesting earlier returns `400`).
   - **`autoContinueMillis`** can be ignored (it only controls the browser's auto-click button timer), saving ~3 s per challenge.
   - If `delayMillis` exceeds `--max-resolve-wait` (default 10 s), the link is skipped instead of stalling the batch.

Resolution runs **in parallel** (`--resolve-workers 4`) and **always directly without a proxy** (`trust_env=False`, `proxies={}`).

# Proxy Strategy Findings (`modo_estable.py`)

## Summary: What Actually Stays Stable

The most reliable workflow observed with sticky residential proxies is **1 session = 1 sticky IP + fresh temporary WebView2 profile + `curl_cffi`**:

1. **Obtain primed cookies through a specific sticky IP (session S):**
   - Launch a temporary copy of `micronavegador.exe` with a **fresh WebView2 profile** (never reuse a persistent profile that may be flagged).
   - Visit an actual Google search query to prime cookies (`SOCS`, `NID`, `DV`...).
   - If `/sorry` appears, discard that IP and try a new sticky `sessid` with a fresh profile.
   - Optionally fall back to a direct browser launch if the proxy pool fails repeatedly.
2. **Fetch all 10 pages over HTTP with `curl_cffi` (`impersonate="chrome"`) using that SAME sticky IP S:**
   - Sequential requests with a ~0.4–0.6 s pause between pages.
   - Page 1 with `gbv=1`; pages 2–10 with `udm=25&start=...`.
   - Do not jump IPs between pages.
3. **Rotate the entire session on any page failure (`challenge_js`, `sorry`, `login_required`):**
   - New sticky IP + fresh temporary profile + newly primed cookies + retry.

## Test Results (`same_ip` Strategy with `curl_cffi`)

Using `test_proxy_estable.py --strategy same_ip --client curl` with a fresh temporary profile:

| Query | Browser attempts to clean IP | OK Pages | Outcome |
| :--- | :---: | :---: | :--- |
| `rust webview2` | 2 | **10/10** | ✅ 27.0 s total (~0.7–1.6 s/page) |
| `rust webview2` | 4 | 3/10 then `login_required` | ❌ rotate full session |
| `docker compose` | 8 | **10/10** | ✅ 67.8 s (includes 8 browser tries) |
| `python asyncio` | 7 | **10/10** | ✅ 99.3 s (includes 7 browser tries) |

- Once a clean sticky session is established, all 10 pages succeed **10/10** over pure HTTP with `curl_cffi` at ~0.8 s/page.
- The main bottleneck is finding a sticky IP that does not trigger `/sorry` in the browser (2–8 attempts depending on proxy pool pressure).

## Key Lessons

- **Persistent profiles degrade:** after dozens of consecutive test runs, the persistent WebView2 profile and `output/` cookies got flagged and returned `/sorry` on almost every IP. Fresh temporary profiles resolve cleanly in ~2–5 s.
- **Homepage-only cookies do not prime:** collecting cookies from `google.com` without running an actual search produced `challenge_js` across every tested IP.
- **`/sorry` waves:** heavy back-to-back testing can trigger temporary `/sorry` waves across both residential IPs and direct connections. Rotating full sessions or switching exit countries recovers once rate limits cool down.

## Runner Script

Implemented in `modo_estable.py`:

```powershell
python modo_estable.py "rust webview2"
python modo_estable.py "docker compose" --browser-tries 10 --session-tries 3 --delay 0.4 --save-cookies
```

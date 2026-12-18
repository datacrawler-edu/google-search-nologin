# Benchmark Results: `requests` vs `curl_cffi`

- **Date:** 2026-12-18
- **Environment:** Windows, Python 3.13.3, `requests 2.34.2`, `curl_cffi 0.15.0` (`impersonate="chrome"`)
- **Proxy:** DataImpulse sticky residential, country `es`, identical exit IP for both clients on every page
- **Cookies:** identical for both clients (`SOCS`, `NID`, `DV`, `AEC`, `__Secure-STRP`)
- **Sample:** 2 rounds × 10 pages = **20 pairs** (queries `rust webview2` and `docker compose`), pages 1–10 (page 1 with `gbv=1`; pages 2–10 with `udm=25`)
- **Ordering:** alternated per page to eliminate order bias

## First Attempt (Same Sticky IP, Same Page, Identical Cookies)

| Metric | `requests` | `curl_cffi` (`chrome`) | Difference |
| :--- | ---: | ---: | :--- |
| First-attempt success | 16/20 (80.0%) | **17/20 (85.0%)** | +5 pts |
| Response types | `ok` 16 · `challenge_js` 4 | `ok` 17 · `challenge_js` 3 | 1 fewer challenge |
| Mean latency (OK pages) | 1.522 s | **0.923 s** | **−39% (1.65× faster)** |
| Median latency (OK pages) | 1.440 s | **0.866 s** | **−40%** |
| p90 latency (OK pages) | 1.808 s | **1.011 s** | −44% |
| Mean latency (all requests) | 1.539 s | **0.910 s** | −41% |
| Mean payload size (OK) | ~357 KB | ~375 KB | similar |

- `curl_cffi` was faster in **20 out of 20 pairs** (median speedup **1.72×**).
- On round 2 page 10 (`docker compose`), using the **exact same IP and cookies**, `requests` hit `challenge_js` while `curl_cffi` returned `ok` with 10 organic results.
- On the other 3 blocked pages of round 2 (pages 6, 7, and 8), both clients received `challenge_js` and remained blocked across 4 fresh IPs.

## Eventual Success (Retrying with Fresh IPs on First-Attempt Failure)

| Metric | `requests` | `curl_cffi` |
| :--- | ---: | ---: |
| Final OK pages | 17/20 (85%) | 17/20 (85%) |
| Pages requiring retry | 4 | **3** |
| Mean attempts to OK | 1.18 | **1.00** |
| Mean total time per OK page | 1.89 s | **0.92 s** |

## Complementary Test (Google Homepage via Proxy, 10 Alternated Samples)

- `requests`: 10/10 HTTP 200 · mean 1.49 s · median 1.17 s
- `curl_cffi`: 10/10 HTTP 200 · mean **1.10 s** · median **0.84 s**

## Conclusion

`curl_cffi` with `impersonate="chrome"` is clearly **faster** (~1.7× median) and slightly **more resilient** against borderline `challenge_js` responses on the same IP, while behaving identically during IP-level `/sorry` waves. The gain comes from emulating Chrome's TLS/HTTP2 fingerprint instead of Python/OpenSSL.

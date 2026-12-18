# Local HTTP API (`127.0.0.1:8765`)

While `micronavegador.exe` is running (visible or `--headless`), it exposes a localhost-only HTTP API at `http://127.0.0.1:8765`.

## Endpoints

| Endpoint | Description |
| :--- | :--- |
| `GET /status` | Micro-browser status, current URL, and *RAM Saver* state. |
| `GET /cookies` | JSON with all Google cookies (including `HttpOnly`) and `cookie_header`. Accepts `?uri=...` (default `https://www.google.com`). |
| `GET /html` | Current rendered DOM HTML (`text/html`). |
| `GET /results` | JSON containing `url`, `title`, `requires_user_action`, `results`, and `html` for the current page. |
| `GET /search?q=query` | Navigates to Google Search, waits for load completion, and returns JSON results and rendered HTML. |

## Examples

### PowerShell

```powershell
# Fetch Google cookies (including HttpOnly)
Invoke-RestMethod "http://127.0.0.1:8765/cookies"

# Run a browser-rendered search
$res = Invoke-RestMethod "http://127.0.0.1:8765/search?q=rust+webview2"
$res.results | Format-Table title, url
```

### Python

```python
import requests

# 1) Fetch current cookies (including HttpOnly)
cookies = requests.get("http://127.0.0.1:8765/cookies").json()
print("Cookie header:", cookies["cookie_header"])

# 2) Run a rendered search via the micro-browser
data = requests.get("http://127.0.0.1:8765/search", params={"q": "python httpx"}).json()
if data["requires_user_action"]:
    print("Complete consent or human verification in the visible window.")
else:
    for r in data["results"]:
        print(r["title"], "->", r["url"])
```

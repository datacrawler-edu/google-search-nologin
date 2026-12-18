# API HTTP local del micronavegador (`127.0.0.1:8765`)

Mientras `micronavegador.exe` está en ejecución (visible o con `--headless`), expone una API local accesible únicamente en `127.0.0.1:8765`.

## Endpoints

| Endpoint | Descripción |
| :--- | :--- |
| `GET /status` | Estado del micronavegador, URL actual y si el modo *Ahorro RAM* está activo. |
| `GET /cookies` | JSON con todas las cookies de Google (incluidas `HttpOnly`) y la cadena `cookie_header`. Acepta `?uri=...` (por defecto `https://www.google.com`). |
| `GET /html` | HTML renderizado actual (`text/html`). |
| `GET /results` | JSON con `url`, `title`, `requires_user_action`, `results` y `html` de la página actual. |
| `GET /search?q=consulta` | Navega a Google Search con la consulta, espera a que cargue y devuelve JSON con resultados y HTML renderizado. |

## Ejemplos

### PowerShell

```powershell
# Obtener cookies de Google (incluidas HttpOnly)
Invoke-RestMethod "http://127.0.0.1:8765/cookies"

# Buscar en Google a través del micronavegador
$res = Invoke-RestMethod "http://127.0.0.1:8765/search?q=rust+webview2"
$res.results | Format-Table title, url
```

### Python

```python
import requests

# 1) Consultar cookies actuales (incluyendo HttpOnly)
cookies = requests.get("http://127.0.0.1:8765/cookies").json()
print("Cookie header:", cookies["cookie_header"])

# 2) Realizar búsqueda renderizada por el micronavegador
data = requests.get("http://127.0.0.1:8765/search", params={"q": "python httpx"}).json()
if data["requires_user_action"]:
    print("Completa el consentimiento o verificación en la ventana visible.")
else:
    for r in data["results"]:
        print(r["title"], "->", r["url"])
```

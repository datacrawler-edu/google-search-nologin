# Protocolo HTTP, cookies y bypass `udm=25`

## 1. El muro de inicio de sesión y `udm=25`

Desde el **16 de diciembre de 2026**, Google muestra *«Inicia sesión para continuar»* a partir de `start=20/30` en la búsqueda web clásica (sin `udm`, con `udm=14` o con `gbv=1`).

Al usar **`udm=25`** sobre la página moderna completa, Google sigue devolviendo los resultados orgánicos reales de la pestaña «Todo» en todas las páginas (`start=0, 10, ..., 90`; ~92–100 resultados totales, con 3–4 en la última página) sin login y sin caché.

Estrategia híbrida aplicada por los scripts:

- **Página 1 (hasta 10 resultados):** `gbv=1` (~55–65 KB, bloques `div.Gx5Zad`).
- **Páginas 2–10 (`start=10..90`):** `udm=25` (~350–400 KB, página moderna completa).
- **No combinar `udm=25` con `gbv=1`:** el parámetro solo funciona sobre la página moderna.

### Petición HTTP exacta

```http
GET /search?q=rust+webview2&hl=es&udm=25&start=30 HTTP/1.1
Host: www.google.com
User-Agent: Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/143.0.0.0 Safari/537.36 Edg/143.0.0.0
Accept: text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8
Accept-Language: es-ES,es;q=0.9,en;q=0.8
Cookie: SOCS=...; NID=...; DV=...; AEC=...; SEARCH_SAMESITE=...; __Secure-STRP=...
```

Ejemplo rápido con `curl` en PowerShell (página 1):

```powershell
$cookie = (Get-Content output\cookie_header.txt -Raw).Trim()
curl.exe -s "https://www.google.com/search?q=rust+webview2&hl=es&gbv=1" `
  -H "User-Agent: Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/143.0.0.0 Safari/537.36 Edg/143.0.0.0" `
  -H "Accept-Language: es-ES,es;q=0.9,en;q=0.8" `
  -H "Cookie: $cookie" -o output\curl_search.html
```

## 2. Cookies necesarias (`HttpOnly`)

| Cookie | ¿Imprescindible? | Notas |
| :--- | :---: | :--- |
| `SOCS` | **Sí** | Consentimiento de cookies. Sin ella Google redirige a `consent.google.com`. |
| `NID` | **Sí** | Cookie `HttpOnly` de sesión/preferencias. Sin ella o caducada Google devuelve `enablejs` con 0 resultados. |
| `DV` | Muy recomendable | Aparece **tras una búsqueda real en el navegador**. Sin `DV`, un perfil recién creado suele recibir `enablejs` o `429`. |
| `AEC`, `SEARCH_SAMESITE`, `__Secure-STRP`, `SG_SS` | Contextual | Generadas al visitar/buscar (`SG_SS` corresponde al reto JS). Conviene enviar todas las cookies de `.google.com`. |

`document.cookie` no puede leer cookies `HttpOnly` (`NID`, `AEC`, `SG_SS`, `__Secure-ENID`). Por eso el micronavegador usa `ICoreWebView2CookieManager`.

Además, cuando se trabaja con un archivo de cookies, `google_http_search.py` fusiona las cabeceras `Set-Cookie` que devuelve Google y reescribe el archivo para mantenerlo actualizado.

## 3. Parseo dual y clasificación de respuestas

`parse_google_response(html_text, final_url, status_code)` clasifica cada respuesta en:

- `ok` — resultados extraídos.
- `login_required` — muro *«Inicia sesión para continuar»*.
- `challenge_js` — reto `enablejs`, `SG_SS` o `/httpservice/retry/`.
- `rate_limited` — HTTP `429`.
- `sorry` — redirección a `/sorry/` o aviso de tráfico inusual.
- `consent` — redirección a `consent.google.*` o aviso *«Antes de continuar»*.
- `no_results` — sin bloques orgánicos ni patrones de bloqueo conocidos.

Parsers de HTML:

- **`_parse_gbv_blocks` (`gbv=1`):** selecciona `div.Gx5Zad` con `h3`, `a[href]`, `div.AKfAgb` (URL visible) y `div.H66NU` (snippet).
- **`_parse_modern_blocks` (`udm=25`):** parte de `h3` dentro de `a[href]` (`http`, `/url?`, `/goto?`), sube al contenedor (`MjjYud`, `N54PNb`, `tF2Cxc` o `Gx5Zad`), deduplica por bloque para omitir sitelinks y extrae `cite` y snippet (`div.VwiC3b, div[data-sncf], span.aCOpRe`).

## 4. Resolución de enlaces opacos (`/url?q=CAES...` y `/goto?url=CAES...`)

Los enlaces orgánicos son opacos y se resuelven con un `GET` (`allow_redirects=False`) enviando las mismas cookies y el `Referer` de su propia página de resultados:

1. **HTTP `302` (`Location`):** devuelve directamente la URL final.
2. **HTTP `200` (*«Verificando tu solicitud»*):** incluye en JS `redirectUrl`, `delayMillis` y `autoContinueMillis`.
   - Solo hace falta esperar **`delayMillis`** (pedir antes devuelve `400`).
   - Se ignora **`autoContinueMillis`** (solo controla el temporizador del botón «Continuar» en navegador), ahorrando ~3 s por reto.
   - Si `delayMillis` supera `--max-resolve-wait` (10 s por defecto), ese enlace se deja sin resolver para no bloquear el lote.

La resolución se ejecuta **en paralelo** (`--resolve-workers 4`) y **siempre sin proxy** (`trust_env=False`, `proxies={}`).

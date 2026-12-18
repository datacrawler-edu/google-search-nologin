# Micronavegador para Google Search (`udm=25`)

![Platform](https://img.shields.io/badge/platform-Windows%2010%2F11-0078D6?logo=windows&logoColor=white)
![Rust](https://img.shields.io/badge/Rust-WebView2-orange?logo=rust&logoColor=white)
![Python](https://img.shields.io/badge/Python-3.10%2B-3776AB?logo=python&logoColor=white)
![License](https://img.shields.io/badge/license-MIT-green)

Micro-navegador nativo en **Windows (Rust + Win32 + WebView2)** combinado con un cliente **HTTP puro en Python (`curl_cffi` / `requests`)** para recuperar hasta **10 páginas reales de Google Search (~93–100 resultados)** sin iniciar sesión.

Desde el **16 de diciembre de 2026**, Google impuso el muro *«Inicia sesión para continuar»* a partir de `start=20/30` en la búsqueda web clásica (sin `udm`, `udm=14` o `gbv=1`). Este proyecto documenta e implementa la solución híbrida basada en **`udm=25`** + cookies `HttpOnly` primadas en WebView2.

## Arquitectura

```mermaid
flowchart LR
    A["Micronavegador Rust + WebView2\n(perfil temporal nuevo, --headless)"] -->|"Cookies HttpOnly primadas\n(SOCS, NID, DV)"| B["Python + curl_cffi\n(impersonate='chrome')"]
    P["Proxy residencial\n(1 IP sticky por sesión)"] -.-> A
    P -.->|"Pág. 1: gbv=1\nPágs. 2-10: udm=25"| B
    B -->|"HTML orgánico"| C["Parser dual\n(_parse_gbv / _parse_modern)"]
    C -->|"Enlaces /goto?url=CAES..."| D["Resolución directa\n(sin proxy, en paralelo)"]
```

## Métricas del micronavegador

- **Ejecutable (`release`):** `319.0 KB` (`326,656` bytes).
- **RAM del proceso host en reposo:** `~2.6 MB` *working set* (`~2.9 MB` privada) tras `SetProcessWorkingSetSize`.
- **WebView2 asociado (`--headless`):** 6 procesos (sin proceso GPU), `~110–123 MB` privados totales.
- **Optimizaciones activas:** perfil `release` agresivo (`opt-level = "z"`, LTO, `codegen-units = 1`, `panic = "abort"`, `strip = true`), `--renderer-process-limit=1`, `--js-flags=--max-old-space-size=64`, `--disable-gpu`, bloqueo de imágenes/vídeos/fuentes vía `WebResourceRequested` (modo *Ahorro RAM*).

## Requisitos

- **Windows 10/11** con runtime de **Microsoft Edge WebView2**.
- **Rust** (`cargo`) para compilar el ejecutable.
- **Python 3.10+**.

## Inicio rápido

```powershell
# 0. Clonar el repositorio
git clone https://github.com/datacrawler-edu/google-search-nologin.git
cd google-search-nologin

# 1. Compilar el micronavegador (genera target\release\micronavegador.exe)
cargo build --release

# 2. Instalar dependencias de Python
pip install -r requirements.txt

# 3. (Opcional) Configurar proxy residencial
Copy-Item proxy.txt.example proxy.txt
# Edita proxy.txt con tus credenciales locales (esta ignorado en .gitignore)
```

### Proxy residencial (opcional)

Para extraer las 10 páginas de forma estable o en paralelo sin caer en `/sorry/`, el proyecto está probado con proxies residenciales *sticky* de **[DataImpulse](https://dataimpulse.com/?aff=bac5d002-33e1-491f-858a-6ca850abbbb0&utm_source=github-google-search-nologin)** *(enlace de afiliado)*. Copia `proxy.txt.example` a `proxy.txt` y añade tus credenciales locales; tienes todos los detalles y parámetros en [docs/PROXY_Y_ESTABILIDAD.md](docs/PROXY_Y_ESTABILIDAD.md).

## Uso

### Modo estable recomendado (`modo_estable.py`)

Aplica la estrategia que mejor resultado dio en las pruebas: **1 sesión = 1 IP sticky + perfil WebView2 temporal nuevo + cookies primadas con una búsqueda real + `curl_cffi` (`impersonate="chrome"`)** en secuencia.

```powershell
python modo_estable.py "rust webview2"
python modo_estable.py "docker compose" --browser-tries 10 --session-tries 3 --delay 0.4 --save-cookies
```

### Cliente principal (`google_http_search.py`)

```powershell
# Búsqueda completa (página 1)
python google_http_search.py "rust webview2"

# Página 4 real (puestos 31-40) usando cookies guardadas
python google_http_search.py "rust webview2" --page 4 --cookie-file output\cookie_header.txt --no-launch --no-resolve

# Hasta 100 resultados reales (páginas 1-10)
python google_http_search.py "rust webview2" --limit 100 --no-resolve --json -o output\search.json

# Sin proxy
python google_http_search.py "rust webview2" --no-proxy
```

### Demo y benchmarks incluidos

- `demo_10_paginas.py` — Demostración visual página a página (puestos 1–100).
- `bench_curl_cffi.py` — Comparativa controlada `requests` vs `curl_cffi` sobre la misma IP sticky y cookies idénticas.
- `test_http_estrategias.py` y `test_proxy_estable.py` — Pruebas de estrategias `same_ip`, `separate_ip` y `rotating`.

## Resultados de referencia

| Métrica (`requests` vs `curl_cffi`, 20 pares) | `requests` | `curl_cffi` (`chrome`) |
| :--- | :---: | :---: |
| Éxito al primer intento | 16/20 (80,0 %) | **17/20 (85,0 %)** |
| Latencia media (OK) | 1,522 s | **0,923 s** (−39 %) |
| Latencia mediana (OK) | 1,440 s | **0,866 s** (−40 %) |
| Más rápido en | — | **20/20 pares** (mediana 1,72×) |

Más detalle en [bench/RESULTADOS.md](bench/RESULTADOS.md) y [bench/ESTRATEGIAS_PROXY.md](bench/ESTRATEGIAS_PROXY.md).

## API HTTP local del micronavegador (`127.0.0.1:8765`)

| Endpoint | Descripción |
| :--- | :--- |
| `GET /status` | Estado del micronavegador, URL actual y modo *Ahorro RAM*. |
| `GET /cookies` | Todas las cookies de Google (incluidas `HttpOnly`: `NID`, `AEC`, `SG_SS`, `__Secure-ENID`) y `cookie_header`. |
| `GET /html` | HTML renderizado actual. |
| `GET /results` | JSON con `url`, `title`, `requires_user_action`, `results` y `html`. |
| `GET /search?q=...` | Navega a Google Search en WebView2 y devuelve resultados y HTML. |

El ejecutable acepta `--headless` (`--hidden` / `--silent`) para ejecutarse sin ventana visible ni entrada en la barra de tareas.

## Documentación completa

- [docs/ARQUITECTURA.md](docs/ARQUITECTURA.md) — Micronavegador Rust + Win32 + WebView2, optimizaciones de RAM/tamaño y modo `--headless`.
- [docs/COOKIES_Y_HTTP.md](docs/COOKIES_Y_HTTP.md) — Bypass `udm=25`, cookies `HttpOnly`, petición HTTP exacta, parseo dual y resolución rápida de `/goto`.
- [docs/PROXY_Y_ESTABILIDAD.md](docs/PROXY_Y_ESTABILIDAD.md) — Configuración de `proxy.txt`, estrategia `same_ip` (`modo_estable.py`) y opciones de CLI.
- [docs/API_LOCAL.md](docs/API_LOCAL.md) — Referencia de la API local `127.0.0.1:8765` con ejemplos en PowerShell y Python.
- [bench/RESULTADOS.md](bench/RESULTADOS.md) — Benchmark completo `requests` vs `curl_cffi`.
- [bench/ESTRATEGIAS_PROXY.md](bench/ESTRATEGIAS_PROXY.md) — Hallazgos de las estrategias de proxy.

## Aviso y uso responsable

Este repositorio se publica con fines educativos y de investigación técnica. `udm=25` es un parámetro interno no documentado de Google y puede cambiar o dejar de funcionar en cualquier momento. Respeta siempre los términos de servicio de los sitios que consultes y no compartas ni subas cookies reales ni credenciales de proxy (`proxy.txt`).

## Licencia

Distribuido bajo licencia [MIT](LICENSE).

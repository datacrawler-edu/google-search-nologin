# Arquitectura del proyecto

El proyecto separa la obtención de **cookies de sesión (`HttpOnly`)** de la **extracción HTTP de resultados** para evitar levantar un navegador completo en cada consulta.

```mermaid
flowchart LR
    A["Micronavegador Rust + Win32 + WebView2\n(perfil temporal nuevo, --headless)"] -->|"GET /cookies\n(SOCS, NID, DV...)"| B["Cliente Python\n(curl_cffi impersonate='chrome')"]
    P["Proxy residencial\n(1 IP sticky por sesión)"] -.->|"LocalProxyForwarder\n(MICRONAV_PROXY_SERVER)"| A
    P -.->|"Pág. 1: gbv=1\nPágs. 2-10: udm=25"| B
    B -->|"HTML orgánico"| C["Parser dual\n(_parse_gbv / _parse_modern)"]
    C -->|"Enlaces /url y /goto"| D["Resolución directa\n(sin proxy, en paralelo)"]
```

## Componentes

| Componente | Archivo | Responsabilidad |
| :--- | :--- | :--- |
| **Micronavegador (UI / WebView2)** | `src/main.rs` | Ventana Win32 mínima (o `--headless` con `SW_HIDE`), flags de bajo consumo en WebView2, bloqueo de recursos pesados, aceptación automática de consentimiento y lectura de cookies desde `ICoreWebView2CookieManager`. |
| **Puente HTTP local** | `src/http_bridge.rs` | Servidor TCP ligero en `127.0.0.1:8765` que envía comandos al hilo Win32 mediante `mpsc::sync_channel` y `PostMessageW`. |
| **Modelos** | `src/models.rs` | Estructuras JSON (`serde`), decodificación de URLs y comandos internos `UiCommand`. |
| **Cliente HTTP completo** | `google_http_search.py` | Gestión de cookies, soporte de proxies (sticky/rotating), paginación `gbv=1` + `udm=25`, parseo dual y resolución paralela de enlaces opacos. |
| **Modo estable** | `modo_estable.py` | Estrategia `same_ip`: 1 IP sticky + copia temporal del ejecutable con perfil WebView2 limpio + cookies primadas + `curl_cffi` secuencial. |
| **Demo y pruebas** | `demo_10_paginas.py`, `bench_curl_cffi.py`, `test_http_estrategias.py`, `test_proxy_estable.py` | Scripts reproducibles para probar las 10 páginas y comparar clientes/estrategias de proxy. |

## Optimizaciones del ejecutable Rust + WebView2

- **Tamaño del binario (`release`):** `319.0 KB` (`326,656` bytes).
  ```toml
  [profile.release]
  opt-level = "z"
  lto = true
  codegen-units = 1
  panic = "abort"
  strip = true
  ```
- **RAM del proceso host en reposo:** `~2.6 MB` *working set* (`~2.9 MB` privada), recortada con `SetProcessWorkingSetSize` al iniciar, al quedar WebView2 listo y tras cada petición de la API local.
- **WebView2 asociado (`--headless`):** 6 procesos (sin proceso GPU), `~110–123 MB` privados totales.
- **Flags activos por defecto:**
  - `--renderer-process-limit=1`
  - `--js-flags=--max-old-space-size=64`
  - `--blink-settings=imagesEnabled=false`
  - `--disable-gpu --disable-software-rasterizer --in-process-gpu --disable-accelerated-2d-canvas`
  - Sin extensiones, sync, component-update, crash-reporter, phishing ni servicios de Edge en segundo plano.
- **Modo *Ahorro RAM*:** intercepta `WebResourceRequested` y bloquea imágenes, vídeos y fuentes manteniendo HTML, JS y XHR/Fetch intactos.

## Modo `--headless`

```powershell
.\target\release\micronavegador.exe --headless
```

También acepta `--hidden` y `--silent`. Arranca exactamente igual (perfil, WebView2 y API `127.0.0.1:8765`), pero mantiene la ventana oculta (`SW_HIDE`) sin presencia en la barra de tareas.

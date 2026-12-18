# Resultados del benchmark: `requests` vs `curl_cffi`

- Fecha: 2026-12-18 16:58
- Entorno: Windows, Python 3.13.3, `requests 2.34.2`, `curl_cffi 0.15.0` (`impersonate="chrome"`)
- Proxy: DataImpulse residencial sticky, país `es`, misma IP de salida para ambos clientes en cada página
- Cookies: las mismas para ambos clientes (`SOCS`, `NID`, `DV`, `AEC`, `__Secure-STRP`)
- Muestra: 2 rondas × 10 páginas = **20 pares** (consultas `rust webview2` y `docker compose`), páginas 1–10 (pág. 1 con `gbv=1`; págs. 2–10 con `udm=25`)
- Orden alternado por página para evitar sesgo de orden
- JSON completo: `bench/bench_curl_cffi_20261218_165819.json`

## Primer intento (misma IP sticky, misma página, cookies idénticas)

| Métrica | `requests` | `curl_cffi` (chrome) | Diferencia |
| :--- | ---: | ---: | :--- |
| Éxito primer intento | 16/20 (80,0 %) | **17/20 (85,0 %)** | +5 pts |
| Tipos recibidos | `ok` 16 · `challenge_js` 4 | `ok` 17 · `challenge_js` 3 | 1 reto menos |
| Latencia media (páginas OK) | 1,522 s | **0,923 s** | **−39 % (1,65× más rápido)** |
| Latencia mediana (páginas OK) | 1,440 s | **0,866 s** | **−40 %** |
| Latencia p90 (páginas OK) | 1,808 s | **1,011 s** | −44 % |
| Latencia media (todas, incl. bloqueos) | 1,539 s | **0,910 s** | −41 % |
| Bytes medios de página OK | ~357 KB | ~375 KB | similar |

- `curl_cffi` fue más rápido en **20 de 20 pares** (velocidad mediana **1,72×**).
- En la página 10 de la ronda 2 (`docker compose`), con la **misma IP y cookies**, `requests` recibió `challenge_js` y `curl_cffi` obtuvo `ok` con 10 resultados.
- En las otras 3 páginas bloqueadas de la ronda 2 (págs. 6, 7 y 8) ambos clientes recibieron `challenge_js` y tampoco pasaron con 4 IPs nuevas seguidas.

## Éxito eventual (reintentando con IPs nuevas si falla el primer intento)

| Métrica | `requests` | `curl_cffi` |
| :--- | ---: | ---: |
| Páginas con resultado final | 17/20 (85 %) | 17/20 (85 %) |
| Páginas que necesitaron reintento | 4 | **3** |
| Intentos medios hasta OK | 1,18 | **1,00** |
| Tiempo medio total por página OK | 1,89 s | **0,92 s** |

## Prueba complementaria (home de Google por proxy, 10 muestras alternas)

- `requests`: 10/10 HTTP 200 · media 1,49 s · mediana 1,17 s
- `curl_cffi`: 10/10 HTTP 200 · media **1,10 s** · mediana **0,84 s**

## Conclusión

`curl_cffi` con `impersonate="chrome"` es claramente **más rápido** (≈1,7× en mediana) y algo **más estable** frente a retos `challenge_js` en la misma IP (1 página más resuelta en el primer intento y 1 reintento menos), con el mismo comportamiento ante bloqueos `/sorry` de IP. La mejora viene del fingerprint TLS/HTTP2 de Chrome que `curl_cffi` emula; `requests` usa TLS de Python/OpenSSL.

Nota: una segunda tanda extra ejecutada a las 16:59 coincidió con una ejecución en paralelo (`demo_10_paginas.py "consultor seo"`) y con una oleada de `/sorry`; no se incluye en esta comparativa.

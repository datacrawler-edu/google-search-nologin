# Estrategia estable con proxy (hallazgos de las pruebas)

## Resumen: qué forma de trabajar es la estable

La forma más estable encontrada con el proxy DataImpulse es **una sesión = una IP sticky + perfil de navegador nuevo + curl_cffi**, así:

1. **Obtener cookies primadas con el micronavegador por una IP sticky concreta (sesión S)**.
   - Se lanza una copia temporal del `.exe` con **perfil WebView2 nuevo** (tmp), no el perfil persistente que pueda estar flagrado.
   - El navegador carga Google y visita la búsqueda para primar cookies (`SOCS`, `NID`, etc.).
   - Si cae en `/sorry`, se descarta esa IP y se prueba otra IP sticky nueva (otro `attempt`/`sessid`), con perfil nuevo.
   - Si el proxy falla muchos intentos, se puede usar navegador directo como fallback para las cookies.

2. **Pedir las 10 páginas por HTTP con `curl_cffi` (`impersonate="chrome"`) usando ESA MISMA IP sticky S**.
   - Secuencial, con pausa de ~0.4–0.6 s entre páginas.
   - Página 1 con `gbv=1`; páginas 2–10 con `udm=25&start=...`.
   - La misma IP que obtuvo las cookies usa todas las páginas: no se salta de IP en cada página.

3. **Si una página falla (`challenge_js`, `sorry`, `login_required`, etc.), rotar la sesión completa**:
   - nueva IP sticky + nuevo perfil temporal + nuevas cookies + reintentar las 10 páginas.

## Pruebas realizadas

### 1. `requests` vs `curl_cffi` (misma IP y cookies, 20 pares)

| Métrica | requests | curl_cffi (chrome) |
| :--- | ---: | ---: |
| Éxito primer intento | 16/20 (80 %) | **17/20 (85 %)** |
| Latencia media (OK) | 1,522 s | **0,923 s** |
| Mediana (OK) | 1,440 s | **0,866 s** |
| Más rápido en | — | **20/20 pares** (mediana 1,72×) |

Detalle en `bench/RESULTADOS.md` y `bench/bench_curl_cffi_20261218_165819.json`.

### 2. Estrategia `same_ip` (misma IP sticky navegador + 10 páginas, curl_cffi)

Con perfil temporal nuevo y navegador por proxy (`test_proxy_estable.py`, `--strategy same_ip --client curl`):

| Ensayo | Intentos navegador hasta IP limpia | Páginas OK | Resultado |
| :--- | :---: | :---: | :--- |
| `rust webview2` | 2 | 10/10 | ✅ 27,0 s total (páginas ~0,7–1,6 s cada una) |
| `rust webview2` | 4 | 3/10 luego `login_required` | ❌ rotar sesión completa |
| `docker compose` | 8 | 10/10 | ✅ 67,8 s (incluye 8 intentos de navegador) |
| `python asyncio` | 7 | 10/10 | ✅ 99,3 s (incluye 7 intentos de navegador) |

- Cuando la sesión sale limpia, las 10 páginas salen **10/10** por HTTP puro con `curl_cffi`, ~0,8 s por página.
- El cuello de botella es encontrar una IP sticky que no dé `/sorry` en el navegador; en las pruebas hizo falta entre 2 y 8 intentos según el momento del pool de DataImpulse.
- Un ensayo con cookies sin primar del todo dio `login_required` a partir de la página 4: por eso si falla una página hay que rotar sesión completa, no solo reintentar la página.

### 3. Cookies viejas vs cookies frescas / perfiles

- El perfil WebView2 persistente del proyecto y las cookies `output/` se fueron flagrando tras decenas de pruebas: con ellos Google devolvía `/sorry` en casi todas las IPs.
- Un **perfil nuevo** (copia temporal del `.exe`) obtiene cookies en ~2–5 s; con esas cookies frescas, las páginas HTTP funcionan en IPs limpias.
- Cookies solo de la home de Google (sin visitar búsqueda) **no priman**: daban `challenge_js` en todas las IPs probadas. Hace falta que el navegador visite una búsqueda real para primar.

### 4. Nota sobre las oleadas de `/sorry`

Tras muchas pruebas seguidas, Google devolvió `/sorry` de forma temporal incluso al navegador directo y a muchas IPs del proxy. No es un fallo del código: es rate-limit/bloqueo temporal por volumen de pruebas. En uso normal, con la estrategia anterior y rotando sesión, se recupera; si el pool está muy castigado, conviene esperar o usar otro país/plan.

## Script local implementado

`modo_estable.py` implementa esta estrategia:

```powershell
python modo_estable.py "rust webview2"
python modo_estable.py "docker compose" --browser-tries 10 --session-tries 3 --delay 0.4 --save-cookies
```

Opciones:
- `--browser-tries N`: IPs sticky a probar con el navegador si da `/sorry` (por defecto 10).
- `--direct-tries N`: intentos con navegador directo como fallback si el proxy falla (por defecto 3; `--no-direct-fallback` lo desactiva).
- `--ip-tries N`: IPs sticky a probar para páginas cuando las cookies vinieron del navegador directo.
- `--session-tries N`: sesiones completas a intentar si falla una página (por defecto 3).
- `--delay S`: pausa entre páginas (por defecto 0.5 s).
- `--save-cookies`: guarda las cookies ganadoras en `output/`.

Cada ejecución guarda JSON en `bench/modo_estable_<timestamp>.json`.

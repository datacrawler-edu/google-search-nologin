# Configuración de proxies y estabilidad (`modo_estable.py`)

## Archivo `proxy.txt`

Copia `proxy.txt.example` a `proxy.txt` y añade tus credenciales locales. `proxy.txt` está excluido en `.gitignore` y **no debe subirse nunca al repositorio**.

Formatos aceptados:

```text
usuario:contraseña@gw.dataimpulse.com:823
http://usuario:contraseña@host:puerto
host:puerto:usuario:contraseña
```

Con proxies DataImpulse, los parámetros se añaden en el usuario tras `__`:

```text
usuario__cr.es;sessid.<id>:contraseña@gw.dataimpulse.com:823
```

- `cr.<código>`: país de salida (`es` por defecto; `--proxy-country none` para no fijarlo; admite listas como `es,pt`).
- `sessid.<id>`: IP fija (*sticky*) ~30 minutos para ese identificador.
- `--proxy-mode rotating`: omite `sessid` para rotar IP por conexión.

## Estrategia más estable (`same_ip` en `modo_estable.py`)

1. **Copia temporal + perfil WebView2 nuevo:** evita arrastrar un perfil persistente flagrado tras muchas pruebas. El ejecutable se lanza en `--headless` con `MICRONAV_PROXY_SERVER` apuntando al túnel local (`LocalProxyForwarder`) de una IP sticky concreta.
2. **Primado real de cookies:** las cookies recogidas solo en la *home* de Google no priman (devuelven `challenge_js`). El micronavegador debe visitar una búsqueda real para obtener cookies funcionales (`SOCS`, `NID`, `DV`...). Si cae en `/sorry`, se descarta esa IP y se prueba otra.
3. **10 páginas por esa misma IP sticky:** `curl_cffi` (`impersonate="chrome"`) pide la página 1 con `gbv=1` y las páginas 2–10 con `udm=25&start=...` en secuencia con una pausa corta (`--delay 0.5`).
4. **Rotación completa ante fallo:** si una página devuelve `challenge_js`, `sorry` o `login_required`, se rota la sesión entera (nueva IP sticky + nuevo perfil temporal + cookies nuevas).

## Opciones principales

### `modo_estable.py`

```powershell
python modo_estable.py "rust webview2"
python modo_estable.py "docker compose" --browser-tries 10 --session-tries 3 --delay 0.4 --save-cookies
```

- `--browser-tries N`: IPs sticky a probar con el navegador si da `/sorry` (por defecto `10`).
- `--direct-tries N`: intentos con navegador directo como fallback (por defecto `3`; `--no-direct-fallback` lo desactiva).
- `--ip-tries N`: IPs sticky a probar cuando las cookies vinieron del navegador directo.
- `--session-tries N`: sesiones completas a intentar si falla una página (por defecto `3`).
- `--delay S`: pausa en segundos entre páginas (por defecto `0.5`).
- `--save-cookies`: guarda las cookies ganadoras en `output/`.

### `google_http_search.py`

```powershell
# Paralelo con un sessid distinto por página e intento
python google_http_search.py "rust webview2" --limit 100 --no-resolve --page-workers 6 --proxy-attempts 5 --proxy-timeout 12

# Forzar archivo de proxy / país / modo / sin proxy
python google_http_search.py "rust webview2" --proxy-file ruta\proxies.txt --proxy-country es
python google_http_search.py "rust webview2" --proxy "user:pass@host:port" --proxy-mode rotating
python google_http_search.py "rust webview2" --no-proxy
```

## Resolución de enlaces sin proxy

La resolución de `/url?q=CAES...` y `/goto?url=CAES...` es **siempre directa, sin proxy** (`trust_env=False`, `proxies={}`), reservando el proxy residencial exclusivamente para las peticiones a `/search`.

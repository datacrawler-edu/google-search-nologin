#![windows_subsystem = "windows"]

mod http_bridge;
mod models;

use crate::http_bridge::{start_http_bridge, HTTP_BIND_ADDR, WM_APP_CMD};
use crate::models::{url_encode, CookieInfo, CookiesPayload, PageExtraction, SearchResultItem, UiCommand};
use std::cell::RefCell;
use std::fs;
use std::path::PathBuf;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::mpsc::{self, Receiver, SyncSender};
use std::sync::Arc;
use webview2_com::Microsoft::Web::WebView2::Win32::{
    CreateCoreWebView2EnvironmentWithOptions, ICoreWebView2, ICoreWebView2Controller,
    ICoreWebView2Environment, ICoreWebView2EnvironmentOptions, ICoreWebView2_2,
    COREWEBVIEW2_WEB_RESOURCE_CONTEXT_ALL, COREWEBVIEW2_WEB_RESOURCE_CONTEXT_FONT,
    COREWEBVIEW2_WEB_RESOURCE_CONTEXT_IMAGE, COREWEBVIEW2_WEB_RESOURCE_CONTEXT_MEDIA,
};
use webview2_com::{
    string_from_pcwstr, CoTaskMemPWSTR, CoreWebView2EnvironmentOptions,
    CreateCoreWebView2ControllerCompletedHandler, CreateCoreWebView2EnvironmentCompletedHandler,
    ExecuteScriptCompletedHandler, GetCookiesCompletedHandler, NavigationCompletedEventHandler,
    WebResourceRequestedEventHandler,
};
use windows::core::{w, Interface, PCWSTR, PWSTR};
use windows::Win32::Foundation::{HINSTANCE, HWND, LPARAM, LRESULT, RECT, WPARAM};
use windows::Win32::Graphics::Gdi::{GetStockObject, DEFAULT_GUI_FONT, HBRUSH};
use windows::Win32::System::Com::{CoInitializeEx, CoUninitialize, COINIT_APARTMENTTHREADED};
use windows::Win32::System::LibraryLoader::GetModuleHandleW;
use windows::Win32::System::Threading::{GetCurrentProcess, SetProcessWorkingSetSize};
use windows::Win32::UI::WindowsAndMessaging::{
    CreateWindowExW, DefWindowProcW, DispatchMessageW, GetClientRect, GetMessageW, GetWindowTextW,
    MoveWindow, PostQuitMessage, RegisterClassW, SendMessageW, SetWindowTextW, ShowWindow,
    TranslateMessage, BM_GETCHECK, BM_SETCHECK, BS_AUTOCHECKBOX, BS_PUSHBUTTON, CS_HREDRAW,
    CS_VREDRAW, CW_USEDEFAULT, ES_AUTOHSCROLL, HMENU, MSG, SW_HIDE, SW_SHOW, WINDOW_EX_STYLE,
    WM_COMMAND, WM_DESTROY, WM_KEYDOWN, WM_SETFONT, WM_SIZE, WNDCLASSW, WS_BORDER, WS_CHILD,
    WS_OVERLAPPEDWINDOW, WS_TABSTOP, WS_VISIBLE,
};

const IDC_QUERY: usize = 101;
const IDC_BTN_GO: usize = 102;
const IDC_BTN_COOKIES: usize = 103;
const IDC_BTN_HTML: usize = 104;
const IDC_CHK_LITE: usize = 105;
const IDC_STATUS: usize = 106;

const TOOLBAR_H: i32 = 38;
const STATUS_H: i32 = 22;

const AUTO_ACCEPT_CONSENT_JS: &str = r#"(() => {
  const isConsentPage = location.hostname.startsWith("consent.google.");

  // 1) Botón estándar "Aceptar todo" en el modal de google.com (#L2AGLb)
  const l2 = document.getElementById("L2AGLb");
  if (l2 && l2.offsetParent !== null) {
    l2.click();
    return isConsentPage ? "clicked_nav" : "clicked_modal";
  }

  // 2) Página dedicada consent.google.com / consent.google.es
  if (isConsentPage) {
    const forms = Array.from(document.querySelectorAll('form[action*="consent"], form'));
    for (const form of forms) {
      const btns = Array.from(form.querySelectorAll('button, input[type="submit"]'));
      for (const b of btns) {
        const txt = ((b.innerText || b.value || b.getAttribute("aria-label") || "")).trim().toLowerCase();
        if (
          txt.includes("aceptar todo") ||
          txt.includes("accept all") ||
          txt.includes("estoy de acuerdo") ||
          txt.includes("i agree")
        ) {
          b.click();
          return "clicked_nav";
        }
      }
    }
  }

  // 3) Modal genérico de consentimiento dentro de google.com
  const dialog = document.querySelector('div[role="dialog"], div[aria-modal="true"]');
  if (dialog) {
    const btns = Array.from(dialog.querySelectorAll("button"));
    for (const b of btns) {
      const txt = ((b.innerText || b.getAttribute("aria-label") || "")).trim().toLowerCase();
      if (
        txt.includes("aceptar todo") ||
        txt.includes("accept all") ||
        txt.includes("estoy de acuerdo") ||
        txt.includes("i agree")
      ) {
        b.click();
        return "clicked_modal";
      }
    }
  }

  return "none";
})()"#;

const EXTRACT_JS: &str = r#"(() => {
  const url = location.href || "";
  const title = document.title || "";
  const requires_user_action =
    url.includes("/sorry/") ||
    !!document.querySelector('iframe[src*="recaptcha"]');

  const results = [];
  const seen = new Set();
  const headings = document.querySelectorAll('#search a h3, #rso a h3, a h3');
  for (const h3 of headings) {
    const a = h3.closest('a');
    if (!a || !a.href) continue;
    const href = a.href;
    if (seen.has(href) || href.startsWith('https://www.google.com/search')) continue;
    seen.add(href);
    const block = a.closest('div.g, div[data-sokoban-container], div.MjjYud') || a.parentElement?.parentElement;
    let snippet = "";
    if (block) {
      const sn = block.querySelector('div[data-sncf], div.VwiC3b, span.aCOpRe');
      if (sn) snippet = (sn.innerText || "").trim();
    }
    results.push({
      title: (h3.innerText || "").trim(),
      url: href,
      snippet
    });
  }
  return JSON.stringify({
    url,
    title,
    requires_user_action,
    results,
    html: document.documentElement ? document.documentElement.outerHTML : ""
  });
})()"#;

struct AppState {
    hwnd_query: HWND,
    hwnd_btn_go: HWND,
    hwnd_btn_cookies: HWND,
    hwnd_btn_html: HWND,
    hwnd_chk_lite: HWND,
    hwnd_status: HWND,
    env: Option<ICoreWebView2Environment>,
    controller: Option<ICoreWebView2Controller>,
    webview: Option<ICoreWebView2>,
    lite_mode: Arc<AtomicBool>,
    cmd_rx: Receiver<UiCommand>,
    pending_search: Option<SyncSender<Result<PageExtraction, String>>>,
}

thread_local! {
    static APP: RefCell<Option<AppState>> = const { RefCell::new(None) };
}

fn main() {
    // Modo headless: misma ventana/WebView2 pero oculta (sin ventana visible).
    // Se usa desde google_http_search.py para obtener/renovar cookies sin
    // mostrar ninguna ventana al usuario: micronavegador.exe --headless
    let headless = std::env::args().any(|a| {
        let a = a.to_ascii_lowercase();
        a == "--headless" || a == "--hidden" || a == "--silent"
    });

    unsafe {
        let _ = CoInitializeEx(None, COINIT_APARTMENTTHREADED);
    }

    let (cmd_tx, cmd_rx) = mpsc::channel::<UiCommand>();

    unsafe {
        let hinstance: HINSTANCE = GetModuleHandleW(None).unwrap_or_default().into();
        let class_name = w!("MicronavegadorGoogleClass");

        let wc = WNDCLASSW {
            style: CS_HREDRAW | CS_VREDRAW,
            lpfnWndProc: Some(wnd_proc),
            hInstance: hinstance,
            lpszClassName: class_name,
            hbrBackground: HBRUSH(5 as *mut std::ffi::c_void), // COLOR_WINDOW + 1
            ..Default::default()
        };
        RegisterClassW(&wc);

        let mut window_style = WS_OVERLAPPEDWINDOW;
        if !headless {
            window_style |= WS_VISIBLE;
        }

        let hwnd = CreateWindowExW(
            WINDOW_EX_STYLE(0),
            class_name,
            w!("Micronavegador — Google Search [RAM ultra-baja]"),
            window_style,
            CW_USEDEFAULT,
            CW_USEDEFAULT,
            1060,
            720,
            None,
            None,
            Some(hinstance),
            None,
        )
        .expect("No se pudo crear la ventana principal");

        let font = GetStockObject(DEFAULT_GUI_FONT);

        let hwnd_query = CreateWindowExW(
            WINDOW_EX_STYLE(0),
            w!("EDIT"),
            w!("https://www.google.com"),
            WS_CHILD | WS_VISIBLE | WS_BORDER | WS_TABSTOP | windows::Win32::UI::WindowsAndMessaging::WINDOW_STYLE(ES_AUTOHSCROLL as u32),
            6,
            6,
            520,
            26,
            Some(hwnd),
            Some(HMENU(IDC_QUERY as *mut _)),
            Some(hinstance),
            None,
        )
        .unwrap();

        let hwnd_btn_go = CreateWindowExW(
            WINDOW_EX_STYLE(0),
            w!("BUTTON"),
            w!("Buscar"),
            WS_CHILD | WS_VISIBLE | WS_TABSTOP | windows::Win32::UI::WindowsAndMessaging::WINDOW_STYLE(BS_PUSHBUTTON as u32),
            532,
            6,
            72,
            26,
            Some(hwnd),
            Some(HMENU(IDC_BTN_GO as *mut _)),
            Some(hinstance),
            None,
        )
        .unwrap();

        let hwnd_btn_cookies = CreateWindowExW(
            WINDOW_EX_STYLE(0),
            w!("BUTTON"),
            w!("Cookies"),
            WS_CHILD | WS_VISIBLE | WS_TABSTOP | windows::Win32::UI::WindowsAndMessaging::WINDOW_STYLE(BS_PUSHBUTTON as u32),
            610,
            6,
            76,
            26,
            Some(hwnd),
            Some(HMENU(IDC_BTN_COOKIES as *mut _)),
            Some(hinstance),
            None,
        )
        .unwrap();

        let hwnd_btn_html = CreateWindowExW(
            WINDOW_EX_STYLE(0),
            w!("BUTTON"),
            w!("Extraer HTML"),
            WS_CHILD | WS_VISIBLE | WS_TABSTOP | windows::Win32::UI::WindowsAndMessaging::WINDOW_STYLE(BS_PUSHBUTTON as u32),
            692,
            6,
            96,
            26,
            Some(hwnd),
            Some(HMENU(IDC_BTN_HTML as *mut _)),
            Some(hinstance),
            None,
        )
        .unwrap();

        let hwnd_chk_lite = CreateWindowExW(
            WINDOW_EX_STYLE(0),
            w!("BUTTON"),
            w!("Ahorro RAM"),
            WS_CHILD | WS_VISIBLE | WS_TABSTOP | windows::Win32::UI::WindowsAndMessaging::WINDOW_STYLE(BS_AUTOCHECKBOX as u32),
            796,
            6,
            100,
            26,
            Some(hwnd),
            Some(HMENU(IDC_CHK_LITE as *mut _)),
            Some(hinstance),
            None,
        )
        .unwrap();

        let hwnd_status = CreateWindowExW(
            WINDOW_EX_STYLE(0),
            w!("STATIC"),
            w!("Iniciando motor WebView2... | API local: http://127.0.0.1:8765"),
            WS_CHILD | WS_VISIBLE,
            6,
            660,
            1020,
            STATUS_H,
            Some(hwnd),
            Some(HMENU(IDC_STATUS as *mut _)),
            Some(hinstance),
            None,
        )
        .unwrap();

        for ctrl in [
            hwnd_query,
            hwnd_btn_go,
            hwnd_btn_cookies,
            hwnd_btn_html,
            hwnd_chk_lite,
            hwnd_status,
        ] {
            SendMessageW(ctrl, WM_SETFONT, Some(WPARAM(font.0 as usize)), Some(LPARAM(1)));
        }
        // Activar "Ahorro RAM" por defecto
        SendMessageW(hwnd_chk_lite, BM_SETCHECK, Some(WPARAM(1)), Some(LPARAM(0)));

        let lite_mode = Arc::new(AtomicBool::new(true));

        APP.with(|cell| {
            *cell.borrow_mut() = Some(AppState {
                hwnd_query,
                hwnd_btn_go,
                hwnd_btn_cookies,
                hwnd_btn_html,
                hwnd_chk_lite,
                hwnd_status,
                env: None,
                controller: None,
                webview: None,
                lite_mode: lite_mode.clone(),
                cmd_rx,
                pending_search: None,
            });
        });

        let _ = ShowWindow(hwnd, if headless { SW_HIDE } else { SW_SHOW });
        layout_controls(hwnd);
        init_webview2(hwnd, lite_mode);
        start_http_bridge(hwnd.0 as isize, cmd_tx);
        trim_working_set();

        let mut msg = MSG::default();
        while GetMessageW(&mut msg, None, 0, 0).as_bool() {
            if msg.message == WM_KEYDOWN && msg.wParam.0 == 0x0D && msg.hwnd == hwnd_query {
                let q = get_query_text();
                navigate_to(&q);
                continue;
            }
            let _ = TranslateMessage(&msg);
            DispatchMessageW(&msg);
        }

        CoUninitialize();
    }
}

/// Recorta el working set del proceso host (pasa páginas inactivas a standby).
/// No reduce el commit real, pero mantiene la RAM en reposo lo más baja posible.
fn trim_working_set() {
    unsafe {
        let h = GetCurrentProcess();
        let _ = SetProcessWorkingSetSize(h, usize::MAX, usize::MAX);
    }
}

fn set_status(text: &str) {
    APP.with(|cell| {
        if let Some(app) = cell.borrow().as_ref() {
            let wide: Vec<u16> = text.encode_utf16().chain(std::iter::once(0)).collect();
            unsafe {
                let _ = SetWindowTextW(app.hwnd_status, PCWSTR(wide.as_ptr()));
            }
        }
    });
}

fn get_query_text() -> String {
    APP.with(|cell| {
        if let Some(app) = cell.borrow().as_ref() {
            let mut buf = [0u16; 1024];
            let len = unsafe { GetWindowTextW(app.hwnd_query, &mut buf) } as usize;
            return String::from_utf16_lossy(&buf[..len]);
        }
        String::new()
    })
}

fn output_dir() -> PathBuf {
    let mut dir = std::env::current_exe()
        .ok()
        .and_then(|p| p.parent().map(|d| d.to_path_buf()))
        .unwrap_or_else(|| PathBuf::from("."));
    dir.push("output");
    let _ = fs::create_dir_all(&dir);
    dir
}

fn profile_dir() -> PathBuf {
    let mut dir = std::env::current_exe()
        .ok()
        .and_then(|p| p.parent().map(|d| d.to_path_buf()))
        .unwrap_or_else(|| PathBuf::from("."));
    dir.push("profile");
    let _ = fs::create_dir_all(&dir);
    dir
}

fn layout_controls(hwnd: HWND) {
    let mut rc = RECT::default();
    unsafe {
        let _ = GetClientRect(hwnd, &mut rc);
    }
    let w = (rc.right - rc.left).max(400);
    let h = (rc.bottom - rc.top).max(200);

    APP.with(|cell| {
        if let Some(app) = cell.borrow().as_ref() {
            let right_controls_w = 72 + 76 + 96 + 96 + 34;
            let query_w = (w - right_controls_w - 12).max(120);
            let mut x = 6;
            unsafe {
                let _ = MoveWindow(app.hwnd_query, x, 6, query_w, 26, true);
                x += query_w + 6;
                let _ = MoveWindow(app.hwnd_btn_go, x, 6, 72, 26, true);
                x += 78;
                let _ = MoveWindow(app.hwnd_btn_cookies, x, 6, 76, 26, true);
                x += 82;
                let _ = MoveWindow(app.hwnd_btn_html, x, 6, 96, 26, true);
                x += 102;
                let _ = MoveWindow(app.hwnd_chk_lite, x, 6, 96, 26, true);
                let _ = MoveWindow(app.hwnd_status, 6, h - STATUS_H, w - 12, STATUS_H, true);

                if let Some(ctrl) = app.controller.as_ref() {
                    let bounds = RECT {
                        left: 0,
                        top: TOOLBAR_H,
                        right: w,
                        bottom: (h - STATUS_H).max(TOOLBAR_H + 50),
                    };
                    let _ = ctrl.SetBounds(bounds);
                }
            }
        }
    });
}

fn init_webview2(hwnd: HWND, lite_mode: Arc<AtomicBool>) {
    let profile = profile_dir();
    let profile_wide: Vec<u16> = profile
        .to_string_lossy()
        .encode_utf16()
        .chain(std::iter::once(0))
        .collect();

    let options = CoreWebView2EnvironmentOptions::default();
    unsafe {
        // Flags para minimizar procesos y memoria RAM de WebView2 sin romper Google Search
        let mut extra_args = String::from(
            "--disable-extensions --disable-background-networking --disable-sync \
             --disable-translate --disable-default-apps --no-first-run \
             --disable-component-update --disable-domain-reliability \
             --disable-client-side-phishing-detection --disable-breakpad --disable-crash-reporter \
             --renderer-process-limit=1 --js-flags=--max-old-space-size=64 \
             --disable-gpu --disable-software-rasterizer --in-process-gpu --disable-accelerated-2d-canvas \
             --blink-settings=imagesEnabled=false \
             --disable-features=msEdgeSidebarV2,msHubApps,msEdgeCollections,Translate,OptimizationHints,msSmartScreenProtection,msWebOOUI,msPdfOOUI",
        );
        // Proxy opcional para todo WebView2 (el script pasa un túnel local que
        // reenvía a DataImpulse con autenticación): MICRONAV_PROXY_SERVER=http://127.0.0.1:PUERTO
        if let Ok(proxy) = std::env::var("MICRONAV_PROXY_SERVER") {
            let proxy = proxy.trim();
            if !proxy.is_empty() {
                extra_args.push_str(" --proxy-server=");
                extra_args.push_str(proxy);
            }
        }
        options.set_additional_browser_arguments(extra_args);
    }
    let env_options: ICoreWebView2EnvironmentOptions = options.into();

    let handler = CreateCoreWebView2EnvironmentCompletedHandler::create(Box::new(
        move |err, env_opt| {
            if err.is_err() {
                set_status("Error iniciando WebView2 Runtime.");
                return Ok(());
            }
            let Some(env) = env_opt else {
                set_status("WebView2 Environment vacío.");
                return Ok(());
            };

            let env_for_state = env.clone();
            let lite_clone = lite_mode.clone();

            let ctrl_handler = CreateCoreWebView2ControllerCompletedHandler::create(Box::new(
                move |err, ctrl_opt| {
                    if err.is_err() {
                        set_status("Error creando controlador WebView2.");
                        return Ok(());
                    }
                    let Some(controller) = ctrl_opt else {
                        return Ok(());
                    };
                    let Ok(webview) = (unsafe { controller.CoreWebView2() }) else {
                        return Ok(());
                    };

                    unsafe {
                        // Desactivar funciones innecesarias de UI
                        if let Ok(settings) = webview.Settings() {
                            let _ = settings.SetAreDefaultContextMenusEnabled(true);
                            let _ = settings.SetIsStatusBarEnabled(false);
                            let _ = settings.SetAreDevToolsEnabled(false);
                            let _ = settings.SetIsZoomControlEnabled(false);
                            let _ = settings.SetIsBuiltInErrorPageEnabled(true);
                        }

                        // Filtro para bloquear imágenes, vídeos y fuentes cuando "Ahorro RAM" está activo
                        let _ = webview.AddWebResourceRequestedFilter(
                            w!("*"),
                            COREWEBVIEW2_WEB_RESOURCE_CONTEXT_ALL,
                        );
                        let env_for_req = env_for_state.clone();
                        let lite_for_req = lite_clone.clone();
                        let mut token = 0i64;
                        let req_handler = WebResourceRequestedEventHandler::create(Box::new(
                            move |_sender, args_opt| {
                                if !lite_for_req.load(Ordering::Relaxed) {
                                    return Ok(());
                                }
                                if let Some(args) = args_opt {
                                    let mut ctx = COREWEBVIEW2_WEB_RESOURCE_CONTEXT_ALL;
                                    if args.ResourceContext(&mut ctx).is_ok()
                                        && (ctx == COREWEBVIEW2_WEB_RESOURCE_CONTEXT_IMAGE
                                            || ctx == COREWEBVIEW2_WEB_RESOURCE_CONTEXT_MEDIA
                                            || ctx == COREWEBVIEW2_WEB_RESOURCE_CONTEXT_FONT)
                                    {
                                        if let Ok(resp) = env_for_req.CreateWebResourceResponse(
                                            None,
                                            204,
                                            w!("No Content"),
                                            w!(""),
                                        ) {
                                            let _ = args.SetResponse(&resp);
                                        }
                                    }
                                }
                                Ok(())
                            },
                        ));
                        let _ = webview.add_WebResourceRequested(&req_handler, &mut token);

                        // Listener de fin de navegación: auto-acepta el aviso de cookies y atiende /search?q=...
                        let mut nav_token = 0i64;
                        let nav_handler = NavigationCompletedEventHandler::create(Box::new(
                            move |_sender, _args| {
                                update_url_bar_from_webview();
                                auto_accept_consent_async(|action| {
                                    if action == "clicked_nav" {
                                        set_status("Consentimiento de cookies aceptado automáticamente; recargando...");
                                        return;
                                    }
                                    if action == "clicked_modal" {
                                        set_status("Cookies de Google aceptadas automáticamente.");
                                    }
                                    let pending = APP.with(|cell| {
                                        cell.borrow_mut()
                                            .as_mut()
                                            .and_then(|app| app.pending_search.take())
                                    });
                                    if let Some(reply) = pending {
                                        extract_page_async(move |res| {
                                            let _ = reply.send(res);
                                        });
                                    } else if action == "none" {
                                        set_status(&format!(
                                            "Listo | API local: http://{HTTP_BIND_ADDR} (/cookies, /search?q=..., /html)"
                                        ));
                                    }
                                });
                                Ok(())
                            },
                        ));
                        let _ = webview.add_NavigationCompleted(&nav_handler, &mut nav_token);

                        let _ = webview.Navigate(w!("https://www.google.com"));
                    }

                    APP.with(|cell| {
                        if let Some(app) = cell.borrow_mut().as_mut() {
                            app.env = Some(env_for_state.clone());
                            app.controller = Some(controller);
                            app.webview = Some(webview);
                        }
                    });
                    layout_controls(hwnd);
                    set_status(&format!(
                        "WebView2 listo | API local: http://{HTTP_BIND_ADDR} (/cookies, /search?q=..., /html)"
                    ));
                    trim_working_set();
                    Ok(())
                },
            ));

            unsafe {
                let _ = env.CreateCoreWebView2Controller(hwnd, &ctrl_handler);
            }
            Ok(())
        },
    ));

    unsafe {
        let _ = CreateCoreWebView2EnvironmentWithOptions(
            PCWSTR::null(),
            PCWSTR(profile_wide.as_ptr()),
            &env_options,
            &handler,
        );
    }
}

fn update_url_bar_from_webview() {
    APP.with(|cell| {
        if let Some(app) = cell.borrow().as_ref() {
            if let Some(wv) = app.webview.as_ref() {
                unsafe {
                    let mut uri = PWSTR::null();
                    if wv.Source(&mut uri).is_ok() && !uri.is_null() {
                        let _guard = CoTaskMemPWSTR::from(uri);
                        let s = string_from_pcwstr(&PCWSTR(uri.0));
                        let wide: Vec<u16> = s.encode_utf16().chain(std::iter::once(0)).collect();
                        let _ = SetWindowTextW(app.hwnd_query, PCWSTR(wide.as_ptr()));
                    }
                }
            }
        }
    });
}

fn navigate_to(input: &str) {
    let trimmed = input.trim();
    if trimmed.is_empty() {
        return;
    }
    let target = if trimmed.starts_with("http://") || trimmed.starts_with("https://") {
        trimmed.to_string()
    } else {
        format!(
            "https://www.google.com/search?q={}&hl=es",
            url_encode(trimmed)
        )
    };

    let wide: Vec<u16> = target.encode_utf16().chain(std::iter::once(0)).collect();
    APP.with(|cell| {
        if let Some(app) = cell.borrow().as_ref() {
            if let Some(wv) = app.webview.as_ref() {
                unsafe {
                    let _ = wv.Navigate(PCWSTR(wide.as_ptr()));
                }
                set_status(&format!("Cargando {target} ..."));
            }
        }
    });
}

fn fetch_cookies_async<F>(uri: &str, callback: F)
where
    F: FnOnce(Result<CookiesPayload, String>) + 'static,
{
    let wv_opt = APP.with(|cell| cell.borrow().as_ref().and_then(|a| a.webview.clone()));
    let Some(wv) = wv_opt else {
        callback(Err("WebView2 aún no está listo".to_string()));
        return;
    };

    let wv2: ICoreWebView2_2 = match wv.cast() {
        Ok(v) => v,
        Err(e) => {
            callback(Err(format!("No se pudo obtener ICoreWebView2_2: {e}")));
            return;
        }
    };

    let cookie_manager = match unsafe { wv2.CookieManager() } {
        Ok(cm) => cm,
        Err(e) => {
            callback(Err(format!("No se pudo obtener CookieManager: {e}")));
            return;
        }
    };

    let uri_wide: Vec<u16> = uri.encode_utf16().chain(std::iter::once(0)).collect();
    let cb_cell = RefCell::new(Some(callback));

    let handler = GetCookiesCompletedHandler::create(Box::new(move |res, list_opt| {
        let Some(cb) = cb_cell.borrow_mut().take() else {
            return Ok(());
        };
        if let Err(e) = res {
            cb(Err(format!("Error obteniendo cookies: {e}")));
            return Ok(());
        }
        let Some(list) = list_opt else {
            cb(Ok(CookiesPayload {
                count: 0,
                cookie_header: String::new(),
                cookies: Vec::new(),
            }));
            return Ok(());
        };

        let mut count = 0u32;
        unsafe {
            let _ = list.Count(&mut count);
        }
        let mut cookies = Vec::with_capacity(count as usize);
        let mut header_parts = Vec::with_capacity(count as usize);

        for i in 0..count {
            if let Ok(cookie) = unsafe { list.GetValueAtIndex(i) } {
                unsafe {
                    let mut name_p = PWSTR::null();
                    let mut val_p = PWSTR::null();
                    let mut dom_p = PWSTR::null();
                    let mut path_p = PWSTR::null();
                    let mut http_only = windows::core::BOOL(0);
                    let mut secure = windows::core::BOOL(0);
                    let mut expires = 0.0f64;

                    let _ = cookie.Name(&mut name_p);
                    let _ = cookie.Value(&mut val_p);
                    let _ = cookie.Domain(&mut dom_p);
                    let _ = cookie.Path(&mut path_p);
                    let _ = cookie.IsHttpOnly(&mut http_only);
                    let _ = cookie.IsSecure(&mut secure);
                    let _ = cookie.Expires(&mut expires);

                    let _g_name = CoTaskMemPWSTR::from(name_p);
                    let _g_val = CoTaskMemPWSTR::from(val_p);
                    let _g_dom = CoTaskMemPWSTR::from(dom_p);
                    let _g_path = CoTaskMemPWSTR::from(path_p);

                    let name = if name_p.is_null() {
                        String::new()
                    } else {
                        string_from_pcwstr(&PCWSTR(name_p.0))
                    };
                    let value = if val_p.is_null() {
                        String::new()
                    } else {
                        string_from_pcwstr(&PCWSTR(val_p.0))
                    };
                    let domain = if dom_p.is_null() {
                        String::new()
                    } else {
                        string_from_pcwstr(&PCWSTR(dom_p.0))
                    };
                    let path = if path_p.is_null() {
                        String::new()
                    } else {
                        string_from_pcwstr(&PCWSTR(path_p.0))
                    };

                    header_parts.push(format!("{name}={value}"));
                    cookies.push(CookieInfo {
                        name,
                        value,
                        domain,
                        path,
                        http_only: http_only.as_bool(),
                        secure: secure.as_bool(),
                        expires,
                    });
                }
            }
        }

        cb(Ok(CookiesPayload {
            count: cookies.len(),
            cookie_header: header_parts.join("; "),
            cookies,
        }));
        Ok(())
    }));

    unsafe {
        let _ = cookie_manager.GetCookies(PCWSTR(uri_wide.as_ptr()), &handler);
    }
}

fn auto_accept_consent_async<F>(callback: F)
where
    F: FnOnce(String) + 'static,
{
    let wv_opt = APP.with(|cell| cell.borrow().as_ref().and_then(|a| a.webview.clone()));
    let Some(wv) = wv_opt else {
        callback("none".to_string());
        return;
    };

    let script_wide: Vec<u16> = AUTO_ACCEPT_CONSENT_JS
        .encode_utf16()
        .chain(std::iter::once(0))
        .collect();
    let cb_cell = RefCell::new(Some(callback));

    let handler = ExecuteScriptCompletedHandler::create(Box::new(move |res, json_str| {
        let Some(cb) = cb_cell.borrow_mut().take() else {
            return Ok(());
        };
        if res.is_err() {
            cb("none".to_string());
            return Ok(());
        }
        let action: String = serde_json::from_str(&json_str).unwrap_or_else(|_| "none".to_string());
        cb(action);
        Ok(())
    }));

    unsafe {
        let _ = wv.ExecuteScript(PCWSTR(script_wide.as_ptr()), &handler);
    }
}

fn extract_page_async<F>(callback: F)
where
    F: FnOnce(Result<PageExtraction, String>) + 'static,
{
    let wv_opt = APP.with(|cell| cell.borrow().as_ref().and_then(|a| a.webview.clone()));
    let Some(wv) = wv_opt else {
        callback(Err("WebView2 aún no está listo".to_string()));
        return;
    };

    let script_wide: Vec<u16> = EXTRACT_JS.encode_utf16().chain(std::iter::once(0)).collect();
    let cb_cell = RefCell::new(Some(callback));

    let handler = ExecuteScriptCompletedHandler::create(Box::new(move |res, json_str| {
        let Some(cb) = cb_cell.borrow_mut().take() else {
            return Ok(());
        };
        if let Err(e) = res {
            cb(Err(format!("Error ejecutando JS: {e}")));
            return Ok(());
        }

        // ExecuteScript devuelve un JSON string escapado ("{\"url\":...}")
        let inner: String = match serde_json::from_str(&json_str) {
            Ok(s) => s,
            Err(e) => {
                cb(Err(format!("Error decodificando respuesta JS: {e}")));
                return Ok(());
            }
        };

        let parsed: serde_json::Value = match serde_json::from_str(&inner) {
            Ok(v) => v,
            Err(e) => {
                cb(Err(format!("Error parseando JSON del DOM: {e}")));
                return Ok(());
            }
        };

        let mut results = Vec::new();
        if let Some(arr) = parsed.get("results").and_then(|v| v.as_array()) {
            for item in arr {
                results.push(SearchResultItem {
                    title: item.get("title").and_then(|v| v.as_str()).unwrap_or("").to_string(),
                    url: item.get("url").and_then(|v| v.as_str()).unwrap_or("").to_string(),
                    snippet: item.get("snippet").and_then(|v| v.as_str()).unwrap_or("").to_string(),
                });
            }
        }

        cb(Ok(PageExtraction {
            url: parsed.get("url").and_then(|v| v.as_str()).unwrap_or("").to_string(),
            title: parsed.get("title").and_then(|v| v.as_str()).unwrap_or("").to_string(),
            requires_user_action: parsed
                .get("requires_user_action")
                .and_then(|v| v.as_bool())
                .unwrap_or(false),
            results,
            html: parsed.get("html").and_then(|v| v.as_str()).unwrap_or("").to_string(),
        }));
        Ok(())
    }));

    unsafe {
        let _ = wv.ExecuteScript(PCWSTR(script_wide.as_ptr()), &handler);
    }
}

fn process_bridge_commands() {
    let cmds: Vec<UiCommand> = APP.with(|cell| {
        let mut list = Vec::new();
        if let Some(app) = cell.borrow().as_ref() {
            while let Ok(cmd) = app.cmd_rx.try_recv() {
                list.push(cmd);
            }
        }
        list
    });

    let had_cmds = !cmds.is_empty();
    for cmd in cmds {
        match cmd {
            UiCommand::Status { reply } => {
                let (url, lite) = APP.with(|cell| {
                    if let Some(app) = cell.borrow().as_ref() {
                        let lite = app.lite_mode.load(Ordering::Relaxed);
                        let mut url = String::new();
                        if let Some(wv) = app.webview.as_ref() {
                            unsafe {
                                let mut p = PWSTR::null();
                                if wv.Source(&mut p).is_ok() && !p.is_null() {
                                    let _guard = CoTaskMemPWSTR::from(p);
                                    url = string_from_pcwstr(&PCWSTR(p.0));
                                }
                            }
                        }
                        (url, lite)
                    } else {
                        (String::new(), true)
                    }
                });
                let json = serde_json::json!({
                    "status": "ok",
                    "url": url,
                    "lite_mode": lite
                })
                .to_string();
                let _ = reply.send(json);
            }
            UiCommand::GetCookies { uri, reply } => {
                fetch_cookies_async(&uri, move |res| {
                    let _ = reply.send(res);
                });
            }
            UiCommand::GetHtml { reply } => {
                extract_page_async(move |res| {
                    let _ = reply.send(res.map(|p| p.html));
                });
            }
            UiCommand::GetResults { reply } => {
                extract_page_async(move |res| {
                    let _ = reply.send(res);
                });
            }
            UiCommand::Search { query, reply } => {
                APP.with(|cell| {
                    if let Some(app) = cell.borrow_mut().as_mut() {
                        app.pending_search = Some(reply);
                    }
                });
                navigate_to(&query);
            }
        }
    }
    if had_cmds {
        trim_working_set();
    }
}

unsafe extern "system" fn wnd_proc(
    hwnd: HWND,
    msg: u32,
    wparam: WPARAM,
    lparam: LPARAM,
) -> LRESULT {
    match msg {
        WM_SIZE => {
            layout_controls(hwnd);
            LRESULT(0)
        }
        WM_APP_CMD => {
            process_bridge_commands();
            LRESULT(0)
        }
        WM_COMMAND => {
            let id = (wparam.0 & 0xFFFF) as usize;
            match id {
                IDC_BTN_GO => {
                    let q = get_query_text();
                    navigate_to(&q);
                }
                IDC_BTN_COOKIES => {
                    set_status("Leyendo cookies de Google (incluyendo HttpOnly)...");
                    fetch_cookies_async("https://www.google.com", |res| match res {
                        Ok(payload) => {
                            let dir = output_dir();
                            let json_path = dir.join("cookies.json");
                            let hdr_path = dir.join("cookie_header.txt");
                            if let Ok(pretty) = serde_json::to_string_pretty(&payload) {
                                let _ = fs::write(&json_path, pretty);
                            }
                            let _ = fs::write(&hdr_path, &payload.cookie_header);

                            let key_names: Vec<&str> = payload
                                .cookies
                                .iter()
                                .map(|c| c.name.as_str())
                                .filter(|n| matches!(*n, "SOCS" | "NID" | "AEC" | "SG_SS" | "CONSENT"))
                                .collect();
                            set_status(&format!(
                                "Guardadas {} cookies en output/cookies.json | Claves: [{}]",
                                payload.count,
                                key_names.join(", ")
                            ));
                        }
                        Err(e) => set_status(&format!("Error cookies: {e}")),
                    });
                }
                IDC_BTN_HTML => {
                    set_status("Extrayendo HTML renderizado y resultados...");
                    extract_page_async(|res| match res {
                        Ok(page) => {
                            let dir = output_dir();
                            let _ = fs::write(dir.join("last_search.html"), &page.html);
                            if let Ok(pretty) = serde_json::to_string_pretty(&page) {
                                let _ = fs::write(dir.join("last_results.json"), pretty);
                            }
                            if page.requires_user_action {
                                set_status("Google requiere acción manual (consentimiento o verificación) en la ventana.");
                            } else {
                                set_status(&format!(
                                    "Extraídos {} resultados y {} KB de HTML en output/",
                                    page.results.len(),
                                    page.html.len() / 1024
                                ));
                            }
                        }
                        Err(e) => set_status(&format!("Error extrayendo HTML: {e}")),
                    });
                }
                IDC_CHK_LITE => {
                    APP.with(|cell| {
                        if let Some(app) = cell.borrow().as_ref() {
                            let checked = SendMessageW(
                                app.hwnd_chk_lite,
                                BM_GETCHECK,
                                Some(WPARAM(0)),
                                Some(LPARAM(0)),
                            )
                            .0 == 1;
                            app.lite_mode.store(checked, Ordering::Relaxed);
                            if checked {
                                set_status("Ahorro RAM activado (bloquea imágenes, vídeos y fuentes).");
                            } else {
                                set_status("Ahorro RAM desactivado (carga recursos completos).");
                            }
                        }
                    });
                }
                _ => {}
            }
            LRESULT(0)
        }
        WM_DESTROY => {
            PostQuitMessage(0);
            LRESULT(0)
        }
        _ => DefWindowProcW(hwnd, msg, wparam, lparam),
    }
}

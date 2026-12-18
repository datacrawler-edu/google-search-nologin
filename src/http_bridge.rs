use crate::models::{url_decode, UiCommand};
use std::io::{BufRead, BufReader, Write};
use std::net::{TcpListener, TcpStream};
use std::sync::mpsc::{self, Sender};
use std::time::Duration;
use windows::Win32::Foundation::{HWND, LPARAM, WPARAM};
use windows::Win32::UI::WindowsAndMessaging::PostMessageW;

pub const WM_APP_CMD: u32 = 0x8000 + 1;
pub const HTTP_BIND_ADDR: &str = "127.0.0.1:8765";

pub fn start_http_bridge(hwnd_raw: isize, tx: Sender<UiCommand>) {
    std::thread::spawn(move || {
        let listener = match TcpListener::bind(HTTP_BIND_ADDR) {
            Ok(l) => l,
            Err(e) => {
                eprintln!("No se pudo abrir el servidor HTTP local en {HTTP_BIND_ADDR}: {e}");
                return;
            }
        };

        for stream in listener.incoming().flatten() {
            let tx_clone = tx.clone();
            std::thread::spawn(move || {
                handle_client(stream, hwnd_raw, tx_clone);
            });
        }
    });
}

fn kick_ui(hwnd_raw: isize) {
    unsafe {
        let hwnd = HWND(hwnd_raw as *mut std::ffi::c_void);
        let _ = PostMessageW(Some(hwnd), WM_APP_CMD, WPARAM(0), LPARAM(0));
    }
}

fn handle_client(mut stream: TcpStream, hwnd_raw: isize, tx: Sender<UiCommand>) {
    let _ = stream.set_read_timeout(Some(Duration::from_secs(5)));
    let _ = stream.set_write_timeout(Some(Duration::from_secs(15)));

    let mut reader = BufReader::new(match stream.try_clone() {
        Ok(s) => s,
        Err(_) => return,
    });

    let mut request_line = String::new();
    if reader.read_line(&mut request_line).is_err() || request_line.is_empty() {
        return;
    }

    let parts: Vec<&str> = request_line.split_whitespace().collect();
    if parts.len() < 2 {
        write_response(&mut stream, 400, "application/json", r#"{"error":"bad request"}"#);
        return;
    }

    let full_path = parts[1];
    let (path, query_str) = match full_path.split_once('?') {
        Some((p, q)) => (p, Some(q)),
        None => (full_path, None),
    };

    match path {
        "/status" => {
            let (reply_tx, reply_rx) = mpsc::sync_channel(1);
            if tx.send(UiCommand::Status { reply: reply_tx }).is_ok() {
                kick_ui(hwnd_raw);
                match reply_rx.recv_timeout(Duration::from_secs(5)) {
                    Ok(json) => write_response(&mut stream, 200, "application/json; charset=utf-8", &json),
                    Err(_) => write_response(&mut stream, 504, "application/json", r#"{"error":"timeout"}"#),
                }
            }
        }
        "/cookies" => {
            let uri = query_str
                .and_then(|q| get_query_param(q, "uri"))
                .unwrap_or_else(|| "https://www.google.com".to_string());
            let (reply_tx, reply_rx) = mpsc::sync_channel(1);
            if tx.send(UiCommand::GetCookies { uri, reply: reply_tx }).is_ok() {
                kick_ui(hwnd_raw);
                match reply_rx.recv_timeout(Duration::from_secs(8)) {
                    Ok(Ok(payload)) => {
                        let json = serde_json::to_string_pretty(&payload).unwrap_or_default();
                        write_response(&mut stream, 200, "application/json; charset=utf-8", &json);
                    }
                    Ok(Err(e)) => {
                        let body = serde_json::json!({ "error": e }).to_string();
                        write_response(&mut stream, 500, "application/json", &body);
                    }
                    Err(_) => write_response(&mut stream, 504, "application/json", r#"{"error":"timeout"}"#),
                }
            }
        }
        "/html" => {
            let (reply_tx, reply_rx) = mpsc::sync_channel(1);
            if tx.send(UiCommand::GetHtml { reply: reply_tx }).is_ok() {
                kick_ui(hwnd_raw);
                match reply_rx.recv_timeout(Duration::from_secs(8)) {
                    Ok(Ok(html)) => write_response(&mut stream, 200, "text/html; charset=utf-8", &html),
                    Ok(Err(e)) => {
                        let body = serde_json::json!({ "error": e }).to_string();
                        write_response(&mut stream, 500, "application/json", &body);
                    }
                    Err(_) => write_response(&mut stream, 504, "application/json", r#"{"error":"timeout"}"#),
                }
            }
        }
        "/results" => {
            let (reply_tx, reply_rx) = mpsc::sync_channel(1);
            if tx.send(UiCommand::GetResults { reply: reply_tx }).is_ok() {
                kick_ui(hwnd_raw);
                match reply_rx.recv_timeout(Duration::from_secs(8)) {
                    Ok(Ok(page)) => {
                        let json = serde_json::to_string_pretty(&page).unwrap_or_default();
                        write_response(&mut stream, 200, "application/json; charset=utf-8", &json);
                    }
                    Ok(Err(e)) => {
                        let body = serde_json::json!({ "error": e }).to_string();
                        write_response(&mut stream, 500, "application/json", &body);
                    }
                    Err(_) => write_response(&mut stream, 504, "application/json", r#"{"error":"timeout"}"#),
                }
            }
        }
        "/search" => {
            let q = match query_str.and_then(|qs| get_query_param(qs, "q")) {
                Some(v) if !v.trim().is_empty() => v,
                _ => {
                    write_response(
                        &mut stream,
                        400,
                        "application/json",
                        r#"{"error":"falta parametro ?q=consulta"}"#,
                    );
                    return;
                }
            };
            let (reply_tx, reply_rx) = mpsc::sync_channel(1);
            if tx.send(UiCommand::Search { query: q, reply: reply_tx }).is_ok() {
                kick_ui(hwnd_raw);
                match reply_rx.recv_timeout(Duration::from_secs(20)) {
                    Ok(Ok(page)) => {
                        let json = serde_json::to_string_pretty(&page).unwrap_or_default();
                        write_response(&mut stream, 200, "application/json; charset=utf-8", &json);
                    }
                    Ok(Err(e)) => {
                        let body = serde_json::json!({ "error": e }).to_string();
                        write_response(&mut stream, 500, "application/json", &body);
                    }
                    Err(_) => write_response(&mut stream, 504, "application/json", r#"{"error":"timeout esperando carga de Google"}"#),
                }
            }
        }
        _ => {
            let help = serde_json::json!({
                "app": "Micronavegador Google Search",
                "endpoints": [
                    "GET /status",
                    "GET /cookies",
                    "GET /html",
                    "GET /results",
                    "GET /search?q=tu+busqueda"
                ]
            })
            .to_string();
            write_response(&mut stream, 200, "application/json; charset=utf-8", &help);
        }
    }
}

fn get_query_param(query: &str, key: &str) -> Option<String> {
    for pair in query.split('&') {
        if let Some((k, v)) = pair.split_once('=') {
            if k == key {
                return Some(url_decode(v));
            }
        }
    }
    None
}

fn write_response(stream: &mut TcpStream, status: u16, content_type: &str, body: &str) {
    let reason = match status {
        200 => "OK",
        400 => "Bad Request",
        500 => "Internal Server Error",
        504 => "Gateway Timeout",
        _ => "Error",
    };
    let header = format!(
        "HTTP/1.1 {status} {reason}\r\nContent-Type: {content_type}\r\nContent-Length: {}\r\nConnection: close\r\nAccess-Control-Allow-Origin: *\r\n\r\n",
        body.len()
    );
    let _ = stream.write_all(header.as_bytes());
    let _ = stream.write_all(body.as_bytes());
    let _ = stream.flush();
}

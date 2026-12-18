use serde::Serialize;
use std::sync::mpsc::SyncSender;

#[derive(Debug, Clone, Serialize)]
pub struct CookieInfo {
    pub name: String,
    pub value: String,
    pub domain: String,
    pub path: String,
    pub http_only: bool,
    pub secure: bool,
    pub expires: f64,
}

#[derive(Debug, Clone, Serialize)]
pub struct CookiesPayload {
    pub count: usize,
    pub cookie_header: String,
    pub cookies: Vec<CookieInfo>,
}

#[derive(Debug, Clone, Serialize)]
pub struct SearchResultItem {
    pub title: String,
    pub url: String,
    pub snippet: String,
}

#[derive(Debug, Clone, Serialize)]
pub struct PageExtraction {
    pub url: String,
    pub title: String,
    pub requires_user_action: bool,
    pub results: Vec<SearchResultItem>,
    pub html: String,
}

pub enum UiCommand {
    Status {
        reply: SyncSender<String>,
    },
    GetCookies {
        uri: String,
        reply: SyncSender<Result<CookiesPayload, String>>,
    },
    GetHtml {
        reply: SyncSender<Result<String, String>>,
    },
    GetResults {
        reply: SyncSender<Result<PageExtraction, String>>,
    },
    Search {
        query: String,
        reply: SyncSender<Result<PageExtraction, String>>,
    },
}

pub fn url_encode(input: &str) -> String {
    let mut out = String::with_capacity(input.len() * 3);
    for b in input.bytes() {
        match b {
            b'A'..=b'Z' | b'a'..=b'z' | b'0'..=b'9' | b'-' | b'_' | b'.' | b'~' => {
                out.push(b as char);
            }
            b' ' => out.push('+'),
            _ => {
                out.push('%');
                out.push_str(&format!("{:02X}", b));
            }
        }
    }
    out
}

pub fn url_decode(input: &str) -> String {
    let bytes = input.as_bytes();
    let mut out = Vec::with_capacity(bytes.len());
    let mut i = 0;
    while i < bytes.len() {
        match bytes[i] {
            b'+' => {
                out.push(b' ');
                i += 1;
            }
            b'%' if i + 2 < bytes.len() => {
                if let (Some(h), Some(l)) = (hex_val(bytes[i + 1]), hex_val(bytes[i + 2])) {
                    out.push((h << 4) | l);
                    i += 3;
                } else {
                    out.push(bytes[i]);
                    i += 1;
                }
            }
            b => {
                out.push(b);
                i += 1;
            }
        }
    }
    String::from_utf8_lossy(&out).into_owned()
}

fn hex_val(b: u8) -> Option<u8> {
    match b {
        b'0'..=b'9' => Some(b - b'0'),
        b'a'..=b'f' => Some(b - b'a' + 10),
        b'A'..=b'F' => Some(b - b'A' + 10),
        _ => None,
    }
}

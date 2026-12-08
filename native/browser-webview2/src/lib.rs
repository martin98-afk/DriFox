//! Windows 和 macOS 的 B 站视频标签使用平台 WebView。所有导出函数仅在 Qt UI 线程调用。
use std::{
    collections::VecDeque,
    ffi::{c_char, CStr, CString},
    num::NonZeroIsize,
    path::PathBuf,
    ptr,
    sync::{Arc, Mutex},
};

use raw_window_handle::{
    HandleError, HasWindowHandle, RawWindowHandle, WindowHandle,
};
use serde_json::{json, Value};
use url::Url;
use wry::{
    dpi::{PhysicalPosition, PhysicalSize},
    NewWindowResponse, PageLoadEvent, Rect, WebContext, WebView, WebViewBuilder,
};

struct Parent(NonZeroIsize);
impl HasWindowHandle for Parent {
    fn window_handle(&self) -> Result<WindowHandle<'_>, HandleError> {
        #[cfg(windows)]
        let handle = RawWindowHandle::Win32(raw_window_handle::Win32WindowHandle::new(self.0));
        #[cfg(target_os = "macos")]
        let handle = RawWindowHandle::AppKit(raw_window_handle::AppKitWindowHandle::new(
            std::ptr::NonNull::new(self.0.get() as *mut std::ffi::c_void).ok_or(HandleError::Unavailable)?,
        ));
        Ok(unsafe { WindowHandle::borrow_raw(handle) })
    }
}

#[cfg(windows)]
#[link(name = "user32")]
extern "system" {
    fn PostMessageW(hwnd: isize, msg: u32, wparam: usize, lparam: isize) -> i32;
}

#[derive(Clone)]
struct Events {
    #[cfg(windows)]
    hwnd: isize,
    #[cfg(windows)]
    message: u32,
    queue: Arc<Mutex<VecDeque<Value>>>,
}
impl Events {
    fn send(&self, value: Value) {
        if let Ok(mut queue) = self.queue.lock() {
            #[cfg(windows)]
            let wake = queue.is_empty();
            queue.push_back(value);
            #[cfg(windows)]
            if wake {
                unsafe {
                    PostMessageW(self.hwnd, self.message, 0, 0);
                }
            }
        }
    }
}

pub struct Player {
    view: WebView,
    events: Events,
    _context: WebContext,
}

fn video_page(url: &Url) -> bool {
    matches!(
        url.host_str(),
        Some("bilibili.com" | "www.bilibili.com" | "m.bilibili.com")
    ) && (url.path().starts_with("/video/") || url.path().starts_with("/bangumi/play/"))
}

#[no_mangle]
pub unsafe extern "C" fn player_create(
    hwnd: isize,
    _message: u32,
    folder: *const c_char,
    error: *mut *mut c_char,
) -> *mut Player {
    let Some(handle) = NonZeroIsize::new(hwnd) else {
        return ptr::null_mut();
    };
    let folder = PathBuf::from(CStr::from_ptr(folder).to_string_lossy().into_owned());
    let mut context = WebContext::new(Some(folder));
    let events = Events {
        #[cfg(windows)]
        hwnd,
        #[cfg(windows)]
        message: _message,
        queue: Default::default(),
    };
    let nav = events.clone();
    let title = events.clone();
    let loading = events.clone();
    let popup = events.clone();
    let parent = Parent(handle);
    let view = WebViewBuilder::new_with_web_context(&mut context)
        .with_incognito(true)
        .with_navigation_handler(move |address| {
            if address == "about:blank" {
                return true;
            }
            let Ok(url) = Url::parse(&address) else {
                return false;
            };
            if !matches!(url.scheme(), "http" | "https") {
                return false;
            }
            if video_page(&url) {
                return true;
            }
            nav.send(json!({"event":"navigate","url":address}));
            false
        })
        .with_new_window_req_handler(move |address, _| {
            if Url::parse(&address).is_ok_and(|url| matches!(url.scheme(), "http" | "https")) {
                popup.send(json!({"event":"popup","url":address}));
            }
            NewWindowResponse::Deny
        })
        .with_document_title_changed_handler(move |value| {
            title.send(json!({"event":"title","value":value}))
        })
        .with_on_page_load_handler(move |phase, url| {
            let event = if matches!(phase, PageLoadEvent::Started) {
                "started"
            } else {
                "loaded"
            };
            loading.send(json!({"event":event,"url":url}));
        })
        .build_as_child(&parent);
    match view {
        Ok(view) => Box::into_raw(Box::new(Player {
            view,
            events,
            _context: context,
        })),
        Err(e) => {
            if !error.is_null() {
                *error = cstring(&e.to_string());
            }
            ptr::null_mut()
        }
    }
}
fn cstring(s: &str) -> *mut c_char {
    CString::new(s).map_or(ptr::null_mut(), CString::into_raw)
}
#[no_mangle]
pub unsafe extern "C" fn player_free_string(s: *mut c_char) {
    if !s.is_null() {
        drop(CString::from_raw(s));
    }
}
#[no_mangle]
pub unsafe extern "C" fn player_destroy(p: *mut Player) {
    if !p.is_null() {
        drop(Box::from_raw(p));
    }
}
#[no_mangle]
pub unsafe extern "C" fn player_events(p: *mut Player) -> *mut c_char {
    let Some(p) = p.as_ref() else {
        return ptr::null_mut();
    };
    let Ok(mut queue) = p.events.queue.lock() else {
        return ptr::null_mut();
    };
    if queue.is_empty() {
        return ptr::null_mut();
    }
    cstring(&json!(queue.drain(..).collect::<Vec<_>>()).to_string())
}

#[no_mangle]
pub unsafe extern "C" fn player_command(p: *mut Player, request: *const c_char) -> bool {
    let Some(p) = p.as_ref() else { return false };
    let Ok(cmd) = serde_json::from_slice::<Value>(CStr::from_ptr(request).to_bytes()) else {
        return false;
    };
    match cmd["op"].as_str() {
        Some("load") => cmd["url"]
            .as_str()
            .is_some_and(|url| p.view.load_url(url).is_ok()),
        Some("reload") => p.view.reload().is_ok(),
        Some("back") => p.view.go_back().is_ok(),
        Some("forward") => p.view.go_forward().is_ok(),
        Some("can_back") => p.view.can_go_back().unwrap_or(false),
        Some("can_forward") => p.view.can_go_forward().unwrap_or(false),
        Some("zoom") => cmd["factor"]
            .as_f64()
            .is_some_and(|z| p.view.zoom(z).is_ok()),
        Some("focus") => p.view.focus().is_ok(),
        Some("visible") => p
            .view
            .set_visible(cmd["value"].as_bool().unwrap_or(false))
            .is_ok(),
        Some("resize") => {
            let size = PhysicalSize::new(
                cmd["width"].as_u64().unwrap_or(1) as u32,
                cmd["height"].as_u64().unwrap_or(1) as u32,
            );
            p.view
                .set_bounds(Rect {
                    position: PhysicalPosition::new(0, 0).into(),
                    size: size.into(),
                })
                .is_ok()
        }
        Some("js") => {
            let Some(source) = cmd["source"].as_str() else {
                return false;
            };
            let id = cmd["id"].as_u64().unwrap_or(0);
            if id == 0 {
                return p.view.evaluate_script(source).is_ok();
            }
            let events = p.events.clone();
            p.view
                .evaluate_script_with_callback(source, move |result| {
                    let value: Value = serde_json::from_str(&result).unwrap_or(Value::Null);
                    events.send(json!({"event":"result","id":id,"value":value}));
                })
                .is_ok()
        }
        _ => false,
    }
}

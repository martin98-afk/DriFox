#![cfg_attr(windows, windows_subsystem = "windows")]
//! DriFox 内部页面的 Servo 渲染进程。仅通过父进程管道接收输入和返回画面。
use std::cell::{Cell, RefCell};
use std::error::Error;
use std::io::{self, BufRead, Write};
use std::rc::Rc;
use std::sync::mpsc::{self, Sender};
use std::sync::{
    Arc,
    atomic::{AtomicBool, Ordering},
};
use std::time::Duration;

#[cfg(windows)]
surfman::declare_surfman!();

use base64::Engine as _;
use dpi::PhysicalSize;
use serde::Deserialize;
use serde_json::{Value, json};
use servo::{
    DeviceIntPoint, DeviceIntRect, DevicePoint, EventLoopWaker, InputEvent, JSValue, Key, KeyState,
    KeyboardEvent, LoadStatus, Modifiers, MouseButton, MouseButtonAction, MouseButtonEvent,
    MouseMoveEvent, NavigationRequest, RenderingContext, ServoBuilder, SoftwareRenderingContext,
    WebView, WebViewBuilder, WebViewDelegate, WheelDelta, WheelEvent, WheelMode,
};
use url::Url;

#[cfg(windows)]
mod frame_buffer;

#[derive(Deserialize)]
#[serde(tag = "command", rename_all = "snake_case")]
enum Command {
    Load {
        url: Url,
        zoom: Option<f32>,
    },
    SetZoom {
        factor: f32,
    },
    Back,
    Forward,
    Reload,
    OutlineSvg {
        svg: String,
        id: u64,
    },
    Resize {
        width: u32,
        height: u32,
        scale: f32,
    },
    Evaluate {
        script: String,
        id: u64,
    },
    Screenshot {
        id: u64,
    },
    ExportSvg {
        svg: String,
        background: [u8; 3],
        id: u64,
    },
    Move {
        x: f32,
        y: f32,
    },
    Button {
        x: f32,
        y: f32,
        button: i16,
        down: bool,
    },
    Wheel {
        x: f32,
        y: f32,
        dx: f64,
        dy: f64,
    },
    Key {
        key: String,
        down: bool,
        repeat: bool,
        ctrl: bool,
        shift: bool,
        alt: bool,
        meta: bool,
    },
    Focus {
        focused: bool,
    },
    ZoomPage {
        factor: f32,
    },
    PauseFrames {
        paused: bool,
    },
    #[cfg(windows)]
    FrameBuffer {
        name: String,
        capacity: usize,
        generation: u64,
    },
    Presented,
    Close,
}

enum Event {
    Wake,
    Command(Command),
}

#[derive(Clone)]
struct Waker {
    tx: Sender<Event>,
    queued: Arc<AtomicBool>,
}

impl EventLoopWaker for Waker {
    fn clone_box(&self) -> Box<dyn EventLoopWaker> {
        Box::new(self.clone())
    }
    fn wake(&self) {
        if !self.queued.swap(true, Ordering::AcqRel) {
            let _ = self.tx.send(Event::Wake);
        }
    }
}

// 长度、像素宽、像素高均为小端 u32。控制消息宽高为零，图像是紧密 RGBA8。
fn packet(width: u32, height: u32, bytes: &[u8]) -> io::Result<()> {
    let mut output = io::stdout().lock();
    output.write_all(
        &u32::try_from(bytes.len())
            .map_err(io::Error::other)?
            .to_le_bytes(),
    )?;
    output.write_all(&width.to_le_bytes())?;
    output.write_all(&height.to_le_bytes())?;
    output.write_all(bytes)?;
    output.flush()
}

fn message(value: Value) {
    if packet(0, 0, value.to_string().as_bytes()).is_err() {
        // 父进程退出后管道失效，连同当前页面退出。
        std::process::exit(0);
    }
}

#[derive(Default)]
struct Page {
    document: RefCell<Option<Url>>,
    remote: bool,
    ready: Cell<bool>,
    navigated: Cell<bool>,
    can_go_back: Cell<bool>,
    loading: Cell<bool>,
    dirty: Cell<bool>,
}

impl WebViewDelegate for Page {
    fn request_navigation(&self, _: WebView, request: NavigationRequest) {
        let allowed = if self.remote {
            matches!(request.url.scheme(), "http" | "https")
                || request.url.as_str() == "about:blank"
        } else {
            self.document.borrow().as_ref() == Some(&request.url)
        };
        if allowed {
            request.allow();
        } else {
            request.deny();
        }
    }

    fn notify_cursor_changed(&self, _: WebView, cursor: servo::Cursor) {
        message(json!({"event":"cursor","shape":cursor}));
    }

    fn notify_new_frame_ready(&self, _: WebView) {
        self.dirty.set(true);
    }

    fn notify_history_changed(&self, _: WebView, entries: Vec<Url>, current: usize) {
        if !self.navigated.get() {
            return;
        }
        if let Some(url) = entries.get(current) {
            // 首次导航前的 about:blank 只是宿主初始化页面。
            let first = usize::from(entries.first().is_some_and(|u| u.as_str() == "about:blank"));
            self.can_go_back.set(self.remote && current > first);
            message(
                json!({"event":"url","url":url,"can_back":self.can_go_back.get(),
                           "can_forward":self.remote && current + 1 < entries.len()}),
            );
        }
    }

    fn notify_page_title_changed(&self, _: WebView, title: Option<String>) {
        if self.navigated.get() {
            message(json!({"event":"title","title":title.unwrap_or_default()}));
        }
    }

    fn notify_load_status_changed(&self, view: WebView, status: LoadStatus) {
        if self.navigated.get()
            && matches!(status, LoadStatus::Started | LoadStatus::HeadParsed)
            && !self.loading.replace(true)
        {
            message(json!({"event":"load_started"}));
        }
        if matches!(status, LoadStatus::Complete | LoadStatus::Stopped) {
            if !self.ready.replace(true) {
                message(json!({"event":"ready"}));
                return;
            }
            self.loading.set(false);
            // Servo 初始光标也是 Pointer；首次命中链接时可能没有变化通知。
            message(json!({"event":"cursor","shape":view.cursor()}));
            message(
                json!({"event":"loaded", "url":view.url().map(|u| u.to_string()),
                           "ok":status == LoadStatus::Complete}),
            );
        }
    }

    fn show_console_message(&self, _: WebView, _: servo::ConsoleLogLevel, text: String) {
        if !self.remote {
            message(json!({"event":"console", "text":text}));
        }
    }

    fn notify_crashed(&self, _: WebView, reason: String, _: Option<String>) {
        message(json!({"event":"error", "text":reason}));
    }
}

fn js_value(value: JSValue) -> Value {
    match value {
        JSValue::Boolean(v) => json!(v),
        JSValue::Number(v) => json!(v),
        JSValue::String(v) => json!(v),
        JSValue::Array(v) => Value::Array(v.into_iter().map(js_value).collect()),
        JSValue::Object(v) => Value::Object(v.into_iter().map(|(k, v)| (k, js_value(v))).collect()),
        _ => Value::Null,
    }
}

fn parse_chart_svg(svg: &str) -> Result<resvg::usvg::Tree, Box<dyn Error>> {
    use resvg::usvg;
    use std::sync::OnceLock;
    static FONTS: OnceLock<Arc<usvg::fontdb::Database>> = OnceLock::new();
    if svg.len() > 8 * 1024 * 1024 {
        return Err("SVG exceeds chart size limit".into());
    }
    let mut options = usvg::Options::default();
    // 离线导出只接受文档内的数据，禁用文件路径解析。
    options.image_href_resolver.resolve_string = Box::new(|_, _| None);
    options.fontdb = FONTS
        .get_or_init(|| {
            let mut db = usvg::fontdb::Database::new();
            db.load_system_fonts();
            Arc::new(db)
        })
        .clone();
    Ok(usvg::Tree::from_str(svg, &options)?)
}

fn export_svg(svg: &str, background: [u8; 3]) -> Result<String, Box<dyn Error>> {
    use resvg::tiny_skia;
    let tree = parse_chart_svg(svg)?;
    let width = (tree.size().width() * 3.0).round() as u32;
    let height = (tree.size().height() * 3.0).round() as u32;
    if u64::from(width) * u64::from(height) > 32 * 1024 * 1024 {
        return Err("PNG exceeds chart pixel limit".into());
    }
    let mut image = tiny_skia::Pixmap::new(width, height).ok_or("Invalid chart size")?;
    image.fill(tiny_skia::Color::from_rgba8(
        background[0],
        background[1],
        background[2],
        255,
    ));
    resvg::render(
        &tree,
        tiny_skia::Transform::from_scale(3.0, 3.0),
        &mut image.as_mut(),
    );
    let png = image.encode_png()?;
    if png.len() > 6 * 1024 * 1024 {
        return Err("PNG exceeds chart transfer limit".into());
    }
    Ok(base64::engine::general_purpose::STANDARD.encode(png))
}

#[cfg(windows)]
fn font_preferences() -> servo::Preferences {
    let collection = dwrote::FontCollection::system();
    let family = ["Microsoft YaHei", "Noto Sans SC", "SimSun"]
        .iter()
        .find_map(|name| {
            collection
                .font_family_by_name(name)
                .ok()
                .flatten()?
                .family_name()
                .ok()
        });
    // Servo 的系统字体缓存以 DirectWrite 返回的本地化名称为键。
    servo::Preferences {
        fonts_default: family.unwrap_or_default(),
        ..servo::Preferences::default()
    }
}

fn run() -> Result<(), Box<dyn Error>> {
    let (tx, rx) = mpsc::channel();
    let waker = Waker {
        tx: tx.clone(),
        queued: Default::default(),
    };
    std::thread::spawn(move || {
        for line in io::stdin().lock().lines().map_while(Result::ok) {
            match serde_json::from_str(&line) {
                Ok(cmd) => {
                    if tx.send(Event::Command(cmd)).is_err() {
                        return;
                    }
                }
                Err(err) => eprintln!("Invalid host command: {err}"),
            }
        }
        let _ = tx.send(Event::Command(Command::Close));
    });
    let _ = rustls::crypto::aws_lc_rs::default_provider().install_default();
    let context = Rc::new(
        SoftwareRenderingContext::new(PhysicalSize::new(1, 1))
            .map_err(|e| format!("Servo rendering context: {e:?}"))?,
    );
    context
        .make_current()
        .map_err(|e| format!("Servo graphics context: {e:?}"))?;
    let opts = servo::Opts {
        config_dir: std::env::var_os("DRIFOX_SERVO_PROFILE").map(Into::into),
        ..servo::Opts::default()
    };
    #[cfg(windows)]
    let mut preferences = font_preferences();
    #[cfg(not(windows))]
    let mut preferences = servo::Preferences::default();
    let remote = std::env::args().nth(1).as_deref() == Some("--remote");
    if remote {
        // 外部网页沿用启动环境的 HTTP CONNECT 代理；本地消息渲染不经过代理。
        let env_proxy = |key: &str| {
            std::env::var(key.to_ascii_lowercase())
                .or_else(|_| std::env::var(key))
                .unwrap_or_default()
        };
        preferences.network_http_proxy_uri = env_proxy("HTTP_PROXY");
        preferences.network_https_proxy_uri = env_proxy("HTTPS_PROXY");
        let bypass = env_proxy("NO_PROXY");
        preferences.network_http_no_proxy = format!("localhost,127.0.0.1,::1,{bypass}");
    }
    if std::env::args().any(|arg| arg == "--transparent") {
        preferences.shell_background_color_rgba = [0.0; 4];
    }
    let builder = ServoBuilder::default().preferences(preferences);
    if let Some(profile) = &opts.config_dir {
        for store in ["clientstorage", "cachestorage"] {
            std::fs::create_dir_all(profile.join(store).join("default_v1"))
                .map_err(|e| format!("无法创建 Servo 存储目录 {}（{e}）", profile.display()))?;
        }
    }
    let engine = builder
        .opts(opts)
        .event_loop_waker(Box::new(waker.clone()))
        .build();
    let page = Rc::new(Page {
        document: RefCell::new(Some(Url::parse("about:blank")?)),
        remote,
        ..Page::default()
    });
    let view = WebViewBuilder::new(&engine, context.clone())
        .delegate(page.clone())
        .build();
    #[cfg(windows)]
    let mut frame_buffer: Option<frame_buffer::FrameBuffer> = None;
    let mut awaiting_frame = false;
    let mut frames_paused = false;
    loop {
        let event = if !frames_paused && view.animating() {
            match rx.recv_timeout(Duration::from_millis(16)) {
                Ok(ev) => ev,
                Err(mpsc::RecvTimeoutError::Timeout) => Event::Wake,
                Err(_) => break,
            }
        } else {
            rx.recv()?
        };
        match event {
            Event::Wake => waker.queued.store(false, Ordering::Release),
            Event::Command(cmd) => match cmd {
                Command::Close => break,
                Command::PauseFrames { paused } => {
                    frames_paused = paused;
                    if !paused {
                        page.dirty.set(true);
                    }
                }
                #[cfg(windows)]
                Command::FrameBuffer {
                    name,
                    capacity,
                    generation,
                } => {
                    frame_buffer = frame_buffer::FrameBuffer::open(&name, capacity, generation);
                }
                Command::Presented => awaiting_frame = false,
                Command::Load { url, zoom } => {
                    let allowed = if page.remote {
                        matches!(url.scheme(), "http" | "https")
                    } else {
                        url.scheme() == "file"
                    };
                    if !allowed && url.as_str() != "about:blank" {
                        message(json!({"event":"loaded","url":url,"ok":false}));
                        continue;
                    }
                    page.navigated.set(true);
                    *page.document.borrow_mut() = Some(url.clone());
                    view.set_page_zoom(zoom.unwrap_or(1.0).clamp(0.25, 5.0));
                    view.load(url);
                }
                Command::Back => {
                    if page.can_go_back.get() && view.can_go_back() {
                        view.go_back(1);
                    }
                }
                Command::Forward => {
                    if page.remote && view.can_go_forward() {
                        view.go_forward(1);
                    }
                }
                Command::SetZoom { factor } => {
                    if factor.is_finite() {
                        view.set_page_zoom(factor.clamp(0.25, 5.0));
                    }
                }
                Command::Reload => view.reload(),
                Command::OutlineSvg { svg, id } => {
                    let outlined = if page.remote {
                        None
                    } else {
                        parse_chart_svg(&svg).ok().and_then(|tree| {
                            let xml = tree.to_string(&resvg::usvg::WriteOptions::default());
                            (xml.len() <= 8 * 1024 * 1024)
                                .then(|| base64::engine::general_purpose::STANDARD.encode(xml))
                        })
                    };
                    message(json!({"event":"result","id":id,"value":outlined}));
                }
                Command::Resize {
                    width,
                    height,
                    scale,
                } => {
                    if width == 0
                        || height == 0
                        || u64::from(width) * u64::from(height) > 32 * 1024 * 1024
                        || !scale.is_finite()
                        || scale <= 0.0
                    {
                        return Err("Invalid viewport".into());
                    }
                    view.set_hidpi_scale_factor(euclid::Scale::new(scale));
                    view.resize(PhysicalSize::new(width, height));
                }
                Command::ZoomPage { factor } => {
                    if factor.is_finite() && factor > 0.0 {
                        view.set_page_zoom((view.page_zoom() * factor).clamp(0.4, 8.0));
                    }
                }
                Command::Focus { focused } => view.set_focused(focused),
                Command::Evaluate { script, id } => {
                    view.evaluate_javascript(script, move |result| {
                        message(
                            json!({"event":"result","id":id,"value":result.ok().map(js_value)}),
                        );
                    });
                }
                Command::Screenshot { id } => {
                    view.take_screenshot(None, move |result| match result {
                        Ok(image) => {
                            message(json!({"event":"screenshot","id":id}));
                            if packet(image.width(), image.height(), image.as_raw()).is_err() {
                                std::process::exit(0);
                            }
                        }
                        Err(_) => message(json!({"event":"result","id":id,"value":null})),
                    });
                }
                Command::ExportSvg {
                    svg,
                    background,
                    id,
                } => {
                    let result = if page.remote {
                        Err("SVG export requires a local chart".into())
                    } else {
                        export_svg(&svg, background)
                    };
                    match result {
                        Ok(png) => message(json!({"event":"result","id":id,"value":{"png":png}})),
                        Err(error) => message(
                            json!({"event":"result","id":id,"value":{"error":error.to_string()}}),
                        ),
                    }
                }
                Command::Move { x, y } => {
                    view.notify_input_event(InputEvent::MouseMove(MouseMoveEvent::new(
                        DevicePoint::new(x, y).into(),
                    )));
                }
                Command::Button { x, y, button, down } => {
                    let action = if down {
                        MouseButtonAction::Down
                    } else {
                        MouseButtonAction::Up
                    };
                    view.notify_input_event(InputEvent::MouseButton(MouseButtonEvent::new(
                        action,
                        MouseButton::from(button),
                        DevicePoint::new(x, y).into(),
                    )));
                }
                Command::Wheel { x, y, dx, dy } => {
                    view.notify_input_event(InputEvent::Wheel(WheelEvent::new(
                        WheelDelta {
                            x: dx,
                            y: dy,
                            z: 0.0,
                            mode: WheelMode::DeltaPixel,
                        },
                        DevicePoint::new(x, y).into(),
                    )));
                }
                Command::Key {
                    key,
                    down,
                    repeat,
                    ctrl,
                    shift,
                    alt,
                    meta,
                } => {
                    if let Ok(key) = key.parse::<Key>() {
                        let state = if down { KeyState::Down } else { KeyState::Up };
                        let mut event = KeyboardEvent::from_state_and_key(state, key);
                        event.event.repeat = repeat;
                        event.event.modifiers.set(Modifiers::CONTROL, ctrl);
                        event.event.modifiers.set(Modifiers::SHIFT, shift);
                        event.event.modifiers.set(Modifiers::ALT, alt);
                        event.event.modifiers.set(Modifiers::META, meta);
                        view.notify_input_event(InputEvent::Keyboard(event));
                    }
                }
            },
        }
        engine.spin_event_loop();
        if !frames_paused && !awaiting_frame && page.dirty.replace(false) {
            context.prepare_for_rendering();
            view.paint();
            let size = context.size();
            let rect = DeviceIntRect::new(
                DeviceIntPoint::zero(),
                DeviceIntPoint::new(size.width as i32, size.height as i32),
            );
            if let Some(image) = context.read_to_image(rect) {
                #[cfg(windows)]
                let shared = frame_buffer
                    .as_mut()
                    .is_some_and(|buf| buf.publish(image.width(), image.height(), image.as_raw()));
                #[cfg(not(windows))]
                let shared = false;
                if !shared {
                    packet(image.width(), image.height(), image.as_raw())?;
                }
                awaiting_frame = true;
            }
            context.present();
        }
    }
    Ok(())
}

fn main() {
    if let Err(error) = run() {
        message(json!({"event":"error","text":error.to_string()}));
        std::process::exit(1);
    }
}

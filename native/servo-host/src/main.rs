#![cfg_attr(windows, windows_subsystem = "windows")]
//! DriFox 内部页面的 Servo 渲染进程。仅通过父进程管道接收输入和返回画面。
use std::cell::{Cell, RefCell};
use std::collections::BTreeMap;
use std::error::Error;
use std::io::{self, BufRead, Write};
use std::rc::{Rc, Weak};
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
use gleam::gl::Gl;
use serde::Deserialize;
use serde_json::{Value, json};
use servo::{
    DeviceIntPoint, DeviceIntRect, DevicePoint, EventLoopWaker, InputEvent, JSValue, Key, KeyState,
    KeyboardEvent, LoadStatus, Modifiers, MouseButton, MouseButtonAction, MouseButtonEvent,
    MouseMoveEvent, NavigationRequest, RenderingContext, ServoBuilder, SoftwareRenderingContext,
    WebView, WebViewBuilder, WebViewDelegate, WheelDelta, WheelEvent, WheelMode,
};
use url::Url;

mod controls;
#[cfg(windows)]
mod frame_buffer;
#[cfg(unix)]
#[path = "unix_frame_buffer.rs"]
mod frame_buffer;
mod location;

#[derive(Deserialize)]
#[serde(tag = "command", rename_all = "snake_case")]
enum Command {
    CreateView,
    CloseView,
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
    GetCookies {
        url: Url,
        id: u64,
    },
    ControlReply {
        key: u64,
        value: Value,
    },
    Composition {
        state: servo::CompositionState,
        data: String,
    },
    SetTheme {
        dark: bool,
    },
    Touch {
        phase: servo::TouchEventType,
        id: i32,
        x: f32,
        y: f32,
        pen: bool,
    },
    MediaAction {
        action: servo::MediaSessionActionType,
    },
    ExitFullscreen,
    Accessibility {
        active: bool,
    },
    AccessibilityAction {
        action: servo::accesskit::ActionRequest,
    },
    Geometry {
        size: [i32; 2],
        available: [i32; 2],
        rect: [i32; 4],
    },
    Inspector {
        enabled: bool,
    },
    DevtoolsReply {
        key: u64,
        allow: bool,
    },
    Position {
        key: u64,
        position: Option<servo::GeolocationPositionData>,
    },
    SiteData {
        id: u64,
    },
    ClearSiteData {
        site: String,
        id: u64,
    },
    CacheEntries {
        id: u64,
    },
    ClearCache,
    SetOnline {
        online: bool,
    },
    ClearHistory,
    UserContent {
        scripts: Vec<String>,
        styles: Vec<String>,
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
    FrameBuffer {
        name: String,
        capacity: usize,
        generation: u64,
    },
    Presented,
    Close,
}

#[derive(Deserialize)]
struct Request {
    #[serde(default)]
    view_id: u32,
    #[serde(flatten)]
    command: Command,
}

enum Event {
    Wake,
    Command(Request),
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
static OUTPUT: std::sync::OnceLock<std::sync::Mutex<std::fs::File>> = std::sync::OnceLock::new();

fn init_output() -> io::Result<()> {
    // 引擎及 DevTools 的文本日志不能混入 Qt 的二进制帧协议。
    #[cfg(unix)]
    let output = {
        use std::os::fd::AsFd;
        let output = io::stdout().as_fd().try_clone_to_owned()?;
        if unsafe { libc::dup2(libc::STDERR_FILENO, libc::STDOUT_FILENO) } < 0 {
            return Err(io::Error::last_os_error());
        }
        std::fs::File::from(output)
    };
    #[cfg(windows)]
    let output = {
        use std::os::windows::io::{AsHandle, AsRawHandle};
        let output = io::stdout().as_handle().try_clone_to_owned()?;
        if unsafe {
            winapi::um::processenv::SetStdHandle(
                winapi::um::winbase::STD_OUTPUT_HANDLE,
                io::stderr().as_raw_handle().cast(),
            )
        } == 0
        {
            return Err(io::Error::last_os_error());
        }
        std::fs::File::from(output)
    };
    OUTPUT
        .set(std::sync::Mutex::new(output))
        .map_err(|_| io::Error::other("重复初始化输出"))
}

fn packet(view_id: u32, width: u32, height: u32, bytes: &[u8]) -> io::Result<()> {
    let mut output = OUTPUT
        .get()
        .expect("已初始化输出")
        .lock()
        .map_err(|_| io::Error::other("输出管道不可用"))?;
    if view_id != 0 {
        output.write_all(&view_id.to_le_bytes())?;
    }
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

// 保留完整的共享帧；Qt 可按变化的行更新，也可在切换视口时读取整幅。
fn publish_rows(
    view: u32,
    width: u32,
    height: u32,
    generation: u64,
    target: &mut [u8],
    pixels: &[u8],
) {
    let stride = width as usize * 4;
    let mut first = 0;
    let mut end = height as usize;
    while first < end
        && target[first * stride..(first + 1) * stride]
            == pixels[first * stride..(first + 1) * stride]
    {
        first += 1;
    }
    while end > first
        && target[(end - 1) * stride..end * stride] == pixels[(end - 1) * stride..end * stride]
    {
        end -= 1;
    }
    target[first * stride..end * stride].copy_from_slice(&pixels[first * stride..end * stride]);
    message(
        view,
        json!({"event":"frame","width":width,"height":height,"generation":generation,"first_row":first,"end_row":end}),
    );
}

// GL returns rows from bottom to top. Compare and publish them in display order so the
// readback buffer can be reused without a separate full-frame vertical flip.
fn publish_rows_from_gl(
    view: u32,
    width: u32,
    height: u32,
    generation: u64,
    target: &mut [u8],
    pixels: &[u8],
) {
    let stride = width as usize * 4;
    let mut first = 0;
    let mut end = height as usize;
    while first < end
        && target[first * stride..(first + 1) * stride]
            == pixels[(end - first - 1) * stride..(end - first) * stride]
    {
        first += 1;
    }
    while end > first
        && target[(end - 1) * stride..end * stride]
            == pixels[(height as usize - end) * stride..(height as usize - end + 1) * stride]
    {
        end -= 1;
    }
    for row in first..end {
        let source_row = height as usize - row - 1;
        target[row * stride..(row + 1) * stride]
            .copy_from_slice(&pixels[source_row * stride..(source_row + 1) * stride]);
    }
    message(
        view,
        json!({"event":"frame","width":width,"height":height,"generation":generation,"first_row":first,"end_row":end}),
    );
}

#[cfg(test)]
#[test]
fn publish_rows_from_gl_flips_rows_without_changing_pixels() {
    let mut target = vec![0; 3 * 2 * 4];
    let pixels = [
        2, 2, 2, 255, 2, 2, 2, 255, 1, 1, 1, 255, 1, 1, 1, 255, 0, 0, 0, 255, 0, 0, 0, 255,
    ];
    publish_rows_from_gl(0, 2, 3, 1, &mut target, &pixels);
    assert_eq!(
        target,
        [
            0, 0, 0, 255, 0, 0, 0, 255, 1, 1, 1, 255, 1, 1, 1, 255, 2, 2, 2, 255, 2, 2, 2, 255,
        ]
    );
}

fn message(view_id: u32, value: Value) {
    if packet(view_id, 0, 0, value.to_string().as_bytes()).is_err() {
        // 父进程退出后管道失效，连同当前页面退出。
        std::process::exit(0);
    }
}

#[derive(Default)]
struct Page {
    id: u32,
    document: RefCell<Option<Url>>,
    remote: bool,
    ready: Cell<bool>,
    navigated: Cell<bool>,
    can_go_back: Cell<bool>,
    loading: Cell<bool>,
    pending_local_completion: Cell<bool>,
    dirty: Cell<bool>,
    context: RefCell<Option<Rc<SoftwareRenderingContext>>>,
    popups: Rc<RefCell<Vec<WebView>>>,
    controls: RefCell<controls::Controls>,
    inspecting: Cell<bool>,
    screen: Cell<Option<servo::ScreenGeometry>>,
    location: Rc<location::Location>,
}
struct PopupPage {
    parent: u32,
    pending: Weak<RefCell<Vec<WebView>>>,
}
impl WebViewDelegate for PopupPage {
    fn request_navigation(&self, view: WebView, request: NavigationRequest) {
        if request.url.as_str() == "about:blank" {
            // window.open() 可以先创建空窗口，再由脚本设置目标地址。
            request.allow();
            return;
        }
        let url = request.url.clone();
        request.deny();
        if let Some(pending) = self.pending.upgrade() {
            let mut pending = pending.borrow_mut();
            if let Some(index) = pending.iter().position(|popup| popup == &view) {
                pending.remove(index);
                if matches!(url.scheme(), "http" | "https") {
                    message(self.parent, json!({"event":"popup","url":url}));
                }
            }
        }
    }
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
    fn request_create_new(&self, _: WebView, request: servo::CreateNewWebViewRequest) {
        // 新窗口请求（target=_blank / window.open）只取 URL 交给 Python 开标签，
        // 弹出的 WebView 不渲染，仅保持存活以接收首次导航。
        let Some(context) = self.context.borrow().clone() else {
            return;
        };
        let view = request
            .builder(context)
            .delegate(Rc::new(PopupPage {
                parent: self.id,
                pending: Rc::downgrade(&self.popups),
            }))
            .build();
        let mut popups = self.popups.borrow_mut();
        if popups.len() >= 16 {
            popups.remove(0);
        }
        popups.push(view);
    }

    fn show_embedder_control(&self, _: WebView, control: servo::EmbedderControl) {
        self.controls.borrow_mut().show(self.id, control);
    }
    fn hide_embedder_control(&self, _: WebView, id: servo::EmbedderControlId) {
        self.controls.borrow_mut().hide(self.id, id);
    }

    fn request_permission(&self, _: WebView, request: servo::PermissionRequest) {
        if self.remote {
            self.controls.borrow_mut().permission(self.id, request);
        } else {
            request.deny();
        }
    }
    fn request_authentication(&self, _: WebView, request: servo::AuthenticationRequest) {
        if self.remote {
            self.controls.borrow_mut().authenticate(self.id, request);
        }
    }
    fn show_notification(&self, _: WebView, note: servo::Notification) {
        if self.remote {
            message(
                self.id,
                json!({"event":"notification","title":note.title,"body":note.body}),
            );
        }
    }
    fn notify_accessibility_tree_update(&self, _: WebView, update: servo::accesskit::TreeUpdate) {
        message(self.id, json!({"event":"accessibility","update":update}));
    }
    fn screen_geometry(&self, _: WebView) -> Option<servo::ScreenGeometry> {
        self.screen.get()
    }
    fn notify_media_session_event(&self, _: WebView, event: servo::MediaSessionEvent) {
        message(self.id, json!({"event":"media_session","value":event}));
    }
    fn notify_fullscreen_state_changed(&self, _: WebView, fullscreen: bool) {
        message(self.id, json!({"event":"fullscreen","value":fullscreen}));
    }
    fn notify_status_text_changed(&self, _: WebView, text: Option<String>) {
        message(
            self.id,
            json!({"event":"status","text":text.unwrap_or_default()}),
        );
    }
    fn load_web_resource(&self, _: WebView, load: servo::WebResourceLoad) {
        if self.inspecting.get() {
            message(
                self.id,
                json!({"event":"diagnostic","level":"network","text":load.request().url.to_string()}),
            );
        }
    }
    fn notify_cursor_changed(&self, _: WebView, cursor: servo::Cursor) {
        message(self.id, json!({"event":"cursor","shape":cursor}));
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
                self.id,
                json!({"event":"url","url":url,"can_back":self.can_go_back.get(),
                           "can_forward":self.remote && current + 1 < entries.len()}),
            );
            if self.pending_local_completion.get() && self.document.borrow().as_ref() == Some(url) {
                self.pending_local_completion.set(false);
                message(self.id, json!({"event":"loaded","url":url,"ok":true}));
            }
        }
    }

    fn notify_page_title_changed(&self, _: WebView, title: Option<String>) {
        if self.navigated.get() {
            message(
                self.id,
                json!({"event":"title","title":title.unwrap_or_default()}),
            );
        }
    }

    fn notify_load_status_changed(&self, view: WebView, status: LoadStatus) {
        if self.navigated.get()
            && matches!(status, LoadStatus::Started | LoadStatus::HeadParsed)
            && !self.loading.replace(true)
        {
            self.controls.borrow_mut().clear(self.id);
            self.location.clear();
            message(self.id, json!({"event":"load_started"}));
        }
        if matches!(status, LoadStatus::Complete | LoadStatus::Stopped) {
            if !self.ready.replace(true) {
                message(self.id, json!({"event":"ready"}));
                return;
            }
            self.loading.set(false);
            // Servo 初始光标也是 Pointer；首次命中链接时可能没有变化通知。
            message(self.id, json!({"event":"cursor","shape":view.cursor()}));
            let url = view.url();
            // 多页同时加载时 Complete 可能先于该页的 history 通知。
            if !self.remote
                && status == LoadStatus::Complete
                && url.as_ref() != self.document.borrow().as_ref()
            {
                self.pending_local_completion.set(true);
                return;
            }
            self.pending_local_completion.set(false);
            message(
                self.id,
                json!({"event":"loaded", "url":url,
                           "ok":status == LoadStatus::Complete}),
            );
        }
    }

    fn show_console_message(&self, _: WebView, level: servo::ConsoleLogLevel, text: String) {
        if self.inspecting.get() {
            message(
                self.id,
                json!({"event":"diagnostic","level":format!("{level:?}"),"text":text}),
            );
        }
        if !self.remote {
            message(self.id, json!({"event":"console", "text":text}));
        }
    }

    fn notify_crashed(&self, _: WebView, reason: String, _: Option<String>) {
        message(self.id, json!({"event":"error", "text":reason}));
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

struct HostView {
    view: WebView,
    page: Rc<Page>,
    context: Rc<SoftwareRenderingContext>,
    engine: servo::Servo,
    scripts: Vec<Rc<servo::UserScript>>,
    styles: Vec<Rc<servo::user_contents::UserStyleSheet>>,
    frames_paused: bool,
    awaiting_frame: bool,
    frame_buffer: Option<frame_buffer::FrameBuffer>,
    readback: Vec<u8>,
}

// 只有 WGL 仍在使用时才切换；显式软件档或 WARP 自身的错误直接返回。
#[cfg(any(windows, test))]
fn with_graphics_fallback<T, E: std::fmt::Debug>(
    mut initialize: impl FnMut() -> Result<T, E>,
    switch_to_warp: impl FnOnce() -> bool,
) -> Result<T, E> {
    match initialize() {
        Err(error) if switch_to_warp() => {
            eprintln!("Servo: WGL initialization failed ({error:?}); retrying with ANGLE/WARP");
            initialize()
        }
        result => result,
    }
}

#[cfg(test)]
#[test]
fn graphics_backend_retries_only_after_switching() {
    let success = with_graphics_fallback(|| Ok::<_, &str>(1), || panic!("unexpected switch"));
    assert_eq!(success, Ok(1));

    let mut attempts = [Err("pixel format"), Ok(2)].into_iter();
    assert_eq!(
        with_graphics_fallback(|| attempts.next().unwrap(), || true),
        Ok(2)
    );
    let mut attempts = [Err("WGL"), Err("WARP")].into_iter();
    assert_eq!(
        with_graphics_fallback(|| attempts.next().unwrap(), || true),
        Err::<(), _>("WARP")
    );
    let mut attempts = [Err("software initialization")].into_iter();
    assert_eq!(
        with_graphics_fallback(|| attempts.next().unwrap(), || false),
        Err::<(), _>("software initialization")
    );
}

impl HostView {
    fn new(id: u32, remote: bool, engine: &servo::Servo) -> Result<Self, Box<dyn Error>> {
        let size = PhysicalSize::new(1, 1);
        let initialize = || {
            SoftwareRenderingContext::new(size).and_then(|context| {
                context.make_current()?;
                Ok(context)
            })
        };
        #[cfg(windows)]
        let context = with_graphics_fallback(
            initialize,
            surfman::wgl::connection::Connection::disable_after_initialization_failure,
        );
        #[cfg(not(windows))]
        let context = initialize();
        let context =
            Rc::new(context.map_err(|e| format!("Servo graphics initialization: {e:?}"))?);
        let mut location = location::Location::default();
        location.view = id;
        let page = Rc::new(Page {
            location: Rc::new(location),
            document: RefCell::new(Some(Url::parse("about:blank")?)),
            remote,
            id,
            context: RefCell::new(Some(context.clone())),
            ..Page::default()
        });
        let mut builder = WebViewBuilder::new(engine, context.clone())
            .delegate(page.clone())
            .user_content_manager(Rc::new(servo::UserContentManager::new(engine)));
        if remote {
            builder = builder.geolocation_delegate(page.location.clone());
        }
        let view = builder.build();
        Ok(Self {
            view,
            page,
            context,
            engine: engine.clone(),
            scripts: Vec::new(),
            styles: Vec::new(),
            frames_paused: false,
            awaiting_frame: false,
            frame_buffer: None,
            readback: Vec::new(),
        })
    }
    fn command(&mut self, command: Command) -> Result<(), Box<dyn Error>> {
        let view = &self.view;
        let page = &self.page;
        let engine = &self.engine;
        let view_id = page.id;
        match command {
            Command::DevtoolsReply { .. }
            | Command::Close
            | Command::CreateView
            | Command::CloseView => {}
            Command::PauseFrames { paused } => {
                self.frames_paused = paused;
                if paused {
                    // 隐藏页面不会再读回像素。把软件 surface 缩到最小，释放暂停页
                    // 持有的 swap-chain backing store；恢复时 Python 会先发送 resize，
                    // 再解除暂停，因此不会改变可见页面的最终尺寸。
                    view.resize(PhysicalSize::new(1, 1));
                }
                // 隐藏视图让 Servo 停掉动画、把定时器下限降到 1s、display list 跳过绘制。
                // 与 frames_paused 是同一处状态切换，不另设标志：两者语义都是「本页不可见」。
                // 两个分支都置脏：set_hidden 只提交 display list，不碰本宿主的 page.dirty，
                // 恢复时靠这一位触发回读，否则隐藏期间的内容变化不会上屏。
                page.dirty.set(true);
                if paused {
                    view.hide();
                } else {
                    view.show();
                }
            }
            Command::FrameBuffer {
                name,
                capacity,
                generation,
            } => {
                self.frame_buffer = frame_buffer::FrameBuffer::open(&name, capacity, generation);
            }
            Command::Presented => self.awaiting_frame = false,
            Command::Load { url, zoom } => {
                let allowed = if page.remote {
                    matches!(url.scheme(), "http" | "https")
                } else {
                    url.scheme() == "file"
                };
                if !allowed && url.as_str() != "about:blank" {
                    message(view_id, json!({"event":"loaded","url":url,"ok":false}));
                    return Ok(());
                }
                page.pending_local_completion.set(false);
                page.navigated.set(true);
                *page.document.borrow_mut() = Some(url.clone());
                view.set_page_zoom(zoom.unwrap_or(1.0).clamp(0.25, 5.0));
                view.load(url);
            }
            Command::ControlReply { key, value } => page.controls.borrow_mut().answer(key, value),
            Command::Composition { state, data } => {
                view.notify_input_event(InputEvent::Ime(servo::ImeEvent::Composition(
                    servo::CompositionEvent { state, data },
                )));
            }
            Command::SetTheme { dark } => view.notify_theme_change(if dark {
                servo::Theme::Dark
            } else {
                servo::Theme::Light
            }),
            Command::Touch {
                phase,
                id,
                x,
                y,
                pen,
            } => {
                let pointer = if pen {
                    servo::TouchPointerType::Pen
                } else {
                    servo::TouchPointerType::Touch
                };
                let event = servo::TouchEvent::new(
                    phase,
                    servo::TouchId(id),
                    DevicePoint::new(x, y).into(),
                    pointer,
                );
                view.notify_input_event(InputEvent::Touch(event));
            }
            Command::Accessibility { active } => {
                view.set_accessibility_active(active);
            }
            Command::AccessibilityAction { action } => {
                if view.accesskit_tree_id().is_some() {
                    engine.forward_accessibility_action(action);
                }
            }
            Command::Geometry {
                size,
                available,
                rect,
            } => {
                page.screen.set(Some(servo::ScreenGeometry {
                    size: servo::DeviceIntSize::new(size[0], size[1]),
                    available_size: servo::DeviceIntSize::new(available[0], available[1]),
                    window_rect: DeviceIntRect::from_origin_and_size(
                        DeviceIntPoint::new(rect[0], rect[1]),
                        servo::DeviceIntSize::new(rect[2], rect[3]),
                    ),
                }));
            }
            Command::Inspector { enabled } => page.inspecting.set(enabled),
            Command::ExitFullscreen => view.exit_fullscreen(),
            Command::MediaAction { action } => view.notify_media_session_action_event(action),
            Command::UserContent { scripts, styles } => {
                if let Some(manager) = view.user_content_manager() {
                    for script in self.scripts.drain(..) {
                        manager.remove_script(script);
                    }
                    for style in self.styles.drain(..) {
                        manager.remove_stylesheet(style);
                    }
                    for source in scripts {
                        let script = Rc::new(servo::UserScript::from(source));
                        manager.add_script(script.clone());
                        self.scripts.push(script);
                    }
                    for source in styles {
                        let style = Rc::new(servo::user_contents::UserStyleSheet::new(
                            source,
                            Url::parse("about:blank")?,
                        ));
                        manager.add_stylesheet(style.clone());
                        self.styles.push(style);
                    }
                }
            }
            Command::ClearHistory => view.clear_session_history(),
            Command::Position { key, position } => page.location.answer(key, position),
            Command::SiteData { id } => {
                let sites: Vec<_> = engine.site_data_manager().site_data(servo::StorageType::all()).iter()
                    .map(|s| json!({"name": s.name(), "cookies": s.storage_types().contains(servo::StorageType::Cookies),
                        "local": s.storage_types().contains(servo::StorageType::Local),
                        "session": s.storage_types().contains(servo::StorageType::Session)})).collect();
                message(view_id, json!({"event":"result","id":id,"value":sites}));
            }
            Command::ClearSiteData { site, id } => {
                engine
                    .site_data_manager()
                    .clear_site_data(&[&site], servo::StorageType::all());
                message(view_id, json!({"event":"result","id":id,"value":true}));
            }
            Command::CacheEntries { id } => {
                let urls: Vec<_> = engine
                    .network_manager()
                    .cache_entries()
                    .iter()
                    .map(|e| e.key().to_owned())
                    .collect();
                message(view_id, json!({"event":"result","id":id,"value":urls}));
            }
            Command::ClearCache => engine.network_manager().clear_cache(),
            Command::SetOnline { online } => engine.network_manager().set_online_state(online),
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
                message(view_id, json!({"event":"result","id":id,"value":outlined}));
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
                        view_id,
                        json!({"event":"result","id":id,"value":result.ok().map(js_value)}),
                    );
                });
            }
            Command::GetCookies { url, id } => {
                // 异步版本：同步接口在渲染线程上阻塞等回复，会卡住当前帧。
                // CookieSource::HTTP 不过滤 HttpOnly，登录态 cookie 需要它。
                engine.site_data_manager().cookies_for_url_async(
                    url,
                    servo::CookieSource::HTTP,
                    move |cookies| {
                        let list: Vec<Value> = cookies
                            .iter()
                            .map(|cookie| {
                                json!({
                                    "name": cookie.name(),
                                    "value": cookie.value(),
                                    "domain": cookie.domain(),
                                    "path": cookie.path(),
                                })
                            })
                            .collect();
                        message(view_id, json!({"event":"result","id":id,"value":list}));
                    },
                );
            }
            Command::Screenshot { id } => {
                view.take_screenshot(None, move |result| match result {
                    Ok(image) => {
                        message(view_id, json!({"event":"screenshot","id":id}));
                        if packet(view_id, image.width(), image.height(), image.as_raw()).is_err() {
                            std::process::exit(0);
                        }
                    }
                    Err(_) => message(view_id, json!({"event":"result","id":id,"value":null})),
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
                    Ok(png) => message(
                        view_id,
                        json!({"event":"result","id":id,"value":{"png":png}}),
                    ),
                    Err(error) => message(
                        view_id,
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
        }
        Ok(())
    }
    fn paint(&mut self) -> Result<(), Box<dyn Error>> {
        if !self.frames_paused && !self.awaiting_frame && self.page.dirty.replace(false) {
            let context = &self.context;
            context
                .make_current()
                .map_err(|e| format!("Servo context: {e:?}"))?;
            context.prepare_for_rendering();
            self.view.paint();
            let size = context.size();
            // `prepare_for_rendering` binds Servo's current framebuffer. Rebind after painting
            // because page rendering may leave another framebuffer selected.
            context.prepare_for_rendering();
            let width = size.width as usize;
            let height = size.height as usize;
            let len = width
                .checked_mul(height)
                .and_then(|value| value.checked_mul(4));
            if let Some(len) = len {
                self.readback.resize(len, 0);
                let gl = context.gleam_gl_api();
                gl.read_pixels_into_buffer(
                    0,
                    0,
                    size.width as i32,
                    size.height as i32,
                    gleam::gl::RGBA,
                    gleam::gl::UNSIGNED_BYTE,
                    &mut self.readback,
                );
                if gl.get_error() == gleam::gl::NO_ERROR {
                    let shared = self.frame_buffer.as_mut().is_some_and(|buf| {
                        buf.publish_from_gl(self.page.id, size.width, size.height, &self.readback)
                    });
                    if !shared {
                        let mut image = Vec::with_capacity(len);
                        for row in (0..height).rev() {
                            image.extend_from_slice(
                                &self.readback[row * width * 4..(row + 1) * width * 4],
                            );
                        }
                        packet(self.page.id, size.width, size.height, &image)?;
                    }
                    self.awaiting_frame = true;
                }
            }
            context.present();
        }
        Ok(())
    }
}

#[derive(Default)]
struct DebugServer {
    next: Cell<u64>,
    connections: RefCell<BTreeMap<u64, servo::AllowOrDenyRequest>>,
}

impl servo::ServoDelegate for DebugServer {
    fn notify_devtools_server_started(&self, port: u16, _: String) {
        message(0, json!({"event":"devtools_started","port":port}));
    }
    fn request_devtools_connection(&self, request: servo::AllowOrDenyRequest) {
        let key = self.next.get() + 1;
        self.next.set(key);
        self.connections.borrow_mut().insert(key, request);
        message(0, json!({"event":"devtools_connection","id":key}));
    }
}

fn run() -> Result<(), Box<dyn Error>> {
    init_output()?;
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
        let _ = tx.send(Event::Command(Request {
            view_id: 0,
            command: Command::Close,
        }));
    });
    let _ = rustls::crypto::aws_lc_rs::default_provider().install_default();
    let opts = servo::Opts {
        config_dir: std::env::var_os("DRIFOX_SERVO_PROFILE").map(Into::into),
        ..servo::Opts::default()
    };
    let remote = std::env::args().nth(1).as_deref() == Some("--remote");
    #[cfg(windows)]
    let mut preferences = font_preferences();
    #[cfg(not(windows))]
    let mut preferences = servo::Preferences::default();
    // 聊天卡片使用 2D canvas/SVG。WebGL2/WebGPU 仅在远程网页宿主中打开，
    // 避免本地消息页面无条件进入额外的图形能力路径。
    preferences.dom_webgl2_enabled = remote;
    preferences.dom_webgpu_enabled = remote;
    preferences.dom_geolocation_enabled = remote;
    preferences.dom_notification_enabled = remote;
    preferences.accessibility_enabled = true;
    let debug_port = if remote {
        std::env::var("DRIFOX_SERVO_DEVTOOLS_PORT")
            .ok()
            .and_then(|p| p.parse::<u16>().ok())
            .filter(|p| *p > 0)
    } else {
        None
    };
    if let Some(port) = debug_port {
        preferences.devtools_server_enabled = true;
        preferences.devtools_server_listen_address = format!("127.0.0.1:{port}");
    }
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
    let debug_server = Rc::new(DebugServer::default());
    if debug_port.is_some() {
        engine.set_delegate(debug_server.clone());
    }
    let shared = std::env::args().any(|arg| arg == "--shared");
    let mut views = BTreeMap::new();
    if !shared {
        views.insert(0, HostView::new(0, remote, &engine)?);
    }
    loop {
        let event = if views
            .values()
            .any(|v| !v.frames_paused && v.view.animating())
        {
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
            Event::Command(Request { view_id, command }) => match command {
                Command::Close => break,
                Command::DevtoolsReply { key, allow } => {
                    if let Some(request) = debug_server.connections.borrow_mut().remove(&key) {
                        if allow {
                            request.allow();
                        } else {
                            request.deny();
                        }
                    }
                }
                Command::CreateView if shared && view_id != 0 => {
                    if let std::collections::btree_map::Entry::Vacant(entry) = views.entry(view_id)
                    {
                        match HostView::new(view_id, remote, &engine) {
                            Ok(view) => {
                                entry.insert(view);
                            }
                            Err(error) => {
                                message(view_id, json!({"event":"error","text":error.to_string()}))
                            }
                        }
                    }
                }
                Command::CloseView if shared => {
                    views.remove(&view_id);
                }
                command => {
                    if let Some(view) = views.get_mut(&view_id) {
                        if let Err(error) = view.command(command) {
                            message(view_id, json!({"event":"error","text":error.to_string()}));
                        }
                    }
                }
            },
        }
        engine.spin_event_loop();
        for view in views.values_mut() {
            view.paint()?;
        }
    }
    Ok(())
}

fn main() {
    if let Err(error) = run() {
        eprintln!("{error}");
        std::process::exit(1);
    }
}

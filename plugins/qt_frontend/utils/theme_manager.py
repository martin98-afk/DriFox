# -*- coding: utf-8 -*-
"""
主题管理器
- 支持两层扫描：内置主题 (plugins/system-themes/themes/) + 用户主题 (~/.drifox/themes/)
- 用户主题优先级高，同名覆盖内置主题
- 每个主题一个文件夹，支持资源文件（图片等）
- 完全从文件读取，不硬编码主题数据
- 参考技能加载模式设计（多层搜索 + 合并）
"""

import hashlib
import logging
import os
import pickle
import re
import threading
import time
import weakref
from functools import lru_cache
from pathlib import Path
from typing import Dict, NamedTuple, Optional

logger = logging.getLogger(__name__)

# 消息和图表的首帧使用这些必需颜色。缺项时取 Qt 自带的初始值，不能沿用已经卸载的主题。
_CARD_COLORS = frozenset(
    "card_bg_solid content_bg border border_accent text_primary text_secondary text_muted "
    "accent accent_warm hover_bg selected_bg".split()
)


def _card_palette(colors: dict) -> dict:
    if _CARD_COLORS.issubset(colors):
        return colors
    from .design_tokens import _THEME_TOKEN_DEFAULTS

    result = colors.copy()
    for key in _CARD_COLORS.difference(colors):
        attr = "TEXT_ACCENT" if key == "accent" else key.upper()
        result[key] = _THEME_TOKEN_DEFAULTS[attr]
    return result


# 指纹全量扫描窗口（秒）：窗口内只要主题根目录 mtime 未变，就复用上次指纹
# 而不做逐文件扫描。插件/主题目录增删会改父目录 mtime，必被捕获；
# 仅「已存在 yaml 就地改内容」会延迟到本窗口之后（或显式 reload(force=True)）。
_FINGERPRINT_FULL_WINDOW_S = 10.0

# 动画背景帧率上限：素材按 12fps 制作，主题写再高也没有帧可用，
# 且解码成本随时长线性上升（640x360 单帧约 3ms），必须 clamp。
_ANIM_FPS_CAP = 15

# 聚合表只用于加速解析，已加载的主题由 _themes 独立持有，不受缓存逐出影响。
_YAML_CACHE_LIMIT = 256


class _ThemeCatalog(NamedTuple):
    fingerprint: str
    signature: tuple
    checked_at: float
    themes: dict[str, dict] | None


class ThemeManager:
    """主题管理器 - 单例，纯文件驱动"""

    _instance = None

    def __new__(cls):
        if cls._instance is None:
            cls._instance = super().__new__(cls)
            cls._instance._initialized = False
        return cls._instance

    def __init__(self):
        if self._initialized:
            return
        self._initialized = True
        self._themes: Dict[str, dict] = {}
        # 延迟加载：首次访问主题数据时再扫描，避免 import 时触发文件 I/O
        self._themes_loaded = False
        # 🚀 P5c：主题源目录 mtime 指纹缓存（reload 短路用，None=未计算）
        self._themes_fingerprint: Optional[str] = None
        # [PERF] 指纹计算的根目录预检缓存：Windows + 杀软环境实测单次目录枚举
        # ~26ms、单次 stat ~6ms，旧实现两轮 rglob 全树扫（17 个主题 yaml）要
        # 550~1050ms 主线程阻塞。改为「根目录 mtime 预检 + 单层 scandir」：
        # 根目录未变且全量扫描窗口未过期时直接复用上次指纹（仅 6 次 stat）。
        self._fingerprint_root_sig: Optional[tuple] = None
        self._fingerprint_full_checked_at: float = 0.0

    # ── 扫描加载 ──────────────────────────────────────────

    def _read_catalog(self, roots, *, force: bool) -> _ThemeCatalog:
        """扫描和解析只产生临时表，不向界面暴露构建中的主题。"""
        fp, files, signature, checked_at = self._scan_themes(roots, force=force)
        themes = None
        if force or fp != self._themes_fingerprint:
            from ..dependencies import base_paths

            user_dir = base_paths.get_app_data_dir() / "themes"
            themes = {}
            for base, path, theme_dir, stamp in files:
                self._load_yaml(path, theme_dir, is_builtin=base != user_dir, stamp=stamp, target=themes)
            if not themes:
                logger.warning("[ThemeManager] 未加载到任何主题")
        return _ThemeCatalog(fp, signature, checked_at, themes)

    def _apply_catalog(self, catalog: _ThemeCatalog) -> None:
        self._themes_fingerprint, self._fingerprint_root_sig, self._fingerprint_full_checked_at, themes = catalog
        if themes is not None:
            self._themes = themes
            self._themes_loaded = True

    def _ensure_loaded(self):
        """未走桌面预读的入口仍可同步获取完整主题。"""
        if not self._themes_loaded:
            self._apply_catalog(self._read_catalog(self._theme_source_dirs(), force=True))

    @staticmethod
    @lru_cache(maxsize=8)
    def _parse_yaml_cached(path_str: str, mtime_ns: int, size: int) -> dict:
        """按 (路径, mtime_ns, size) 缓存 YAML 解析结果（文件变化自动失效）。

        缓存 key 含 mtime：主题文件被编辑保存后 mtime 变化 → 自动重新解析，
        reload() 无需手动清缓存即可拿到新内容。只缓存纯净的解析结果，
        元信息（_path/_dir/_is_builtin/_source）由调用方写入拷贝，不污染缓存。

        [PERF L2] 跨启动持久层：解析产物 pickle 到聚合文件
        <app_data>/cache/theme_yaml/aggregate.pickle，
        条目键 = sha1(路径|mtime_ns|size) 弱签名——文件变化即新签名 → miss →
        重解析。聚合表淘汰同一路径的旧版本，短期 LRU 只保留最近 8 次解析。
        二次冷启动单次反序列化命中，免磁盘 IO +
        PyYAML 全量解析（70 主题 ~350-400ms → 实测 <100ms）。
        - pickle 安全边界：缓存文件仅本程序写入（app_data 内），读侧全量
          try/except（损坏/缺文件/任何异常 → 当空表 → 静默回退正常解析，
          缓存问题绝不阻塞/崩溃主题加载）
        - 写入：解析后标 dirty + 0.5s 去抖 Timer 后台合并写（临时文件 +
          os.replace 原子替换），不占启动路径、首启批量不重复写
        """
        sig = ThemeManager._yaml_cache_sig(path_str, mtime_ns, size)
        agg = ThemeManager._load_yaml_agg()
        with ThemeManager._yaml_agg_lock:
            versions = ThemeManager._yaml_versions
            old = versions.pop(path_str, None)
            if old is not None and old != sig:
                agg.pop(old, None)
                ThemeManager._yaml_agg_dirty.discard(old)
            versions[path_str] = sig
            if len(versions) > _YAML_CACHE_LIMIT:
                versions.pop(next(iter(versions)))
            cached = agg.get(sig)
        if cached is not None:
            return cached
        # 首次打开时会连续解析全部主题。优先使用 PyYAML 自带的安全 C 加载器。
        import yaml

        text = Path(path_str).read_text(encoding="utf-8")
        loader = getattr(yaml, "CSafeLoader", yaml.SafeLoader)
        try:
            parsed = yaml.load(text, Loader=loader)
        except yaml.YAMLError:
            if loader is yaml.SafeLoader:
                raise
            # 兼容纯 Python 解析器原本接受的用户主题语法。
            parsed = yaml.safe_load(text)
        if isinstance(parsed, dict):
            ThemeManager._store_yaml_agg_entry(sig, parsed)
        return parsed

    # 跨启动聚合缓存：进程内态（聚合表/去抖 Timer/dirty 集），锁内更新锁外 IO
    _yaml_versions: dict[str, str] = {}
    _yaml_agg_cache: Optional[dict] = None
    _yaml_agg_loaded = False
    _yaml_agg_dirty: set = set()
    _yaml_agg_timer: Optional[threading.Timer] = None
    _yaml_agg_lock = threading.Lock()

    @staticmethod
    def _yaml_cache_sig(path_str: str, mtime_ns: int, size: int) -> str:
        """条目弱签名：sha1(路径|mtime_ns|size)。文件变化即新签名 → 天然失效。"""
        return hashlib.sha1(f"{path_str}|{mtime_ns}|{size}".encode("utf-8")).hexdigest()

    @staticmethod
    def _yaml_agg_path() -> Path:
        from ..dependencies import base_paths

        return base_paths.get_app_data_dir() / "cache" / "theme_yaml" / "aggregate.pickle"

    @staticmethod
    def _load_yaml_agg() -> dict:
        """进程内懒加载聚合表（每进程只读盘一次）；损坏/缺文件 → 当空表。"""
        if ThemeManager._yaml_agg_loaded:
            return ThemeManager._yaml_agg_cache or {}
        with ThemeManager._yaml_agg_lock:
            if ThemeManager._yaml_agg_loaded:
                return ThemeManager._yaml_agg_cache or {}
            data: dict = {}
            try:
                p = ThemeManager._yaml_agg_path()
                if p.exists():
                    with open(p, "rb") as f:
                        loaded = pickle.load(f)
                    if isinstance(loaded, dict) and isinstance(loaded.get("entries"), dict):
                        data = loaded["entries"]
                        if len(data) > _YAML_CACHE_LIMIT:
                            from itertools import islice

                            keys = list(islice(reversed(data), _YAML_CACHE_LIMIT))
                            data = {key: data[key] for key in reversed(keys)}
            except Exception:
                data = {}  # 损坏/任何异常 → 当空表（静默回退正常解析）
            ThemeManager._yaml_versions.clear()
            ThemeManager._yaml_agg_cache = data
            ThemeManager._yaml_agg_loaded = True
            return data

    @staticmethod
    def _store_yaml_agg_entry(sig: str, parsed: dict) -> None:
        """内存表入条目 + 标 dirty + 0.5s 去抖后台合并写（首启 70 条只写一次）。"""
        with ThemeManager._yaml_agg_lock:
            ThemeManager._yaml_agg_loaded = True
            if ThemeManager._yaml_agg_cache is None:
                ThemeManager._yaml_agg_cache = {}
            entries = ThemeManager._yaml_agg_cache
            entries[sig] = parsed
            if len(entries) > _YAML_CACHE_LIMIT:
                oldest = next(iter(entries))
                del entries[oldest]
                ThemeManager._yaml_agg_dirty.discard(oldest)
            # 一次性预览的临时目录随进程清理，无需启动延迟落盘线程。
            if os.environ.get("DRIFOX_EPHEMERAL_THEME_CACHE") == "1":
                return
            ThemeManager._yaml_agg_dirty.add(sig)
            if ThemeManager._yaml_agg_timer is None:
                timer = threading.Timer(0.5, ThemeManager._flush_yaml_agg)
                timer.daemon = True
                ThemeManager._yaml_agg_timer = timer
                timer.start()

    @staticmethod
    def _flush_yaml_agg() -> None:
        """把 dirty 条目合并写聚合文件（临时文件 + os.replace 原子替换）；失败静默。"""
        with ThemeManager._yaml_agg_lock:
            dirty = set(ThemeManager._yaml_agg_dirty)
            ThemeManager._yaml_agg_dirty.clear()
            if ThemeManager._yaml_agg_timer is not None:
                ThemeManager._yaml_agg_timer.cancel()
                ThemeManager._yaml_agg_timer = None
            if not dirty:
                return
            snapshot = dict(ThemeManager._yaml_agg_cache or {})
        try:
            p = ThemeManager._yaml_agg_path()
            p.parent.mkdir(parents=True, exist_ok=True)
            tmp = p.with_suffix(".tmp")
            with open(tmp, "wb") as f:
                pickle.dump({"version": 1, "entries": snapshot}, f, protocol=pickle.HIGHEST_PROTOCOL)
            os.replace(tmp, p)
        except Exception:
            pass  # 缓存写失败静默（不占启动路径、不崩溃）

    def _load_yaml(self, yaml_path: Path, theme_dir: Optional[Path], is_builtin: bool, *, stamp=None, target=None):
        """加载单个主题 YAML（带 mtime 缓存，同文件未变化不重复解析）"""
        try:
            st = stamp if stamp is not None else yaml_path.stat()
            parsed = self._parse_yaml_cached(str(yaml_path), st.st_mtime_ns, st.st_size)
            if not parsed or not parsed.get("id"):
                return
            # 浅拷贝：下方写入 _path/_dir/_is_builtin/_source 元信息及
            # _themes 存储均基于拷贝，缓存只保留纯净的 YAML 解析结果
            data = dict(parsed)

            theme_id = data["id"]

            # 用户主题优先级高：如果已是用户主题，跳过内置覆盖
            themes = self._themes if target is None else target
            if theme_id in themes:
                existing = themes[theme_id]
                # builtin=False 表示用户主题，允许覆盖
                # builtin=True 但已有用户主题，跳过
                if is_builtin and not existing.get("_is_builtin"):
                    return  # 用户主题优先，不覆盖

            data["_path"] = str(yaml_path)
            data["_dir"] = str(theme_dir) if theme_dir else ""
            data["_is_builtin"] = is_builtin
            data["_source"] = str(yaml_path.parent)
            themes[theme_id] = data
            logger.debug(f"[ThemeManager] 加载主题: {theme_id} <- {yaml_path}")

        except Exception as e:
            logger.warning(f"[ThemeManager] 加载主题失败 {yaml_path}: {e}")

    # ── 查询接口 ──────────────────────────────────────────

    def list_themes(self) -> Dict[str, str]:
        """列出所有可用主题 {id: name}"""
        self._ensure_loaded()
        return {tid: data.get("name", tid) for tid, data in self._themes.items()}

    def get_theme(self, theme_id: str) -> Optional[dict]:
        """获取指定主题数据"""
        self._ensure_loaded()
        return self._themes.get(theme_id)


    def get_theme_window(self, theme_id: str) -> dict:
        """获取窗口背景配置"""
        self._ensure_loaded()
        theme = self._themes.get(theme_id) or {}
        return theme.get("window", {})


    def get_theme_backgrounds(self, theme_id: str) -> dict:
        """获取主题的多区域背景配置（新字段，统一 5 个区域）

        新 schema（yaml 的 `backgrounds:` 块）：
          - window      : 整个 TabManagerWindow 最底层（颜色或图片）
          - sidebar     : 左侧 Tab 面板（独立背景）
          - chat_area   : 右侧 _chat_frame 纯色底（向下兼容旧主题；aurora 类新主题
                          直接全部配置在 scene 即可，chat_area 可省略）
          - scene       : 右侧 _chat_frame 图片/场景化背景（撑满整个右侧圆角矩形，
                          含 replace_tab_bar / 对话区 / 输入框 / LEFT/RIGHT/BOTTOM
                          停靠区 / UI 插件槽位等所有 _chat_frame 内的内容）
                          可嵌套 foreground 子对象放全画布前景层（壁纸拆出的人物等）：
                          {image, opacity, enabled}，与 image 同矩形同拉伸，逐像素对齐
          - decorations : 装饰件数组（多张 PNG，按 anchor 摆放；anchor 坐标系以
                          OpenAIChatToolWindow 为基准，定位在对话区/输入框附近）
          - overlay     : 动态光影视频覆盖层（循环视频帧压暗混合，scene 之上、
                          UI 之下；字段 video/target/opacity/brightness_boost/
                          position/enabled）
          - music       : 主题背景音乐播放列表（字段 tracks/volume/loop/
                          fade_ms/enabled）

        旧字段兼容（避免破坏现有 17 套内置主题）：
          - background.window_bg → backgrounds.window
          - background.chat_list → backgrounds.window（历史行为：作为 TabManagerWindow 全屏背景）
            注：旧字段命名"chat_list"在历史实现里实际作用于 TabManagerWindow 全屏背景，
            保持向后兼容不破坏现有主题外观。新主题应直接使用 `backgrounds.window`。

        每个区域的标准字段：{color, image, opacity, blur, dim, enabled}。
        返回结构：
          {
            "window": dict | None,
            "sidebar": dict | None,
            "chat_area": dict | None,
            "scene": dict | None,
            "decorations": list[dict],
            "overlay": dict | None,
            "music": dict | None,
          }
        """
        self._ensure_loaded()
        theme = self._themes.get(theme_id) or {}

        new_bg = theme.get("backgrounds") or {}
        legacy_bg = theme.get("background") or {}

        def _normalize_animation(d) -> Optional[dict]:
            """动画背景归一化（backgrounds.<region>.animation）

            动画素材为动画 WebP（也兼容 GIF），由 Qt 内置解码器逐帧读取，
            不依赖系统媒体栈。字段：
              - src      : str  主题目录相对路径或绝对路径
              - canvas   : shared | independent（默认 independent）
                           shared = 多区域共用同一张动画，各区域取自己的矩形，
                           接缝连续且只解码一次
              - fps      : int  1~15（上限 clamp，防止主题写出高帧率吃满 CPU）
              - blend    : normal | overlay（overlay=黑底+alpha 压暗，光影遮罩）
              - fit      : cover | contain | tile
              - position : cover 裁切对齐 top/center/bottom
              - opacity  : float 0.0~1.0
              - enabled  : bool
            """
            if not isinstance(d, dict):
                return None
            src = d.get("src")
            if not src:
                return None

            def _f(v, default, lo, hi):
                try:
                    return max(lo, min(hi, float(v)))
                except (TypeError, ValueError):
                    return default

            fps = int(_f(d.get("fps", 12), 12, 1, _ANIM_FPS_CAP))
            blend = str(d.get("blend") or "normal").lower()
            if blend not in ("normal", "overlay"):
                blend = "normal"
            fit = str(d.get("fit") or "cover").lower()
            if fit not in ("cover", "contain", "tile"):
                fit = "cover"
            position = str(d.get("position") or "center").lower()
            if position not in ("top", "center", "bottom"):
                position = "center"
            return {
                "src": str(src),
                "canvas": "shared" if str(d.get("canvas") or "").lower() == "shared" else "independent",
                "fps": fps,
                "blend": blend,
                "fit": fit,
                "position": position,
                "opacity": _f(d.get("opacity", 1.0), 1.0, 0.0, 1.0),
                "enabled": bool(d.get("enabled", True)),
            }

        def _normalize(d: Optional[dict]) -> Optional[dict]:
            """统一区域字段：补默认值 + 兼容旧字段"""
            if not d:
                return None
            return {
                "color": d.get("color"),
                "image": d.get("image"),
                "opacity": d.get("opacity", 1.0),
                "blur": d.get("blur", 0),
                "dim": d.get("dim"),
                "enabled": d.get("enabled", True),
                "animation": _normalize_animation(d.get("animation")),
                # overlay 区块专用：视频路径、亮度补偿色与挂载区域，其余区块恒 None
                "video": d.get("video"),
                "brightness_boost": d.get("brightness_boost"),
                "position": d.get("position"),
                "target": d.get("target"),
            }

        def _normalize_music(d: Optional[dict]) -> Optional[dict]:
            """music 区块字段集与区域背景不同，单独归一（不套 _normalize）"""
            if not d:
                return None
            tracks = d.get("tracks") or []
            if isinstance(tracks, str):
                tracks = [tracks]
            return {
                "tracks": [str(t) for t in tracks],
                "volume": float(d.get("volume", 0.6)),
                "loop": bool(d.get("loop", True)),
                "fade_ms": int(d.get("fade_ms", 300)),
                "enabled": d.get("enabled", True),
            }

        def _normalize_scene(d: Optional[dict]) -> Optional[dict]:
            """scene 专用归一化：在通用区域字段之外保留 foreground 子对象

            foreground 是壁纸拆出的全画布前景图层（如人物），字段集与 image/
            opacity 相同。它是嵌套 dict，不能被 _normalize 的白名单拍平。
            """
            normalized = _normalize(d)
            if normalized is None:
                return None
            fg = d.get("foreground")
            if isinstance(fg, dict):
                normalized["foreground"] = {
                    "image": fg.get("image"),
                    "opacity": fg.get("opacity", 1.0),
                    "enabled": fg.get("enabled", True),
                }
            else:
                normalized["foreground"] = None
            return normalized

        # scene 与 chat 是同一块（右侧整个 _chat_frame）：chat 为新区块名，
        # 与 scene 同时存在时逐字段覆盖，便于新主题只用 chat。
        scene_cfg = dict(new_bg.get("scene") or {})
        chat_cfg = new_bg.get("chat")
        if isinstance(chat_cfg, dict):
            scene_cfg.update(chat_cfg)
        scene_normalized = _normalize_scene(scene_cfg)

        return {
            "window": (
                _normalize(new_bg.get("window"))
                or _normalize(legacy_bg.get("window_bg"))
                or _normalize(legacy_bg.get("chat_list"))  # 历史 chat_list 也作 window（保持向后兼容）
            ),
            "sidebar": _normalize(new_bg.get("sidebar")),
            "chat_area": _normalize(new_bg.get("chat_area")),
            "scene": scene_normalized,
            "chat": scene_normalized,  # 新区块名，与 scene 同一对象
            "decorations": new_bg.get("decorations") or [],
            "overlay": _normalize(new_bg.get("overlay")),
            "music": _normalize_music(new_bg.get("music")),
        }

    def get_theme_dir(self, theme_id: str) -> Optional[Path]:
        """获取主题资源目录（主题文件夹路径）"""
        self._ensure_loaded()
        theme = self._themes.get(theme_id)
        if not theme:
            return None
        dir_path = theme.get("_dir", "")
        return Path(dir_path) if dir_path else None

    def get_theme_resource(self, theme_id: str, filename: str) -> Optional[Path]:
        """获取主题资源文件路径（如背景图片）"""
        self._ensure_loaded()
        theme_dir = self.get_theme_dir(theme_id)
        if not theme_dir:
            return None
        resource_path = theme_dir / filename
        return resource_path if resource_path.exists() else None

    # ── 浅色/深色模式检测 ──────────────────────────────

    # 缓存：上次检测的 theme_id 和结果
    _cached_light_check: tuple = (None, None)

    def is_light_theme(self, theme_id: str = None) -> bool:
        """判断指定主题（或当前主题）是否为浅色模式。

        优先级：
        1. 主题 YAML 显式声明 `mode: light` → True
        2. 主题 YAML 显式声明 `mode: dark` → False
        3. 自动检测：text_primary 的亮度 > 128 → 浅色模式

        结果会被缓存（按 theme_id），主题切换时自动失效。
        """
        if theme_id is None:
            theme_id = self.get_current_theme_id()

        # 缓存命中
        if self._cached_light_check[0] == theme_id:
            return self._cached_light_check[1]

        theme = self.get_theme(theme_id) or {}

        # 1. 显式声明
        mode = theme.get("mode")
        if mode == "light":
            self._cached_light_check = (theme_id, True)
            return True
        if mode == "dark":
            self._cached_light_check = (theme_id, False)
            return False

        # 2. 自动检测：text_primary 亮度
        colors = theme.get("colors", {})
        text_primary = colors.get("text_primary", "#ffffff")

        m = re.match(r"rgba?\((\d+),\s*(\d+),\s*(\d+)", text_primary)
        if m:
            r, g, b = int(m.group(1)), int(m.group(2)), int(m.group(3))
        else:
            # hex 格式
            text_primary_hex = text_primary.lstrip("#")
            if len(text_primary_hex) == 6:
                r = int(text_primary_hex[0:2], 16)
                g = int(text_primary_hex[2:4], 16)
                b = int(text_primary_hex[4:6], 16)
            else:
                # fallback
                r, g, b = 255, 255, 255

        # 相对亮度公式 (感知亮度)
        luminance = 0.299 * r + 0.587 * g + 0.114 * b
        result = luminance < 128  # 暗文字 = 浅色模式
        self._cached_light_check = (theme_id, result)
        return result


    # ── 当前主题 ──────────────────────────────────────────

    def get_current_theme_id(self) -> str:
        """获取当前选中的主题 ID"""
        try:
            from ..dependencies import base_settings

            return base_settings().ui_theme_style.value
        except Exception:
            return "midnight"

    def get_current_theme(self) -> dict:
        """获取当前主题的完整数据"""
        theme_id = self.get_current_theme_id()
        return self.get_theme(theme_id) or {}

    def get_current_colors(self) -> dict:
        """优先当前主题，重载间隙依次尝试默认主题、其他已加载主题和 Qt 初始配色。"""
        colors = self.get_current_theme().get("colors")
        if isinstance(colors, dict) and colors:
            return _card_palette(colors)
        try:
            from ..dependencies import base_configuration, base_settings

            light = bool(base_settings().ui_light_mode.value)
            fallback_id = base_configuration.DEFAULT_LIGHT_THEME if light else base_configuration.DEFAULT_DARK_THEME
        except Exception:
            fallback_id = None
        if fallback_id:
            colors = (self.get_theme(fallback_id) or {}).get("colors")
            if isinstance(colors, dict) and colors:
                return _card_palette(colors)
        for theme in self._themes.values():
            colors = theme.get("colors")
            if isinstance(colors, dict) and colors:
                return _card_palette(colors)
        return _card_palette({})

    # ── 主题管理 ──────────────────────────────────────────

    _reload_callbacks: list = []

    def on_reload(self, callback):
        """注册主题重载完成后的回调（用于 UI 自动刷新等）"""
        if callback not in self._reload_callbacks:
            self._reload_callbacks.append(callback)


    # ── 统一刷新目标注册 ──────────────────────────────────
    # 使用弱引用防止阻止垃圾回收
    _refresh_targets: list = []

    def register_refresh_target(self, widget) -> None:
        """注册需要接收主题刷新的 widget（自动去重）

        Args:
            widget: 实现了 refresh_theme() 方法的 QWidget 实例
        """
        ref = weakref.ref(widget)
        # 去重
        for existing in self._refresh_targets:
            if existing() is widget:
                return
        self._refresh_targets.append(ref)

    def unregister_refresh_target(self, widget) -> None:
        """取消注册 widget"""
        self._refresh_targets = [ref for ref in self._refresh_targets if ref() is not widget]

    def on_theme_changed(self):
        """主题切换后调用：清除浅色检测缓存。

        图标适配由 _ThemeIconEngine 自动处理（QIconEngine.key 随主题变化），
        无需手动清图标缓存。

        另：推进一次外观纪元（``ThemeRefreshCoordinator.bump_appearance_epoch``）。
        这是"一次外观变更 = 一个纪元"的唯一定义点——batched 路径每次主题/字体/
        字号变更都无条件调本方法一次，插件页据此判定自己是否落后（隐藏期只置脏，
        显示时 ``ensure_theme_fresh`` 补刷）。放这里而不是 ``begin_refresh_cycle``：
        后者每窗口进一次，会在一轮内推进 N 次，先把可见页刷新再判它落后。
        """
        self._cached_light_check = (None, None)
        try:
            from .theme_refresh import ThemeRefreshCoordinator

            ThemeRefreshCoordinator.bump_appearance_epoch()
        except Exception:
            pass
        # 🐛 推进 ThemeRefreshCoordinator 版本号：使消息卡正文 CSS 变量注入
        # 的幂等短路失效。此前 should_skip / on_theme_changed 从未被调用，
        # 版本号恒为 0，导致 CodeWebViewer.refresh_theme 只在首次切换注入一次
        # CSS 变量，之后所有主题切换正文/思考块颜色不刷新。
        try:
            from .theme_refresh import ThemeRefreshCoordinator

            ThemeRefreshCoordinator.should_skip(self.get_current_theme_id())
        except Exception:
            pass
        # Phase E：发布主题切换事件（供插件订阅刷新自定义 UI）
        try:
            from ..dependencies import base_events, event_bus

            theme_id = self.get_current_theme_id()
            theme_obj = self.get_current_theme() or {}
            is_dark = not self.is_light_theme(theme_id)
            event_bus().publish(
                base_events.EV_THEME_CHANGED,
                theme_id=theme_id,
                theme_name=theme_obj.get("name", theme_id) if isinstance(theme_obj, dict) else theme_id,
                is_dark=is_dark,
            )
        except Exception:
            pass

    def dispatch_refresh(self) -> None:
        """向所有已注册的 widget 分发 refresh_theme() 调用

        由 reload() 或外部触发（配置变更）调用。
        已失效的弱引用会被自动清理。

        🛡️ 可见性过滤（T2-R7）：tab 内非 active 页窗口不执行全量 refresh_theme
        （N 窗 × M 卡 findChildren + runJavaScript 成本），仅标记
        _theme_needs_refresh 待刷；切回可见时由窗口自身补刷链路
        （main_widget._on_tab_selected 检查 _theme_needs_refresh 后调用
        _apply_runtime_ui_settings，见 main_widget.py:8064-8077 同机制）自动
        补刷，不丢主题更新。可见窗口行为与原先完全一致（立即 refresh_theme）；
        无补刷链路的 target 保守不跳过（全量刷新），避免主题更新永久丢失。
        """
        from .design_tokens import Colors

        Colors.refresh()

        # 🐛 先同步全局主题再分发（与 main_widget
        # _execute_batched_theme_refresh 全局段同款：清缓存 → setTheme → EV）。
        # 此前 setTheme 只存在于 OpenAIChatToolWindow._apply_runtime_ui_settings
        # 的 is_color 块内，而本方法按注册顺序分发 target：TabPanel /
        # TabManagerWindow / WorkbenchPanel 排在 main_widget 之前，刷新时全局
        # 主题还是旧值，其中的 AppIcon 按旧主题渲染后无人补刷 → 侧栏弹窗
        # 兜底切换后侧栏/标题区 icon 反色。
        # 清缓存必须在 setTheme 之前：reload() 热改主题 mode 时 theme_id 未变，
        # is_light_theme() 会命中旧缓存。
        self._cached_light_check = (None, None)
        try:
            from ..qt.config import Theme, setTheme

            setTheme(Theme.LIGHT if self.is_light_theme() else Theme.DARK)
        except Exception:
            pass

        self.on_theme_changed()

        self.refresh_registered_targets()

    def refresh_registered_targets(self, *, exclude=()) -> None:
        """刷新本轮尚未处理的登记目标，保留回调期间的注册与注销。"""
        from .theme_refresh import ThemeRefreshCoordinator

        excluded = {id(widget) for widget in exclude}
        self._refresh_targets = [ref for ref in self._refresh_targets if ref() is not None]
        for ref in tuple(self._refresh_targets):
            widget = ref()
            if widget is None or id(widget) in excluded:
                continue
            # 🛡️ 可见性过滤：仅跳过"tab 内非 active 页"窗口——自身隐藏 + 顶层
            # 窗口可见 + 有 _theme_needs_refresh 补刷链路（main_widget 系窗口），
            # 标记待刷；切回 tab 时由 _on_tab_selected 检查标志后调
            # _apply_runtime_ui_settings（见 main_widget.py:8064-8077 同机制）
            # 自动补刷，不丢主题更新。
            #
            # 边界对齐（devil-advocate 审查确认）：
            # - 不用朴素 isVisible——TabManager 整体隐藏（最小化到托盘）时子窗口
            #   isVisible 全为 False，朴素跳过无补刷链路导致主题不更新；故要求
            #   顶层可见才跳过，与 _execute_batched_theme_refresh 的 _tab_active_win
            #   语义对齐（顶层不可见时仍全量刷新）。
            # - 无 _theme_needs_refresh 属性的 target 保守不跳过
            #   ——避免隐藏期间主题更新永久丢失（无补刷链路时跳过=不可恢复）。
            try:
                if (
                    hasattr(widget, "isVisible")
                    and not widget.isVisible()
                    and hasattr(widget, "_theme_needs_refresh")
                ):
                    top_visible = False
                    try:
                        top = widget.window()
                        top_visible = bool(top.isVisible()) if hasattr(top, "isVisible") else False
                    except Exception:
                        top_visible = False
                    if top_visible:
                        widget._theme_needs_refresh_scope = ThemeRefreshCoordinator.pending_window_scope(widget, "theme")
                        widget._theme_needs_refresh = True
                        logger.debug("[ThemeManager] dispatch_refresh: hidden tab target marked _theme_needs_refresh")
                        continue
            except Exception:
                pass  # isVisible 异常（如已销毁的 C++ 对象）→ 按可见处理走原刷新路径
            try:
                if hasattr(widget, "refresh_theme"):
                    widget.refresh_theme()
                    # 刷新后清除待刷标志（与 batched 路径 main_widget.py:8148 对齐，
                    # 避免残留 True 导致下次切回重复全量刷新）
                    if hasattr(widget, "_theme_needs_refresh"):
                        try:
                            widget._theme_needs_refresh = False
                        except Exception:
                            pass
            except Exception as e:
                logger.warning(f"[ThemeManager] dispatch_refresh error: {e}")

    def reload(self, force: bool = False):
        """重新加载所有主题（修改文件后调用）

        比对当前活动主题在重载前后是否变化，只有当前主题确实被修改/删除
        时才触发 UI 全量刷新（dispatch_refresh），避免热重载无关主题时
        不必要地重绘整个界面。

        🚀 P5c：mtime 指纹缓存——重扫 4 来源（内置/插件直扫/PluginManager/
        用户主题）前先计算目录指纹（主题文件路径+mtime_ns 哈希），与上次
        重载结果比对：
        - 指纹未变（云同步等场景触发 reload，但主题文件未被改动）
          → 直接短路返回，复用已有 _themes，跳过重扫与 UI 全量刷新
          （reload 100-300ms → ~1ms）
        - 指纹变化（主题文件新增/修改/删除）→ 正常重扫 + 刷新
        - force=True（手动切主题等需要强制重扫的场景）→ 绕过指纹缓存

        边界：mtime_ns 纳秒级校验，主题文件真实变化必然引起指纹变化；
        首次加载（_themes 为空）不短路，保证数据就绪。
        """
        # 指纹未变化且已有主题数据 → 直接复用，跳过重扫与 UI 刷新
        catalog = self._read_catalog(self._theme_source_dirs(), force=force or not self._themes)
        if catalog.themes is None:
            self._apply_catalog(catalog)
            logger.debug("[ThemeManager] reload: 主题指纹未变化，跳过重扫与 UI 刷新")
            return

        # 重载前：保存当前主题的快照，用于后续比对
        old_id = self.get_current_theme_id()
        old_data = self._themes.get(old_id) if self._themes_loaded else catalog.themes.get(old_id)

        self._apply_catalog(catalog)
        # 清除浅色检测缓存
        self._cached_light_check = (None, None)

        # 重载后：获取新数据，判断当前主题是否真实变化
        new_data = self.get_theme(old_id)
        if new_data != old_data:
            # 当前主题被修改/删除 → 全量刷新 UI
            # ⚠️ 同 id 内容变化必须显式推进 ThemeRefreshCoordinator 版本：
            # dispatch_refresh → on_theme_changed → should_skip(theme_id) 因
            # id 未变幂等短路、版本号不推进 → 消息卡 CodeWebViewer.refresh_theme
            # 同版本直接 return（实例级 _cached_streaming_html 不失效、
            # _needs_full_render 不置位），且 T16 lru 按版本分桶命中旧主题 HTML
            # → 卡片 HTML 正文/代码高亮不跟随刷新。QSS 部分不走版本号会正常
            # 刷新，形成"框架刷了、内容没刷"的错位观感。
            from .theme_refresh import ThemeRefreshCoordinator

            ThemeRefreshCoordinator.on_theme_changed(old_id)
            self.dispatch_refresh()

        # 兼容旧回调（用于设置面板更新主题下拉列表等，无论当前主题是否变化都需要）
        for cb in self._reload_callbacks:
            try:
                cb()
            except Exception as e:
                logger.warning(f"[ThemeManager] reload callback error: {e}")

    def _theme_source_dirs(self) -> list:
        """宿主负责插件优先级，用户独立主题最后覆盖。"""
        from ..dependencies import base_paths, ui_sources

        return list(dict.fromkeys([*ui_sources.theme_paths(), base_paths.get_app_data_dir() / "themes"]))

    def _scan_themes(self, theme_dirs, *, force: bool) -> tuple[str, list, tuple, float]:
        """目录指纹和加载列表来自同一轮枚举，避免在 Qt 线程反复扫描插件目录。"""

        # ── 快路径：根目录 mtime 预检 ──
        root_sig_parts = []
        for base in theme_dirs:
            try:
                st = base.stat()
                root_sig_parts.append((str(base), st.st_mtime_ns))
            except OSError:
                root_sig_parts.append((str(base), None))
        root_sig = tuple(root_sig_parts)

        now = time.monotonic()
        if (
            not force
            and self._themes_fingerprint is not None
            and root_sig == self._fingerprint_root_sig
            and now - self._fingerprint_full_checked_at < _FINGERPRINT_FULL_WINDOW_S
        ):
            return self._themes_fingerprint, [], root_sig, self._fingerprint_full_checked_at

        # 与原加载器按 Path 排序的优先级一致，包括 Windows 上的大小写规则。
        files = []
        h = hashlib.md5()
        for base in theme_dirs:
            try:
                with os.scandir(base) as scan:
                    entries = sorted(scan, key=lambda e: Path(e.name))
            except OSError:
                continue
            for entry in entries:
                try:
                    if entry.is_dir():
                        # 目录内只装载同名 .yaml，保留原指纹对 .yml 的监听。
                        for suffix in (".yaml", ".yml"):
                            path = os.path.join(entry.path, entry.name + suffix)
                            try:
                                st = os.stat(path)
                            except OSError:
                                continue
                            h.update(f"{path}:{st.st_mtime_ns}:{st.st_size}".encode("utf-8"))
                            if suffix == ".yaml":
                                files.append((base, Path(path), Path(entry.path), st))
                            break
                    elif entry.name.endswith((".yaml", ".yml")):
                        st = entry.stat()
                        h.update(f"{entry.path}:{st.st_mtime_ns}:{st.st_size}".encode("utf-8"))
                        files.append((base, Path(entry.path), None, st))
                except OSError:
                    continue  # 文件被并发删除等竞态 → 跳过，重扫兜底

        return h.hexdigest(), files, root_sig, now


# 全局单例
theme_manager = ThemeManager()


def is_light_theme() -> bool:
    """返回当前主题的明暗模式。"""
    return theme_manager.is_light_theme()

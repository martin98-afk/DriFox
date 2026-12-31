# -*- coding: utf-8 -*-
"""「打开方式」候选枚举 — 列出系统里可以为某个文件打开的应用程序

Windows 走注册表（与资源管理器「打开方式」菜单同源）：
- ``HKCU\\...\\FileExts\\.ext\\UserChoice``      当前默认程序
- ``HKCU\\...\\FileExts\\.ext\\OpenWithList``   最近用过的程序（MRUList 定序）
- ``...\\FileExts\\.ext\\OpenWithProgids`` /
  ``HKCR\\.ext\\OpenWithProgids``               其他推荐程序
每个 progid / exe 名再回查 ``Applications\\<exe>`` 拿命令行与友好名。

非 Windows 平台返回空列表，调用方退化为「系统默认程序 + 显示文件位置」。
"""

import os
import subprocess
import sys
from typing import Dict, List, NamedTuple, Optional, Tuple

DEFAULT_SUFFIX = "（默认）"

# ── 数据结构 ──────────────────────────────────────────────


class Opener(NamedTuple):
    """一个可用的外部程序"""

    label: str  # 展示名（如 "PyCharm 2025.1.1.1"）
    exe: str  # 可执行文件路径（用于取图标）
    command: str = ""  # 注册表命令行模板（含 %1 之类的占位符）
    is_default: bool = False


# 进程内缓存：按扩展名 / 可执行文件缓存，避免每次点菜单都读注册表
_OPENER_CACHE: Dict[str, List[Opener]] = {}
_ICON_CACHE: Dict[str, object] = {}
_LABEL_CACHE: Dict[str, str] = {}


# ── 注册表读取（Windows） ─────────────────────────────────


def _reg_read(root: int, path: str, name: str = "") -> str:
    import winreg

    try:
        with winreg.OpenKey(root, path, 0, winreg.KEY_READ) as key:
            value, _type = winreg.QueryValueEx(key, name)
            return str(value or "")
    except OSError:
        return ""


def _reg_names(root: int, path: str) -> List[str]:
    """列出键下的值名（不含默认值）"""
    import winreg

    names: List[str] = []
    try:
        with winreg.OpenKey(root, path, 0, winreg.KEY_READ) as key:
            index = 0
            while True:
                try:
                    name, _value, _type = winreg.EnumValue(key, index)
                except OSError:
                    break
                if name:
                    names.append(name)
                index += 1
    except OSError:
        pass
    return names


def _reg_subkeys(root: int, path: str) -> List[str]:
    """列出键下的子键名（shell 动词都是子键，``_reg_names`` 只返回值名）"""
    import winreg

    names: List[str] = []
    try:
        with winreg.OpenKey(root, path, 0, winreg.KEY_READ) as key:
            index = 0
            while True:
                try:
                    names.append(winreg.EnumKey(key, index))
                except OSError:
                    break
                index += 1
    except OSError:
        pass
    return names

def _file_exts_key(ext: str) -> str:
    return rf"Software\Microsoft\Windows\CurrentVersion\Explorer\FileExts\{ext}"


def _default_progid(ext: str) -> str:
    import winreg

    return _reg_read(winreg.HKEY_CURRENT_USER, _file_exts_key(ext) + r"\UserChoice", "ProgId")


def _open_with_exes(ext: str) -> List[str]:
    """``OpenWithList`` 里的程序名，按 MRUList 排序（最近用过的在前）"""
    import winreg

    path = _file_exts_key(ext) + r"\OpenWithList"
    values = {}
    for name in _reg_names(winreg.HKEY_CURRENT_USER, path):
        if name.lower() == "mrulist":
            continue
        exe_name = _reg_read(winreg.HKEY_CURRENT_USER, path, name)
        if exe_name:
            values[name] = os.path.basename(exe_name)
    if not values:
        return []
    mru = _reg_read(winreg.HKEY_CURRENT_USER, path, "MRUList")
    ordered = [values[ch] for ch in mru if ch in values]
    for name, exe_name in values.items():  # MRUList 缺项时补在后面
        if exe_name not in ordered:
            ordered.append(exe_name)
    return ordered


def _open_with_progids(ext: str) -> List[str]:
    """``OpenWithProgids`` 里的 progid（HKCU 优先于 HKCR）"""
    import winreg

    result: List[str] = []
    for root, path in (
        (winreg.HKEY_CURRENT_USER, _file_exts_key(ext) + r"\OpenWithProgids"),
        (winreg.HKEY_CLASSES_ROOT, ext + r"\OpenWithProgids"),
    ):
        for name in _reg_names(root, path):
            if name and name not in result:
                result.append(name)
    return result


# ── 命令行 / 友好名解析 ───────────────────────────────────


def _exe_from_command(command: str) -> str:
    """命令行首段即程序路径（支持带引号与裸路径）"""
    command = (command or "").strip()
    if not command:
        return ""
    if command.startswith('"'):
        end = command.find('"', 1)
        return command[1:end] if end > 1 else ""
    return command.split(" ", 1)[0]


def _resolve_exe(exe: str, name_hint: str = "") -> str:
    """把裸 exe 名解析成完整路径：存在即用，否则查 App Paths"""
    import winreg

    candidates = [exe, name_hint]
    for candidate in candidates:
        if candidate and os.path.isabs(candidate) and os.path.exists(candidate):
            return candidate
    for candidate in candidates:
        base = os.path.basename(candidate or "")
        if not base:
            continue
        for root in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
            path = _reg_read(
                root, rf"Software\Microsoft\Windows\CurrentVersion\App Paths\{base}"
            )
            if path:
                return path.strip('"')
    return exe


def _app_default_label(exe_name: str) -> str:
    """``Applications\\<exe>`` 默认值有时就是资源管理器里显示的程序名"""
    import winreg

    for path in (exe_name, exe_name + r"\shell\open"):
        label = _reg_read(winreg.HKEY_CLASSES_ROOT, rf"Applications\{path}").strip()
        if label:
            return label
    return ""


def _mui_label(exe: str) -> str:
    """MuiCache 里存着资源管理器实际显示的程序名（常带版本号，如 "PyCharm 2025.1.1.1"）"""
    import winreg

    cache = r"Software\Classes\Local Settings\Software\Microsoft\Windows\Shell\MuiCache"
    return _reg_read(winreg.HKEY_CURRENT_USER, cache, os.path.abspath(exe) + ".FriendlyAppName").strip()


def _file_description(exe: str) -> str:
    """读 exe 版本资源里的 FileDescription（没有 MuiCache 条目时的主力来源）"""
    if os.name != "nt" or not exe or not os.path.exists(exe):
        return ""
    try:
        import ctypes
        from ctypes import wintypes

        version = ctypes.windll.version
        size = version.GetFileVersionInfoSizeW(ctypes.c_wchar_p(exe), None)
        if not size:
            return ""
        buffer = ctypes.create_string_buffer(size)
        if not version.GetFileVersionInfoW(ctypes.c_wchar_p(exe), 0, size, buffer):
            return ""
        value = ctypes.c_void_p()
        length = wintypes.UINT()
        translations = []
        if (
            version.VerQueryValueW(
                buffer,
                ctypes.c_wchar_p("\\VarFileInfo\\Translation"),
                ctypes.byref(value),
                ctypes.byref(length),
            )
            and length.value >= 4
        ):
            raw = ctypes.string_at(value, length.value)
            for i in range(0, len(raw) - 3, 4):
                lang = int.from_bytes(raw[i : i + 2], "little")
                codepage = int.from_bytes(raw[i + 2 : i + 4], "little")
                translations.append((lang, codepage))
        if not translations:
            translations = [(0x0409, 0x04B0)]
        for lang, codepage in translations[:6]:
            query = f"\\StringFileInfo\\{lang:04x}{codepage:04x}\\FileDescription"
            ok = version.VerQueryValueW(
                buffer, ctypes.c_wchar_p(query), ctypes.byref(value), ctypes.byref(length)
            )
            if ok and length.value:
                text = ctypes.wstring_at(value, length.value).split("\x00")[0].strip()
                if text:
                    return text
    except Exception:
        return ""
    return ""


def label_for_exe(exe: str) -> str:
    """程序展示名：MuiCache → 版本资源 → Applications 默认值 → 文件名"""
    if not exe:
        return ""
    key = exe.lower()
    cached = _LABEL_CACHE.get(key)
    if cached is not None:
        return cached
    base = os.path.basename(exe)
    label = (_mui_label(exe) or _file_description(exe) or _app_default_label(base)).strip()
    if not label:
        label = os.path.splitext(base)[0]
        if label:
            label = label[0].upper() + label[1:]
    _LABEL_CACHE[key] = label
    return label


def _progid_command(progid: str) -> str:
    """progid → 命令行模板"""
    import winreg

    command = _reg_read(winreg.HKEY_CLASSES_ROOT, progid + r"\shell\open\command")
    if not command:
        command = _reg_read(
            winreg.HKEY_CLASSES_ROOT, rf"Applications\{progid}\shell\open\command"
        )
    return command


def _app_command(exe_name: str) -> str:
    """``Applications\\<exe>`` → 命令行模板"""
    import winreg

    return _reg_read(winreg.HKEY_CLASSES_ROOT, rf"Applications\{exe_name}\shell\open\command")


# ── 对外接口 ──────────────────────────────────────────────


def list_openers(path: str) -> List[Opener]:
    """列出能打开该文件的程序（默认程序在首位并带 ``is_default``）

    结果按「默认 → 最近使用 → 其他推荐」排序，同一程序只保留一次。
    """
    if os.name != "nt":
        # mac：扫 .app 的 Info.plist 声明（不碰 LaunchServices API）；
        # 默认程序从 launchservices.secure.plist 静态反查，查不到则菜单
        # 退化靠「用系统默认程序打开」兜底入口
        if sys.platform == "darwin":
            ext = os.path.splitext(path or "")[1].lower().lstrip(".")
            openers = _mac_file_openers(ext)
            default = _mac_default_opener(ext)
            if default is not None:
                real = os.path.realpath(default.exe)
                openers = [default] + [
                    o for o in openers if os.path.realpath(o.exe) != real
                ]
            return openers
        return []
    ext = os.path.splitext(path or "")[1].lower()
    if not ext:
        return []
    cached = _OPENER_CACHE.get(ext)
    if cached is not None:
        return list(cached)

    default_progid = _default_progid(ext)
    candidates: List[Tuple[str, str, bool]] = []  # (kind, value, is_default)

    if default_progid:
        candidates.append(("progid", default_progid, True))
    for exe_name in _open_with_exes(ext):
        candidates.append(("app", exe_name, False))
    for progid in _open_with_progids(ext):
        candidates.append(("progid", progid, False))

    openers: List[Opener] = []
    seen = set()
    for kind, value, is_default in candidates:
        try:
            command = _progid_command(value) if kind == "progid" else _app_command(value)
        except Exception:  # 注册表异常不影响其它候选
            continue
        if not command:
            continue
        exe = _resolve_exe(_exe_from_command(command), os.path.basename(value))
        label = label_for_exe(exe)
        key = (os.path.basename(exe) or label).lower()
        if not key or key in seen:
            continue
        seen.add(key)
        openers.append(
            Opener(label=label or key, exe=exe, command=command, is_default=is_default)
        )
    _OPENER_CACHE[ext] = list(openers)
    return openers


# ── 目录「打开方式」（资源管理器右键同源） ────────────────

def _explorer_exe() -> str:
    return os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "explorer.exe")

def _shell_verbs(key_path: str) -> List[Tuple[str, str]]:
    """枚举 ``<key_path>\\*`` 的 shell 动词 → [(显示名, 命令行)]

    显示名依次取 ``MUIVerb`` / 键默认值；``@dll,-id`` 形式的资源引用取不到
    本地化名（会把原始引用串直接显示出来），一律跳过。
    """
    import winreg

    verbs: List[Tuple[str, str]] = []
    for verb in _reg_subkeys(winreg.HKEY_CLASSES_ROOT, key_path):
        base = key_path + "\\" + verb
        label = (
            _reg_read(winreg.HKEY_CLASSES_ROOT, base, "MUIVerb")
            or _reg_read(winreg.HKEY_CLASSES_ROOT, base)
        ).strip()
        if not label or label.startswith("@"):
            continue
        command = _reg_read(winreg.HKEY_CLASSES_ROOT, base + r"\command") or _reg_read(
            winreg.HKEY_CLASSES_ROOT, base + r"\shell\open\command"
        )
        if command:
            verbs.append((label.replace("&", ""), command))
    return verbs

_FOLDER_OPENERS: Optional[List[Opener]] = None

def _explorer_opener() -> Opener:
    return Opener(
        label="文件资源管理器",
        exe=_explorer_exe(),
        command='"explorer.exe" "%1"',
        is_default=True,
    )

# ── macOS：目录候选（LaunchServices 声明的文件夹支持） ────

# 声明这些 UTI 的应用才能“打开文件夹”（Finder 右键的「用 xx 打开」同源）
_MAC_FOLDER_TYPES = ("public.folder", "public.directory")

def _mac_app_dirs() -> List[str]:
    return [
        "/Applications",
        "/Applications/Utilities",
        "/System/Applications",
        "/System/Applications/Utilities",
        os.path.join(os.path.expanduser("~"), "Applications"),
    ]

def _mac_bundle_label(bundle: str, info: dict) -> str:
    for key in ("CFBundleDisplayName", "CFBundleName"):
        value = str(info.get(key) or "").strip()
        if value:
            return value
    return os.path.splitext(os.path.basename(bundle))[0]

def _mac_folder_apps() -> List[Opener]:
    """扫描 .app 的 Info.plist，挑出声明支持文件夹的应用（IDE / 终端等）

    mac 没有注册表动词可枚举，权限信息在 bundle 的 ``CFBundleDocumentTypes``
    里；只认 ``public.folder`` / ``public.directory``，避免把只能开文件的
    应用也列进来。启动用 ``open -a <bundle> <path>``，复用通用命令行切分。
    """
    import plistlib

    found: List[Opener] = []
    seen = set()
    for folder in _mac_app_dirs():
        try:
            names = os.listdir(folder)
        except OSError:
            continue
        for name in names:
            if not name.endswith(".app"):
                continue
            bundle = os.path.join(folder, name)
            try:
                with open(os.path.join(bundle, "Contents", "Info.plist"), "rb") as fh:
                    info = plistlib.load(fh)
            except Exception:  # 损坏/无权限的 bundle 跳过，不影响其它候选
                continue
            if not isinstance(info, dict):
                continue
            types: List[str] = []
            for doc in info.get("CFBundleDocumentTypes") or []:
                if isinstance(doc, dict):
                    types.extend(doc.get("LSItemContentTypes") or [])
            if not any(t in types for t in _MAC_FOLDER_TYPES):
                continue
            real = os.path.realpath(bundle)
            if real in seen:
                continue
            seen.add(real)
            found.append(
                Opener(
                    label=_mac_bundle_label(bundle, info),
                    exe=bundle,
                    command=f'open -a "{bundle}" "%1"',
                )
            )
    found.sort(key=lambda o: o.label.lower())
    return found

# ── 文件候选（mac） ──────────────────────────────────────

# 常见扩展名 → 系统 UTI。mac 不碰 LaunchServices（同 QFileIconProvider 的
# 冻结风险），只能静态匹配 Info.plist 声明：``CFBundleTypeExtensions`` 直接
# 给扩展名；``LSItemContentTypes`` 是 UTI，经本表反查成扩展名。表外类型
# （专用软件的私有 UTI）匹配不到，属已知边界。
_MAC_EXT_UTI: Dict[str, Tuple[str, ...]] = {
    "txt": ("public.plain-text",),
    "text": ("public.plain-text",),
    "log": ("public.plain-text",),
    "md": ("net.daringfireball.markdown", "public.plain-text"),
    "markdown": ("net.daringfireball.markdown", "public.plain-text"),
    "csv": ("public.comma-separated-values-text", "public.plain-text"),
    "py": ("public.python-script", "public.plain-text"),
    "js": ("com.netscape.javascript-source", "public.plain-text"),
    "json": ("public.json", "public.plain-text"),
    "xml": ("public.xml", "public.plain-text"),
    "yml": ("public.plain-text",),
    "yaml": ("public.plain-text",),
    "html": ("public.html",),
    "htm": ("public.html",),
    "css": ("public.css", "public.plain-text"),
    "sh": ("public.shell-script", "public.plain-text"),
    "png": ("public.png",),
    "jpg": ("public.jpeg",),
    "jpeg": ("public.jpeg",),
    "gif": ("com.compuserve.gif",),
    "svg": ("public.svg-image",),
    "pdf": ("com.adobe.pdf",),
    "zip": ("public.zip-archive",),
    "mp3": ("public.mp3",),
    "wav": ("com.microsoft.waveform-audio",),
    "mp4": ("public.mpeg-4",),
    "mov": ("com.apple.quicktime-movie",),
    "docx": ("org.openxmlformats.wordprocessingml.document",),
    "xlsx": ("org.openxmlformats.spreadsheetml.sheet",),
    "pptx": ("org.openxmlformats.presentationml.presentation",),
}

# 一次扫描 /Applications 建立「应用 → 支持的扩展名全集」缓存，之后按扩展名过滤
_MAC_FILE_APPS_CACHE: Optional[List[Tuple[Opener, frozenset]]] = None
# 同一次扫描顺带记录 bundle id → bundle 路径，供 LaunchServices 默认程序反查
_MAC_BUNDLE_BY_ID: Dict[str, str] = {}

def _mac_supported_exts(info: dict) -> frozenset:
    """单个 .app 的 Info.plist 声明 → 它能处理的扩展名集合

    老式 ``CFBundleTypeExtensions`` 直接是扩展名列表（``*`` 跳过，否则
    全应用匹配一切文件）；新式 ``LSItemContentTypes`` 是 UTI，按表反查。
    """
    exts = set()
    utis = set()
    for doc in info.get("CFBundleDocumentTypes") or []:
        if not isinstance(doc, dict):
            continue
        for ext in doc.get("CFBundleTypeExtensions") or []:
            if isinstance(ext, str) and ext and ext != "*":
                exts.add(ext.lower())
        for uti in doc.get("LSItemContentTypes") or []:
            if isinstance(uti, str) and uti:
                utis.add(uti)
    for ext, mapped in _MAC_EXT_UTI.items():
        if utis.intersection(mapped):
            exts.add(ext)
    return frozenset(exts)

def _mac_file_apps() -> List[Tuple[Opener, frozenset]]:
    """扫描应用目录，返回 (候选模板, 支持的扩展名集合) 列表（进程内缓存一次）"""
    import plistlib

    global _MAC_FILE_APPS_CACHE
    if _MAC_FILE_APPS_CACHE is not None:
        return _MAC_FILE_APPS_CACHE
    found: List[Tuple[Opener, frozenset]] = []
    for folder in _mac_app_dirs():
        try:
            names = os.listdir(folder)
        except OSError:
            continue
        for name in names:
            if not name.endswith(".app"):
                continue
            bundle = os.path.join(folder, name)
            try:
                with open(os.path.join(bundle, "Contents", "Info.plist"), "rb") as fh:
                    info = plistlib.load(fh)
            except Exception:  # 损坏/无权限的 bundle 跳过
                continue
            if not isinstance(info, dict):
                continue
            bundle_id = str(info.get("CFBundleIdentifier") or "").strip()
            if bundle_id and bundle_id not in _MAC_BUNDLE_BY_ID:
                _MAC_BUNDLE_BY_ID[bundle_id] = os.path.realpath(bundle)
            exts = _mac_supported_exts(info)
            if not exts:
                continue
            found.append(
                (
                    Opener(
                        label=_mac_bundle_label(bundle, info),
                        exe=bundle,
                        command=f'open -a "{bundle}" "%1"',
                    ),
                    exts,
                )
            )
    found.sort(key=lambda pair: pair[0].label.lower())
    _MAC_FILE_APPS_CACHE = found
    return found

def _mac_file_openers(ext: str) -> List[Opener]:
    """按扩展名过滤出候选应用（缓存已建，过滤本身 O(apps)）"""
    if not ext:
        return []
    return [opener for opener, exts in _mac_file_apps() if ext in exts]

# ── mac 默认程序：静态解析 LaunchServices 配置 ─────────────

_LS_DEFAULT_CACHE: Dict[str, Optional[Opener]] = {}

def _mac_bundle_label_of(bundle: str) -> str:
    """读 bundle 的 Info.plist 取展示名（读不到回退目录名）"""
    import plistlib

    try:
        with open(os.path.join(bundle, "Contents", "Info.plist"), "rb") as fh:
            info = plistlib.load(fh)
        if isinstance(info, dict):
            label = _mac_bundle_label(bundle, info)
            if label:
                return label
    except Exception:
        pass
    return _mac_bundle_label(bundle, {})

def _mac_default_bundle(probe: str) -> str:
    """优先复用 Qt 已载入的原生框架，避免第一次查默认应用时初始化整套 PyObjC 元数据。"""
    try:
        import objc

        with objc.autorelease_pool():
            workspace = objc.lookUpClass("NSWorkspace").sharedWorkspace()
            item = objc.lookUpClass("NSURL").fileURLWithPath_(probe)
            url = workspace.URLForApplicationToOpenURL_(item)
            # 正常返回空值代表没有关联程序，避免未知后缀触发整套框架初始化。
            return str(url.path()) if url else ""
    except Exception:
        pass
    # 无 AppKit 的工具进程沿用 LaunchServices 入口。
    from CoreFoundation import CFURLCreateWithFileSystemPath, kCFURLPOSIXPathStyle
    from CoreServices import LaunchServices

    url, _err = LaunchServices.LSCopyDefaultApplicationURLForURL(
        CFURLCreateWithFileSystemPath(None, probe, kCFURLPOSIXPathStyle, False),
        LaunchServices.kLSRolesAll,
        None,
    )
    return str(url.path()) if url else ""


def _mac_default_via_ls(ext: str) -> Optional[Opener]:
    """用临时空文件按扩展名查询默认应用，不读取用户文件内容。"""
    try:
        import tempfile

        fd, probe = tempfile.mkstemp(suffix=f".{ext}", prefix="drifox_ls_probe_")
        os.close(fd)
        try:
            bundle = _mac_default_bundle(probe)
        finally:
            try:
                os.remove(probe)
            except OSError:
                pass
        if bundle and os.path.isdir(bundle):
            return Opener(
                label=_mac_bundle_label_of(bundle),
                exe=bundle,
                command='open "%1"',
                is_default=True,
            )
    except Exception:  # 无 pyobjc / API 异常 → 降级为无默认标记
        pass
    return None

def _mac_default_opener(ext: str) -> Optional[Opener]:
    """反查该扩展名的系统默认程序，两层来源，都查不到维持无默认标记

    第一层：静态读 ``launchservices.secure.plist`` 的 ``LSHandlers``（用户
    显式设置过的关联，零依赖）；同一扩展名多条记录时后写覆盖先写，取最后
    命中，bundle id 经应用扫描缓存反查路径。
    第二层：第一层没拿到 bundle 路径时走 ``_mac_default_via_ls``（LaunchServices
    API，需要 pyobjc）。
    """
    if ext in _LS_DEFAULT_CACHE:
        return _LS_DEFAULT_CACHE[ext]
    opener: Optional[Opener] = None
    plist_path = os.path.expanduser(
        "~/Library/Preferences/com.apple.LaunchServices/"
        "com.apple.launchservices.secure.plist"
    )
    try:
        import plistlib

        with open(plist_path, "rb") as fh:
            handlers = (plistlib.load(fh) or {}).get("LSHandlers") or []
        utis = set(_MAC_EXT_UTI.get(ext, ()))
        bundle_id = ""
        for handler in handlers:
            if not isinstance(handler, dict):
                continue
            role = handler.get("LSHandlerRoleAll") or handler.get("LSHandlerRoleViewer") or ""
            if not role:
                continue
            tag = str(handler.get("LSHandlerContentTag") or "").lower()
            if (
                handler.get("LSHandlerContentTagClass") == "public.filename-extension"
                and tag == ext
            ) or str(handler.get("LSHandlerContentType") or "") in utis:
                bundle_id = str(role)
        bundle = _MAC_BUNDLE_BY_ID.get(bundle_id, "") if bundle_id else ""
        if bundle:
            opener = Opener(
                label=_mac_bundle_label_of(bundle),
                exe=bundle,
                command='open "%1"',
                is_default=True,
            )
    except Exception:  # 配置缺失/损坏时交给第二层
        pass
    if opener is None:
        opener = _mac_default_via_ls(ext)
    _LS_DEFAULT_CACHE[ext] = opener
    return opener

def _mac_finder_opener() -> Opener:
    return Opener(
        label="访达",
        exe="/System/Library/CoreServices/Finder.app",
        command='open "%1"',
        is_default=True,
    )

def list_folder_openers(path: str = "") -> List[Opener]:
    """目录的「打开方式」候选（首项 = 系统文件管理器）

    - Windows：枚举 ``HKCR\\Directory\\shell`` 与 ``Directory\\Background\\shell``
      下注册的动词（与资源管理器右键菜单同源）
    - macOS：访达 + 扫描 ``/Applications`` 各 bundle 的 ``CFBundleDocumentTypes``
    - 其它平台：空列表（调用方退化为单一项）

    结果按进程缓存；按 exe / bundle 去重。
    """
    global _FOLDER_OPENERS
    if _FOLDER_OPENERS is not None:
        return list(_FOLDER_OPENERS)
    openers: List[Opener] = []
    if os.name == "nt":
        openers.append(_explorer_opener())
        seen = {"explorer.exe"}
        for key in (r"Directory\shell", r"Directory\Background\shell"):
            for label, command in _shell_verbs(key):
                exe = _resolve_exe(_exe_from_command(command))
                key_name = (os.path.basename(exe) or label).lower()
                if not key_name or key_name in seen:
                    continue
                seen.add(key_name)
                openers.append(Opener(label=label, exe=exe, command=command))
    elif sys.platform == "darwin":
        openers.append(_mac_finder_opener())
        openers.extend(_mac_folder_apps())
    _FOLDER_OPENERS = list(openers)
    return openers

def _split_command(command: str) -> List[str]:
    """按 Windows 引号规则切分命令行（只处理双引号，足够覆盖 open 命令）"""
    parts: List[str] = []
    buf: List[str] = []
    in_quotes = False
    for ch in command:
        if ch == '"':
            in_quotes = not in_quotes
        elif ch == " " and not in_quotes:
            if buf:
                parts.append("".join(buf))
                buf = []
        else:
            buf.append(ch)
    if buf:
        parts.append("".join(buf))
    return parts


def build_args(opener: Opener, path: str) -> List[str]:
    """把注册表命令行模板实例化成本次启动的参数表

    ★ 先切分再替换：模板里的 ``%1`` 通常自带引号（``"exe" "%1"``），
    先替换成带引号路径再切分会把含空格的路径拆成几个参数。
    """
    command = (opener.command or "").strip()
    if not command:
        return [opener.exe, path] if opener.exe else []
    placeholders = ("%1", "%l", "%L", "%*")
    args: List[str] = []
    replaced = False
    for part in _split_command(command):
        if any(ph in part for ph in placeholders):
            replaced = True
            for ph in placeholders:
                part = part.replace(ph, path)
        args.append(part)
    if not replaced:
        args.append(path)
    return args


def launch(opener: Opener, path: str) -> bool:
    """用指定程序打开文件；启动失败返回 ``False``（不抛）"""
    args = build_args(opener, path)
    if not args:
        return False
    try:
        kwargs = {}
        if os.name == "nt":
            # 不弹控制台窗口（启动 CLI 类程序时不闪黑框）
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        subprocess.Popen(args, cwd=os.path.dirname(path) or None, **kwargs)
        return True
    except Exception:
        return False


# ── 图标 ──────────────────────────────────────────────────

def _mac_icon_path(bundle: str) -> str:
    """定位 .app 的 .icns 文件（读 Info.plist，不碰 LaunchServices）

    ``CFBundleIconFile`` 可能带也可能不带 ``.icns`` 扩展；缺省时依次试
    ``AppIcon.icns`` 与 Resources 下首个 icns（部分 app 不声明这个键）。
    """
    import plistlib

    resources = os.path.join(bundle, "Contents", "Resources")
    name = ""
    try:
        with open(os.path.join(bundle, "Contents", "Info.plist"), "rb") as fh:
            info = plistlib.load(fh)
        if isinstance(info, dict):
            name = str(info.get("CFBundleIconFile") or "").strip()
    except Exception:
        name = ""
    candidates: List[str] = []
    if name:
        candidates.append(name if name.lower().endswith(".icns") else name + ".icns")
    candidates.append("AppIcon.icns")
    for candidate in candidates:
        path = os.path.join(resources, candidate)
        if os.path.isfile(path):
            return path
    try:
        for entry in sorted(os.listdir(resources)):
            if entry.lower().endswith(".icns"):
                return os.path.join(resources, entry)
    except OSError:
        pass
    return ""

_ICON_API_CACHE = None


def _icon_api():
    """一次性准备好 ExtractIconExW 与 HICON→QImage 所需的全部 Win32 签名（模块级缓存）"""
    global _ICON_API_CACHE
    if _ICON_API_CACHE is not None:
        return _ICON_API_CACHE
    import ctypes
    from ctypes import wintypes
    from types import SimpleNamespace

    class ICONINFO(ctypes.Structure):
        _fields_ = [
            ("fIcon", wintypes.BOOL),
            ("xHotspot", wintypes.DWORD),
            ("yHotspot", wintypes.DWORD),
            ("hbmMask", ctypes.c_void_p),
            ("hbmColor", ctypes.c_void_p),
        ]

    class BITMAP(ctypes.Structure):
        _fields_ = [
            ("bmType", wintypes.LONG),
            ("bmWidth", wintypes.LONG),
            ("bmHeight", wintypes.LONG),
            ("bmWidthBytes", wintypes.LONG),
            ("bmPlanes", wintypes.WORD),
            ("bmBitsPixel", wintypes.WORD),
            ("bmBits", ctypes.c_void_p),
        ]

    class BITMAPINFOHEADER(ctypes.Structure):
        _fields_ = [
            ("biSize", wintypes.DWORD),
            ("biWidth", wintypes.LONG),
            ("biHeight", wintypes.LONG),
            ("biPlanes", wintypes.WORD),
            ("biBitCount", wintypes.WORD),
            ("biCompression", wintypes.DWORD),
            ("biSizeImage", wintypes.DWORD),
            ("biXPelsPerMeter", wintypes.LONG),
            ("biYPelsPerMeter", wintypes.LONG),
            ("biClrUsed", wintypes.DWORD),
            ("biClrImportant", wintypes.DWORD),
        ]

    shell32 = ctypes.WinDLL("shell32", use_last_error=True)
    shell32.ExtractIconExW.argtypes = [
        wintypes.LPCWSTR,
        ctypes.c_int,
        ctypes.POINTER(wintypes.HICON),
        ctypes.POINTER(wintypes.HICON),
        wintypes.UINT,
    ]
    shell32.ExtractIconExW.restype = wintypes.UINT

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.DestroyIcon.argtypes = [wintypes.HICON]
    user32.DestroyIcon.restype = wintypes.BOOL
    # ★ 句柄参数一律 c_void_p：64 位下 ctypes 默认 c_int 会截断句柄
    user32.GetIconInfo.restype = wintypes.BOOL
    user32.GetIconInfo.argtypes = [ctypes.c_void_p, ctypes.POINTER(ICONINFO)]
    user32.GetDC.restype = ctypes.c_void_p
    user32.GetDC.argtypes = [ctypes.c_void_p]
    user32.ReleaseDC.restype = ctypes.c_int
    user32.ReleaseDC.argtypes = [ctypes.c_void_p, ctypes.c_void_p]

    gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
    gdi32.GetObjectW.restype = ctypes.c_int
    gdi32.GetObjectW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p]
    gdi32.GetDIBits.restype = ctypes.c_int
    gdi32.GetDIBits.argtypes = [
        ctypes.c_void_p,
        ctypes.c_void_p,
        wintypes.UINT,
        wintypes.UINT,
        ctypes.c_void_p,
        ctypes.POINTER(BITMAPINFOHEADER),
        wintypes.UINT,
    ]
    gdi32.DeleteObject.restype = wintypes.BOOL
    gdi32.DeleteObject.argtypes = [ctypes.c_void_p]

    _ICON_API_CACHE = SimpleNamespace(
        ctypes=ctypes,
        wintypes=wintypes,
        shell32=shell32,
        user32=user32,
        gdi32=gdi32,
        ICONINFO=ICONINFO,
        BITMAP=BITMAP,
        BITMAPINFOHEADER=BITMAPINFOHEADER,
    )
    return _ICON_API_CACHE

def _hicon_to_qimage(api, hicon):
    """HICON → QImage（纯 ctypes：GetIconInfo + GetDIBits），失败返回 None

    ★ 不用 PyQt5.QtWinExtras：Qt 废弃绑定（Qt6 已移除），且 PyInstaller 不分析
    插件源文件，主代码零静态引用 → 打包版里 QtWinExtras.pyd / Qt5WinExtras.dll
    双双缺席，import 即失败（与 tree_widget.py 同一约束，实现同源）。
    """
    ctypes = api.ctypes
    info = api.ICONINFO()
    if not api.user32.GetIconInfo(hicon, ctypes.byref(info)):
        return None
    hbm_color = info.hbmColor
    hbm_mask = info.hbmMask
    if not hbm_color:
        if hbm_mask:
            api.gdi32.DeleteObject(hbm_mask)
        return None
    try:
        bm = api.BITMAP()
        if not api.gdi32.GetObjectW(hbm_color, ctypes.sizeof(api.BITMAP), ctypes.byref(bm)):
            return None
        width, height = int(bm.bmWidth), int(bm.bmHeight)
        if width <= 0 or height <= 0:
            return None

        header = api.BITMAPINFOHEADER()
        header.biSize = ctypes.sizeof(api.BITMAPINFOHEADER)
        header.biWidth = width
        header.biHeight = -height  # 负值 = top-down，与 QImage 行序一致
        header.biPlanes = 1
        header.biBitCount = 32
        header.biCompression = 0  # BI_RGB

        buf = ctypes.create_string_buffer(width * height * 4)
        hdc = api.user32.GetDC(None)
        if not hdc:
            return None
        try:
            if api.gdi32.GetDIBits(hdc, hbm_color, 0, height, buf, ctypes.byref(header), 0) == 0:
                return None
        finally:
            api.user32.ReleaseDC(None, hdc)

        from PyQt5.QtGui import QImage

        # ARGB32 在小端机器上的内存布局即 GetDIBits 输出的 BGRA
        return QImage(buf, width, height, QImage.Format_ARGB32).copy()
    finally:
        api.gdi32.DeleteObject(hbm_color)
        if hbm_mask:
            api.gdi32.DeleteObject(hbm_mask)


def _icon_from_exe(exe: str):
    """直接读 exe 的图标资源，返回 QImage（失败返回 None）

    ★ 绝不能用 QFileIconProvider / SHGetFileInfo：它们走 Shell 图标缓存，
    某些 exe 会命中 Qt 的 5 秒超时（实测 pycharm64.exe、Typora.exe 各卡 5s，
    qt_messages 日志留下 "SHGetFileInfo() timed out"）。在 UI 线程调用等于整窗冻住。
    ExtractIconExW 只解析 PE 资源，实测 1-2ms。HICON→像素走纯 ctypes
    （_hicon_to_qimage），不依赖 QtWinExtras（打包版未含该模块）。
    """
    if os.name != "nt" or not exe or not os.path.exists(exe):
        return None
    try:
        api = _icon_api()
        ctypes = api.ctypes
        wintypes = api.wintypes

        large = wintypes.HICON()
        small = wintypes.HICON()
        count = api.shell32.ExtractIconExW(exe, 0, ctypes.byref(large), ctypes.byref(small), 1)
        if not count:
            return None
        hicon = large.value or small.value
        if not hicon:
            return None
        try:
            qimage = _hicon_to_qimage(api, hicon)
        finally:
            api.user32.DestroyIcon(hicon)
        return qimage
    except Exception:
        return None


def _read_icon_image(exe: str):
    """原生图标读取与解码只产生 QImage，允许在受管后台任务中执行。"""
    from PyQt5.QtGui import QImage

    if os.name == "nt":
        image = _icon_from_exe(exe)
        return image if image is not None else QImage()
    if sys.platform == "darwin" and (path := _mac_icon_path(exe)):
        return QImage(path)
    return QImage()


def _opener_image(opener: Opener):
    # 后台只查缓存键，不接触主线程的 QIcon。
    if not opener.exe or opener.exe.lower() in _ICON_CACHE:
        return None
    return _read_icon_image(opener.exe)


def preview_opener(path: str):
    """默认应用及其图标像素。"""
    opener = next((o for o in list_openers(path) if o.is_default), None)
    return opener, _opener_image(opener) if opener else None


def menu_openers(path: str, is_dir: bool, cancelled):
    """候选列表只在菜单存活时解码，系统文件管理器已有独立入口。"""
    result = []
    for opener in list_folder_openers(path) if is_dir else list_openers(path):
        if cancelled():
            break
        if not (is_dir and opener.is_default):
            result.append((opener, _opener_image(opener)))
    return result


def icon_for_exe(exe: str, *, image=None):
    """主线程合成默认程序和菜单共用的 QIcon，未预读时按需加载。"""
    from PyQt5.QtGui import QIcon, QPixmap

    if not exe:
        return QIcon()
    key = exe.lower()
    cached = _ICON_CACHE.get(key)
    if cached is not None:
        return cached
    if image is None:
        if not os.path.exists(exe):
            return QIcon()
        image = _read_icon_image(exe)
    icon = QIcon(QPixmap.fromImage(image)) if not image.isNull() else QIcon()
    _ICON_CACHE[key] = icon
    return icon

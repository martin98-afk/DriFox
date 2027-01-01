# -*- coding: utf-8 -*-
import json
import os
import platform
import shutil
import subprocess
import sys
from pathlib import Path

# 1. 基础路径配置
base_dir = os.path.dirname(os.path.abspath(__file__))
extra_modules = [
]
# 跨平台共享的冗余库（Python 包）
to_remove_common = [
    "scipy",
    "cv2",
    "cryptography",
    "pandas",
    "pyarrow",
    "jieba",
    "scipy.libs",
    "sphinx",
    "matplotlib",
    "torch",
    "tensorflow",
    "torchaudio",
    "sqlalchemy",
    "ast_serialize",
    "PyQt5/Qt5/translations",
]
# Linux 专用（.so 文件）
to_remove_linux = [
    "PyQt5/Qt5/lib/libQt5Bluetooth.so*",
    "PyQt5/Qt5/lib/libQt5Nfc.so*",
    "PyQt5/Qt5/lib/libQt5RemoteObjects.so*",
    "PyQt5/Qt5/lib/libQt5Sensors.so*",
    "PyQt5/Qt5/lib/libQt5Sql.so*",
    "PyQt5/Qt5/lib/libQt5Test.so*",
    "PyQt5/Qt5/lib/libQt5XmlPatterns.so*",
    "PyQt5/Qt5/lib/libQt5Quick3D*.so*",
    "PyQt5/Qt5/lib/libQt5QuickParticles.so*",
    "PyQt5/Qt5/lib/libQt5QuickTest.so*",
    "PyQt5/Qt5/lib/libQt5QuickTemplates2.so*",
    "PyQt5/Qt5/lib/libQt5QuickShapes.so*",
    "PyQt5/Qt5/lib/libQt5Location.so*",
    "PyQt5/Qt5/qml/QtQuick",
    "PyQt5/Qt5/qml/QtQuick3D",
    "PyQt5/Qt5/qml/QtBluetooth",
    "PyQt5/Qt5/qml/QtRemoteObjects",
    "PyQt5/Qt5/qml/QtSensors",
    "PyQt5/Qt5/qml/QtTest",
    "PyQt5/Qt5/qml/QtWebSockets",
    "PyQt5/Qt5/qml/QtQuick.2",
    "PyQt5/Qt5/qml/QtLocation",
    "PyQt5/Qt5/qml/QtNfc",
    "PyQt5/Qt5/qml/QtPositioning",
    "PyQt5/Qt5/qml/QtMultimedia",
    "PyQt5/Qt5/qml/QtAudioEngine",
]
# Windows 专用（.dll 文件）
to_remove_windows = [
    "numpy",
    "PyQt5/Qt5/bin/Qt5XmlPatterns.dll",
    # 注意：libEGL.dll/libGLESv2.dll/d3dcompiler_47.dll 是 ANGLE 三件套，必须保留。
    # main.py 强制 AA_UseOpenGLES（ANGLE→D3D11），缺 libGLESv2 会导致启动即
    # "Failed to create OpenGL context" 崩溃（2026-09-08 v0.5.10b2 实测踩坑）。
    "PyQt5/Qt5/bin/opengl32sw.dll",  # 软件 OpenGL 兜底：强制 ANGLE 后不参与加载，删（省 20MB）
    "PyQt5/Qt5/bin/Qt5Quick3D.dll",
    "PyQt5/Qt5/bin/Qt5Quick3DAssetImport.dll",
    "PyQt5/Qt5/bin/Qt5Quick3DRuntimeRender.dll",
    "PyQt5/Qt5/bin/Qt5Quick3DRender.dll",
    "PyQt5/Qt5/bin/Qt5Quick3DUtils.dll",
    "PyQt5/Qt5/bin/Qt5RemoteObjects.dll",
    "PyQt5/Qt5/bin/Qt5Sensors.dll",
    "PyQt5/Qt5/bin/Qt5QuickTest.dll",
    "PyQt5/Qt5/bin/Qt5QuickTemplates2.dll",
    "PyQt5/Qt5/bin/Qt5QuickShapes.dll",
    "PyQt5/Qt5/bin/Qt5QuickParticles.dll",
    "PyQt5/Qt5/bin/Qt5QuickControls2.dll",
    "PyQt5/Qt5/bin/Qt5Bluetooth.dll",
    "PyQt5/Qt5/bin/Qt5Location.dll",
    "PyQt5/Qt5/qml/QtQuick",
    "PyQt5/Qt5/qml/QtQuick3D",
    "PyQt5/Qt5/qml/QtBluetooth",
    "PyQt5/Qt5/qml/QtRemoteObjects",
    "PyQt5/Qt5/qml/QtSensors",
    "PyQt5/Qt5/qml/QtTest",
    "PyQt5/Qt5/qml/QtWebSockets",
    "PyQt5/Qt5/qml/QtQuick.2",
]
# macOS 专用（.framework 目录）
to_remove_macos = [
    # Qt lib 下的 .framework 目录
    "PyQt5/Qt5/lib/QtBluetooth.framework",
    "PyQt5/Qt5/lib/QtRemoteObjects.framework",
    "PyQt5/Qt5/lib/QtSensors.framework",
    "PyQt5/Qt5/lib/QtTest.framework",
    "PyQt5/Qt5/lib/QtNfc.framework",
    "PyQt5/Qt5/lib/QtSql.framework",
    "PyQt5/Qt5/lib/QtXmlPatterns.framework",
    "PyQt5/Qt5/lib/QtQuick3D.framework",
    "PyQt5/Qt5/lib/QtQuick3DAssetImport.framework",
    "PyQt5/Qt5/lib/QtQuick3DRender.framework",
    "PyQt5/Qt5/lib/QtQuick3DRuntimeRender.framework",
    "PyQt5/Qt5/lib/QtQuick3DUtils.framework",
    "PyQt5/Qt5/lib/QtQuickParticles.framework",
    "PyQt5/Qt5/lib/QtQuickTest.framework",
    "PyQt5/Qt5/lib/QtQuickTemplates2.framework",
    "PyQt5/Qt5/lib/QtQuickShapes.framework",
    "PyQt5/Qt5/lib/QtLocation.framework",
    # qml 目录（对应 Windows 的 qml 清理项）
    "PyQt5/Qt5/qml/QtQuick",
    "PyQt5/Qt5/qml/QtQuick3D",
    "PyQt5/Qt5/qml/QtBluetooth",
    "PyQt5/Qt5/qml/QtRemoteObjects",
    "PyQt5/Qt5/qml/QtSensors",
    "PyQt5/Qt5/qml/QtTest",
    "PyQt5/Qt5/qml/QtWebSockets",
    "PyQt5/Qt5/qml/QtQuick.2",
    "PyQt5/Qt5/qml/QtLocation",
    "PyQt5/Qt5/qml/QtNfc",
    "PyQt5/Qt5/qml/QtPositioning",
    "PyQt5/Qt5/qml/QtMultimedia",
    "PyQt5/Qt5/qml/QtAudioEngine",
    # Resources 根目录下的 Qt 符号链接/可执行文件
    "QtBluetooth",
    "QtQuick3D",
    "QtRemoteObjects",
    "QtSensors",
    "QtTest",
    "QtNfc",
    "QtLocation",
    "QtSql",
    "QtXmlPatterns",
]
# 根据平台组装最终列表
if platform.system() == "Darwin":
    to_remove = to_remove_common + to_remove_macos
elif platform.system() == "Linux":
    to_remove = to_remove_common + to_remove_linux
else:
    to_remove = to_remove_common + to_remove_windows
# 需显式声明的隐藏导入（因 importlib.import_module() 动态加载而无法被 PyInstaller 自动检测）
_hidden_imports = [
    "PIL.Image",  # 模型图片压缩与附件处理需要 Pillow 的原生模块
    "websockets.sync.client",
    "compression.zstd",
    "quickjs",  # 本地 PTC 独立进程动态加载
    # 工作台终端插件动态加载 Qt 通道和平台 PTY。
    "PyQt5.QtWebChannel",
    # 文件树以插件源码交付。Qt 原生框架不会自动带入视频输出的 Python 绑定。
    "PyQt5.QtMultimedia",
    "PyQt5.QtMultimediaWidgets",
    # 内置 Bot 的语音对话按需使用系统朗读和内存 WAV。
    "PyQt5.QtTextToSpeech",
    "wave",
    # Bot 的办公文档和 macOS PDF 正文提取由动态加载的插件使用。
    "xml.etree.ElementTree",
    *(["Quartz.PDFKit"] if platform.system() == "Darwin" else []),
    *(["winpty", "winsound"] if platform.system() == "Windows" else ["pty", "termios"]),
    # 远程对话在独立设置页按需生成配对二维码。
    "segno",
    "tarfile",  # 远程对话按需校验并解包独立节点。
    "PyQt5.QtSvg",
    # system 插件引用的第三方包
    "html2text",
    "bs4",
    # 插件源文件（运行时动态加载，PyInstaller 不分析其依赖）引用的标准库：
    # assistant_hub/core/persona.py import getpass，漏打会导致人格卡片全空
    "getpass",
    # keyring：后端发现走 entry points，PyInstaller 收不齐会报
    # "No recommended backend was available"（jaraco/keyring #439/#468），
    # 按平台显式声明后端模块；运行时找不到后端则应用侧自动降级明文（fail-open）
    "keyring",
    *(
        {
            "Windows": ["keyring.backends.Windows", "win32cred", "pywintypes"],
            "Darwin": ["keyring.backends.macOS"],
        }.get(platform.system(), ["keyring.backends.chainer"])
    ),
    # pypinyin：history-manager 插件历史卡片拼音排序用。主代码零静态引用
    # （插件源文件运行时动态加载，PyInstaller 不分析插件依赖），漏打会导致
    # 插件 import pypinyin 失败、拼音排序静默降级
    "pypinyin",
    "graphlib",  # system-bot 的恢复流程由插件动态加载，主程序没有静态导入。
]

# 打包排除：由插件自包含 deps/ 提供（codegraph-tools / desktop-automation），
# 不打进主程序，运行时靠插件 sys.path 注入加载
_exclude_modules = [
    # 网页预览由市场插件调用外部 Python，主程序不携带 Playwright 及其驱动。
    "playwright",
    "PyQt5.QtWebEngine",
    "PyQt5.QtWebEngineWidgets",
    "PyQt5.QtWebEngineCore",
    "codegraph",
    "pynput",
    "mss",
    "six",
    # 开发/测试工具：仅 dev 依赖组安装，运行时零引用（诊断工具走系统 PATH 的
    # 外部可执行文件，不走这些包）。不排会被 PyInstaller 收进 _internal，
    # 实测曾把 mypy（0.74MB，black 经 mypy_extensions 连带）打进发行包。
    # ⚠️ 不要排 pyright：plugins/system-diagnostics/tools/diagnostics_tools.py 有
    # `from pyright import cli`（try/except 保护，装了就走模块调用），排掉会让
    # get_diagnostics 在装了该包的用户机上永久降级到外部命令回退路径。
    "mypy",
    "mypy_extensions",
    "mypyc",
    "pytest",
    "_pytest",
    "pympler",
    "black",
    "coverage",
    "nox",
    "tox",
]

if platform.system() == "Windows":
    # pywin32 的 COM 浏览器会带入 PythonWin 及其 MFC 依赖。
    _exclude_modules.append("win32ui")

def runtime_packages():
    """收集所有声明了系统服务的包。业务组件仍以源文件随插件分发。"""
    from drifox_zero.distribution import bundled, configure

    configure(base_dir)
    return ["drifox_zero", "drifox_coding", "fox_runtime", *(f"plugins.{name}" for name in bundled())]


def _analysis_pathex(root=None):
    """PyInstaller 静态分析不执行 .pth 中的 MetaPathFinder（如可编辑安装），
    只把仓库根目录放进 pathex 会漏掉位于子目录的 drifox-zero/ 与 fox-runtime/src/，
    导致打包后启动即报 ModuleNotFoundError: No module named 'drifox_zero'。
    """
    root = Path(root or base_dir).resolve()
    from PyInstaller.utils.hooks import get_package_paths

    paths = [str(root)]
    for pkg in ("drifox_zero", "fox_runtime"):
        try:
            pkg_base_dir, _ = get_package_paths(pkg)
        except Exception:
            continue
        paths.append(str(Path(pkg_base_dir).resolve()))
    return list(dict.fromkeys(paths))


def hidden_imports():
    # 组件通过服务惰性加载，静态分析无法发现未导入的实现及其第三方依赖。
    from PyInstaller.utils.hooks import collect_submodules

    modules = [module for package in runtime_packages() for module in collect_submodules(package)]
    return list(dict.fromkeys([*_hidden_imports, *modules]))


vendor_dir = "plugins/qt_frontend/resources/web/vendor"
bundle_data = [
    # WASI 客户机需要这两个只读辅助模块的源码，不能从 PYZ 提取本机字节码代用。
    ("drifox-zero/drifox_zero/loaders/_service_worker.py", "drifox_zero/loaders"),
    ("drifox-zero/drifox_zero/loaders/_entrypoint.py", "drifox_zero/loaders"),
    ("plugins/qt_frontend/resources/sounds", "plugins/qt_frontend/resources/sounds"),
    ("plugins/qt_frontend/resources/web/servo-scrollbars.js", "plugins/qt_frontend/resources/web"),
    ("plugins/qt_frontend/resources/web/servo-svg-motion.js", "plugins/qt_frontend/resources/web"),
    ("plugins", "plugins"),
    *((f"{vendor_dir}/{name}", vendor_dir) for name in (
        "canvg.min.js", "canvg-notices.txt", "mermaid-svg-metrics.js", "mermaid.min.js", "echarts.min.js", "echarts-wordcloud.min.js",
    )),
    (f"{vendor_dir}/katex", f"{vendor_dir}/katex"),
]

# 安装包中只能包含 OAuth 公开标识和发布方 HTTPS 地址。
_oauth_public = {key: os.environ.get("DRIFOX_" + key, "").strip()
                 for key in ("GITEE_CLIENT_ID", "GITEE_EXCHANGE_URL", "GITHUB_CLIENT_ID")}
if any(_oauth_public.values()):
    import json
    import tempfile

    _oauth_dir = tempfile.TemporaryDirectory(prefix="drifox-oauth-")
    _oauth_file = Path(_oauth_dir.name) / "sync_oauth.json"
    _oauth_file.write_bytes(json.dumps(_oauth_public).encode())
    bundle_data.append((str(_oauth_file), "plugins/integrations/sync"))



def build_native_webviews(root: Path):
    """准备当前平台的 Servo 宿主二进制（由预编译产物提供）。"""
    binaries = []
    # Servo 宿主一律取 DriFox-Servo 的 CI 产物，主仓不再自行编译。
    # 自建单平台需要 30 分钟以上，且要本地维护 servo 源码克隆与版本对齐。
    prebuilt = os.environ.get("DRIFOX_SERVO_HOST_PREBUILT")
    if not prebuilt:
        raise RuntimeError(
            "缺少 DRIFOX_SERVO_HOST_PREBUILT：Servo 宿主改由 DriFox-Servo 的 CI 构建。\n"
            "请从 https://github.com/martin98-afk/DriFox-Servo/releases 下载对应平台的\n"
            "drifox-servo-host-<platform> 并设置 DRIFOX_SERVO_HOST_PREBUILT 指向它。"
        )
    prebuilt_path = Path(prebuilt).resolve()
    if not prebuilt_path.is_file():
        raise RuntimeError(f"DRIFOX_SERVO_HOST_PREBUILT 指向的文件不存在：{prebuilt_path}")
    if sys.platform != "darwin":
        binaries.append((str(prebuilt_path), "native/bin"))
    for dll in sorted(prebuilt_path.parent.glob("*.dll")):
        binaries.append((str(dll), "native/bin"))
    media_runtime = []
    return binaries, media_runtime


def _match_macos_servo_arch(host: Path, libraries: list[Path]) -> None:
    """按实际宿主架构裁剪打包副本，保留通用宿主需要的两套架构。"""
    from PyInstaller.utils.osx import binary_to_target_arch, get_binary_architectures

    universal, architectures = get_binary_architectures(str(host))
    target_arch = "universal2" if universal else architectures[0]
    for library in libraries:
        binary_to_target_arch(str(library), target_arch)


def install_macos_servo(dist_path: str, prebuilt: Path) -> Path:
    """在 PyInstaller 收集后按原布局复制，避免二次改写宿主和插件的加载路径。"""
    from tools.servo_macos_runtime import MANIFEST

    runtime = prebuilt.parent / "lib"
    libraries = [runtime / Path(item).name for item in MANIFEST.read_text(encoding="utf-8").splitlines() if item]
    for library in libraries:
        if not library.is_file():
            raise FileNotFoundError(f"Servo macOS 运行库不完整，缺少 {library}")
    for base in (Path(dist_path) / "_internal", Path(dist_path + ".app") / "Contents" / "Frameworks"):
        target = base / "native" / "bin"
        target.mkdir(parents=True, exist_ok=True)
        host = target / "drifox-servo-host"
        shutil.copy2(prebuilt, host)
        host.chmod(0o755)
        (target / "lib").mkdir(exist_ok=True)
        for dylib in libraries:
            shutil.copy2(dylib, target / "lib" / dylib.name)
        # 只裁剪一次，.app 直接复制 _internal 中的成品，源运行包保持不变。
        if base.name == "_internal":
            libraries = [target / "lib" / dylib.name for dylib in libraries]
            _match_macos_servo_arch(host, libraries)
    return host


def install_macos_bot_speech(dist_path: str) -> None:
    """把离线听写随包交付。旧版构建机仍使用宿主语音服务。"""
    compiler = "/usr/bin/xcrun"
    sdk = subprocess.run([compiler, "--sdk", "macosx", "--show-sdk-version"], capture_output=True, text=True)
    major = sdk.stdout.partition(".")[0].strip()
    if sdk.returncode or not major.isdigit() or int(major) < 26:
        print("[Build] 本机听写需 macOS 26 SDK，本次只提供已配置的语音服务。")
        return
    target = Path(dist_path + ".app") / "Contents" / "Helpers" / "drifox-bot-speech"
    target.parent.mkdir(exist_ok=True)
    source = Path(base_dir) / "native" / "bot-speech" / "main.swift"
    arch = os.environ.get("PYINSTALLER_ARCH") or platform.machine()
    arches = ["arm64", "x86_64"] if arch == "universal2" else [arch]
    outputs = []
    for cpu in arches:
        output = target if len(arches) == 1 else target.with_suffix("." + cpu)
        subprocess.run(
            [
                compiler,
                "--sdk",
                "macosx",
                "swiftc",
                "-Osize",
                "-whole-module-optimization",
                "-Xlinker",
                "-dead_strip",
                "-Xlinker",
                "-x",
                "-target",
                f"{cpu}-apple-macosx26.0",
                str(source),
                "-o",
                str(output),
            ],
            check=True,
        )
        outputs.append(output)
    if len(outputs) > 1:
        subprocess.run(["/usr/bin/lipo", "-create", *map(str, outputs), "-output", str(target)], check=True)
        for output in outputs:
            output.unlink()


def _strip_macos_bundle(frameworks: Path) -> None:
    """只清理交付副本的本地符号，保留动态导出，之后统一重签。"""
    targets = [
        path
        for pattern in ("libpython*.dylib", "PyQt5/*.so", "native/bin/lib/*.dylib")
        for path in frameworks.glob(pattern)
        if path.is_file() and not path.is_symlink()
    ]
    if targets:
        subprocess.run(["/usr/bin/strip", "-x", *targets], check=True)


def _trim_katex_fonts(plugins: Path) -> None:
    """KaTeX 优先加载 WOFF2。缺少对应字形时保留后备格式。"""
    fonts = plugins / "qt_frontend/resources/web/vendor/katex/fonts"
    for font in fonts.glob("KaTeX_*.woff2"):
        if font.is_file() and font.stat().st_size:
            font.with_suffix(".woff").unlink(missing_ok=True)
            font.with_suffix(".ttf").unlink(missing_ok=True)


def _cleanup_targets(dist_path):
    """获取需要执行精简的目录列表
    
    macOS: .app/Contents/Frameworks + _internal（插件资源另从 Resources 处理）
    Windows/Linux: _internal（或 dist_path 自身）
    """
    targets = []
    app_path = dist_path + ".app"

    if platform.system() == "Darwin" and os.path.isdir(app_path):
        resources = os.path.join(app_path, "Contents", "Frameworks")
        if os.path.isdir(resources):
            targets.append(resources)
        # macOS 下 _internal 仍存在，包含 PIL 等 Python 包
        internal = os.path.join(dist_path, "_internal")
        if os.path.isdir(internal):
            targets.append(internal)
    else:
        internal = os.path.join(dist_path, "_internal")
        targets.append(internal if os.path.isdir(internal) else dist_path)

    return targets


def _remove_items(root, items):
    """在 root 下移除 items 列表中的条目

    支持 glob 通配符（如 '*.so*'），用于 Linux 平台处理带版本号的 .so 文件。
    """
    import glob as _glob

    for folder in items:
        # 检查是否包含通配符
        if "*" in folder or "?" in folder:
            pattern = os.path.join(root, folder)
            matches = _glob.glob(pattern)
            if not matches:
                continue
            for target in matches:
                try:
                    if os.path.isfile(target) or os.path.islink(target):
                        os.unlink(target)
                    elif os.path.isdir(target):
                        shutil.rmtree(target)
                    print(f"  [Cleanup] removed: {os.path.relpath(target, root)}")
                except Exception as e:
                    print(f"  [Cleanup] remove {os.path.relpath(target, root)} failed: {e}")
        else:
            target = os.path.join(root, folder)
            if os.path.exists(target) or os.path.islink(target):
                try:
                    if os.path.isfile(target) or os.path.islink(target):
                        os.unlink(target)
                    else:
                        shutil.rmtree(target)
                    print(f"  [Cleanup] removed: {folder}")
                except Exception as e:
                    print(f"  [Cleanup] remove {folder} failed: {e}")


_MAC_INFO_PLIST = {
    # macOS TCC 麦克风权限描述。缺此键时系统不弹授权弹窗、直接拒绝请求，
    # 录音流程能跑通但全程为数字静音（peak=0），表现为「点了没反应」。
    # 插件 voice-input 的 macOS 录音后端（AVFoundation）依赖本声明。
    "NSLocationUsageDescription": "网页获得您的授权后，可使用系统定位服务获取当前位置。",
    "NSLocationWhenInUseUsageDescription": "网页获得您的授权后，可使用系统定位服务获取当前位置。",
    "NSMicrophoneUsageDescription": (
        "DriFox 需要使用麦克风录制您的语音，用于语音听写功能"
        "（录音文件仅用于您配置的语音识别服务转文字）。"
    ),
}


def inject_macos_info_plist(dist_path):
    """把 macOS 权限描述和启动环境写入 .app 的 Info.plist（仅 Darwin 生效）。

    PyInstaller 的 BUNDLE 在 assemble 阶段才写 Info.plist 并随即 adhoc 签名，
    CLI 参数表没有 info_plist 入口，故此处后置重写 plist 并重签。

    重签必须递归处理内层二进制：Contents/Frameworks 下游有 Qt framework、
    Servo 宿主等可执行体，只签外层会使签名与内层不一致。
    不做重签则签名密封（CodeResources）与 Info.plist 实际内容不符，
    启动时 Gatekeeper 可能直接拒绝。
    """
    if platform.system() != "Darwin":
        return
    import plistlib
    import subprocess

    app_path = dist_path + ".app"
    if not os.path.isdir(app_path):
        print(f"  [Plist] 跳过：未找到 {app_path}")
        return
    plist_path = os.path.join(app_path, "Contents", "Info.plist")
    if not os.path.isfile(plist_path):
        print(f"  [Plist] 跳过：未找到 {plist_path}")
        return

    with open(plist_path, "rb") as fh:
        info = plistlib.load(fh)
    changed: dict[str, object] = {k: v for k, v in _MAC_INFO_PLIST.items() if info.get(k) != v}
    # libmalloc 在 Python 入口之前读取配置。合并已有启动环境，尊重自定义构建的显式选择。
    environment = info.get("LSEnvironment", {})
    if "MallocSpaceEfficient" not in environment:
        changed["LSEnvironment"] = {
            **environment,
            "MallocSpaceEfficient": "1",
            "DRIFOX_BUNDLE_MALLOC_DEFAULT": "1",
        }
    if not changed:
        print("  [Plist] 启动配置已存在，仍需重签新增的 Servo 运行库")
    else:
        info.update(changed)
        with open(plist_path, "wb") as fh:
            plistlib.dump(info, fh)
        for key in changed:
            print(f"  [Plist] 已写入 {key}")

    # 重签：与 PyInstaller 默认一致走 adhoc（identity=None → '-'）
    result = subprocess.run(
        ["/usr/bin/codesign", "-s", "-", "--force", "--deep", app_path],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        encoding="utf-8",
    )
    if result.returncode:
        raise RuntimeError(f"macOS 应用重签失败（退出码 {result.returncode}）{result.stdout.strip()[:500]}")
    else:
        print("  [Plist] 已重签 .app（adhoc，deep）")


def precompile_host_plugins(plugins: Path) -> int:
    """只为宿主常规 import 生成有源码哈希校验的字节码。构建缓存绝不取自工作区。"""
    import py_compile

    count = 0
    for manifest in plugins.glob("*/.drifox-plugin/plugin.json"):
        directory = manifest.parents[1]
        if (
            directory.is_symlink()
            or not directory.name.isidentifier()
            or not (directory / "services/__init__.py").is_file()
        ):
            continue
        for path in directory.rglob("*.py"):
            if path.is_symlink() or any(p in {"deps", "tests", "__pycache__"} for p in path.relative_to(plugins).parts):
                continue
            py_compile.compile(
                str(path),
                dfile=path.relative_to(plugins.parent).as_posix(),
                doraise=True,
                optimize=0,
                invalidation_mode=py_compile.PycInvalidationMode.CHECKED_HASH,
            )
            count += 1
    return count


def post_build_cleanup(dist_path):
    """Post-build cleanup to reduce package size"""
    targets = _cleanup_targets(dist_path)

    print("[Build] Compacting package size...")
    for t in targets:
        # 判断当前目标类型，选用合适的移除列表
        is_resources = t.endswith("Frameworks")
        if is_resources:
            items = to_remove_common + to_remove_macos
        elif platform.system() == "Linux":
            items = to_remove_common + to_remove_linux
        elif platform.system() == "Darwin":
            items = to_remove_common
        else:
            items = to_remove_common + to_remove_windows
        _remove_items(t, items)

        if is_resources and platform.system() == "Darwin":
            # PyInstaller 在两处顶层交叉链接同一批依赖。删库后残留的悬空链接会使严格签名校验失败。
            contents = Path(t).parent
            for directory in (contents / "Frameworks", contents / "Resources"):
                if not directory.is_dir() or directory.is_symlink():
                    continue
                for item in directory.iterdir():
                    if item.is_symlink() and not item.exists() and item.resolve().is_relative_to(contents.resolve()):
                        item.unlink()

        # macOS 的 Frameworks/plugins 只是一条链接，os.walk 默认不会进入实际资源目录。
        cache_roots = [Path(t)]
        if is_resources and platform.system() == "Darwin":
            plugins = Path(t).parent / "Resources" / "plugins"
            if plugins.is_dir() and not plugins.is_symlink():
                cache_roots.append(plugins)
        for root, dirs, files in (row for base in cache_roots for row in os.walk(base)):
            for d in dirs:
                if d in (".mypy_cache", "__pycache__"):
                    try:
                        shutil.rmtree(os.path.join(root, d))
                        print(f"  [Cleanup] removed cache: {os.path.join(root, d)}")
                    except Exception as e:
                        print(f"  [Cleanup] remove cache {d} failed: {e}")

        plugin_root = Path(t).parent / "Resources/plugins" if is_resources else Path(t) / "plugins"
        if plugin_root.is_dir() and not plugin_root.is_symlink():
            _trim_katex_fonts(plugin_root)
            print(f"  [Compile] checked-hash cache: {precompile_host_plugins(plugin_root)}")


if __name__ == "__main__":
    import PyInstaller.__main__

    print("[Build] Starting PyInstaller build for Drifox...")

    # 发行构建使用 VERSION 指定的正式资产。工作流预取的 main 构建可能比标签旧。
    if os.environ.get("GITHUB_ACTIONS") == "true" and os.environ.get("RELEASE_TAG"):
        from tools.fetch_servo_host import fetch

        pinned = fetch(Path(base_dir) / "build" / "servo-prebuilt" / sys.platform)
        os.environ["DRIFOX_SERVO_HOST_PREBUILT"] = str(pinned)

    # 执行打包
    PyInstaller.__main__.run([str(Path(base_dir) / "Drifox-release.spec"), "--clean", "--noconfirm"])

    # 4. 后置处理
    dist_final = os.path.join("dist", "Drifox")
    if sys.platform == "darwin" and not Path(dist_final + ".app", "Contents", "Info.plist").is_file():
        raise FileNotFoundError("缺少 Drifox.app，无法验证包内的 Servo 宿主")
    if os.path.exists(dist_final) or sys.platform == "darwin":
        # 顺序不可颠倒：先做体积精简（删文件），再注入 plist 并重签。
        # 若先重签再删文件，签名密封（CodeResources）会与实际内容不符而失效。
        post_build_cleanup(dist_final)
        if sys.platform == "win32":
            from tools.windows_servo_media import compact_windows_media

            compact_windows_media(Path(dist_final) / "_internal")
        if sys.platform == "darwin":
            host = install_macos_servo(dist_final, Path(os.environ["DRIFOX_SERVO_HOST_PREBUILT"]).resolve())
            _strip_macos_bundle(Path(dist_final + ".app") / "Contents/Frameworks")
            install_macos_bot_speech(dist_final)
            inject_macos_info_plist(dist_final)
            subprocess.run(
                [sys.executable, str(Path(base_dir) / "tools/check_servo_render.py"), str(host)],
                check=True,
                timeout=90,
            )

    print("[Build] Build completed successfully!")


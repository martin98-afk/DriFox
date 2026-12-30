# -*- coding: utf-8 -*-
"""file-tree UI 组件入口"""

from typing import Optional
from weakref import ref

from loguru import logger

# 本插件接管的是哪个工作台页（也是 workbench:page 的 entry_id）
_PAGE_ID = "file-tree"

def _create_page(parent=None, context=None):
    """首次打开时才加载预览器和多媒体后端，注册和文件接管不依赖页面实例。"""
    from .cards import FileTreeCard

    return FileTreeCard(parent=parent, context=context)


def register_ui(registry):
    """注册 file-tree 的 UI 组件，子模块的换代由加载器按对象身份处理。"""
    from drifox_zero.sdk import pool_for

    pool_for(surface="ui").inject(
        ["document.preview.register"], lambda ready: ready["document.preview.register"](_document_receiver())
    )

    # 注册工作台页签（右侧边栏常驻；自动注册对应命令 /file-tree）
    # order_hint=15 只决定页签排列位置（排在最后）；default_landing=True 才是
    # “初次打开工作台默认展示本页”的声明（消费点见 WorkbenchPanel.sync_plugin_pages）。
    registry["ui.slots"](
        "register",
        slot="workbench:page",
        entry_id=_PAGE_ID,
        label="文件树",
        widget_class=_create_page,
        priority=10,
        metadata={"source": "system", "order_hint": 15, "default_landing": True},
    )
    # 可选接管项仍需要 file.open 授权，不影响工作台页面的挂载。
    slots = registry["ui.slots"]
    if any(row["id"] == "file:opener" for row in slots("list")):
        try:
            slots("register", slot="file:opener", entry_id="preview", can_open=_can_open,
                  open_file=_open_file, priority=10, accepts_meta=True)
        except PermissionError as exc:
            logger.warning(f"[file-tree] 接管本地预览需要 file.open 授权: {exc}")
    logger.info("[file-tree] UI components registered")


def _can_open(path: str) -> bool:
    """能否在本插件预览（图片 / markdown / 文本类代码与配置）

    判定复用预览页的后缀白名单：能预览才接管，否则交系统默认程序。
    ⚠️ 判定表依赖 Qt（图片后缀来自 ``QImageReader.supportedImageFormats()``），
    只做主线程只读查询；宿主的接管链本身就在主线程调用。
    """
    try:
        from .preview import detect_kind

        return bool(detect_kind(path))
    except Exception:
        return False


def _workbench_page():
    from drifox_zero.sdk import caps_for

    workbench = caps_for("window.workbench", surface="ui")
    return workbench["page"](_PAGE_ID) if workbench else None


def _document_receiver():
    """异步更新只写原来的页，不能重新打开已切走的工作台。"""
    current = None

    def receive(request):
        nonlocal current
        if request["op"] == "update":
            tree = current() if current else None
            return bool(tree and tree.update_readonly(request["id"], request["content"]))
        tree = _workbench_page()
        if not tree or not tree.preview_readonly(request):
            return False
        current = ref(tree)
        return True

    return receive


def _open_file(path: str, meta: Optional[dict] = None) -> bool:
    """把文件开在文件树页的预览区

    Args:
        path: 目标文件路径
        meta: 宿主投递的附加信息（可选）：``{"tool_call_id", "diff", "line",
            "tool_name"}``。带 diff（编辑类工具点路径）时预览页直接跳到首个
            变更行并渲染差异；缺省或解析失败都退化为普通预览。

    Returns:
        True 表示已展示；False 交给宿主继续降级（系统默认程序）。
        工作台不可用 / 页面没拿到 / 预览失败都返回 False，不静默失败。
    """
    try:
        page = _workbench_page()
        if page is None:
            logger.debug("[file-tree] 工作台页不可用，放弃接管打开")
            return False
        preview = getattr(page, "preview_path", None)
        if not callable(preview):
            return False
        return bool(preview(path, meta) if meta is not None else preview(path))
    except TypeError:
        # 页面只认单参（老签名 / 别的实现）：退回不带 meta 的普通预览
        try:
            page = _workbench_page()
            preview = getattr(page, "preview_path", None) if page is not None else None
            if callable(preview):
                return bool(preview(path))
        except Exception as e:
            logger.warning(f"[file-tree] 接管打开失败，降级系统程序: {e}")
        return False
    except Exception as e:
        logger.warning(f"[file-tree] 接管打开失败，降级系统程序: {e}")
        return False

"""从有限的任务特征和真实执行路径归纳经验。界面和推荐共用身份与策略。"""

from functools import lru_cache

from app.core.services.capability_learning import _digest

# 只匹配宿主预定义的意图，旧记录也可使用。禁止反查用户的词或路径。
_TOPICS = {
    "test": "运行测试",
    "debug": "定位故障",
    "review": "审查代码",
    "invoice": "查询发票",
    "sales": "查询销售数据",
    "report": "生成报告",
    "meeting": "整理会议纪要",
    "tasks": "提取待办事项",
    "sheet": "处理电子表格",
    "chart": "生成图表",
    "mail": "处理邮件",
    "slides": "制作演示文稿",
    "translate": "翻译文本",
    "speech": "转写语音",
    "ocr": "识别图片文字",
    "schedule": "安排日程",
    "coding-file_create": "创建文件",
    "coding-file_patch": "修改文件",
    "coding-file_batch": "批量修改文件",
    "coding-file_read": "读取文件",
    "coding-file_pattern": "按文件名查找",
    "coding-source_text": "搜索代码内容",
    "coding-directory": "查看目录",
    "coding-command": "执行终端命令",
    "coding-orchestrate": "组合调用工具",
    "coding-repository": "了解代码仓库",
    "coding-web_search": "搜索网页",
    "coding-web_fetch": "读取网页",
    "coding-code_navigation": "定位符号定义",
    "coding-memory_read": "查找记忆",
    "coding-memory_write": "保存记忆",
}
_BY_NAME = {
    "ssh_list_connections": "查看已保存的 SSH 连接",
    "ssh_list_hosts": "查看已保存的 SSH 主机",
    "ssh_connect": "建立 SSH 连接",
    "ssh_exec": "执行远程命令",
    "ssh_execute": "执行远程命令",
    "ssh_disconnect": "断开 SSH 连接",
    "read": "读取文件",
    "write": "写入文件",
    "edit": "修改文件",
    "multi_edit": "批量修改文件",
    "grep": "搜索文件内容",
    "glob": "查找文件",
    "list": "查看目录",
}
_VERIFICATION = {
    "test": "核对退出码与测试摘要",
    "write": "回读文件并核对写入内容",
    "image": "确认取得图像数据",
    "answer": "对照工具原值检查最终答复",
    "page": "检查结果是否完整",
    "script": "核对子调用结果",
    "exit": "检查退出码",
    "json": "检查公开字段",
    "written": "核对落盘内容",
    "contains": "核对目标片段",
    "exit_zero": "确认命令正常退出",
    "read": "核对读取结果",
}


@lru_cache(maxsize=64)
def _axes(scope):
    return [(_digest((scope, "@" + axis)), axis) for axis in _TOPICS]


def topic(scope, item):
    name = item["key"][1]
    if item.get("criterion") == "image":
        return "image"
    if name in _BY_NAME:
        return name
    if item.get("criterion") in ("test", "image", "answer"):
        return item["criterion"]
    return next((axis for signature, axis in _axes(scope) if signature in item.get("features", {})), "")


def title(scope, item):
    axis = topic(scope, item)
    return (
        _BY_NAME.get(axis)
        or _TOPICS.get(axis)
        or {"answer": "交付指定字段原值", "image": "查看图片"}.get(axis)
        or f"使用 {item['key'][1]}"
    )


def instruction(item):
    if item["key"][1] in ("ssh_list_connections", "ssh_list_hosts"):
        return "先核对保存的连接名。列出连接无法证明已经登录。"
    if criterion := _VERIFICATION.get(item.get("criterion")):
        return criterion + "。"
    return "使用前核对参数，执行后检查实际结果。"


def identity(scope, items):
    return _digest((scope, [(item["key"], item["revision"], topic(scope, item)) for item in items]))


def paths(scope, events):
    """成功组合的步骤归入同一经验。改选前失败的其他工具仍单独计入。"""
    members = {}
    for event in events:
        if chain := event.get("chain"):
            lesson = identity(scope, chain)
            for i, part in enumerate(chain):
                members[event["trace"], tuple(part["key"]), part["revision"], i] = (lesson, chain)
    for event in events:
        key = event.get("trace"), tuple(event["key"]), event["revision"], event.get("step")
        if event.get("chain"):
            yield identity(scope, event["chain"]), event["chain"]
        elif key in members:
            yield members[key]
        else:
            yield identity(scope, [event]), [event]


def modes(db, scope=None):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='lesson_modes'").fetchone():
        return {}
    if scope is None:
        return dict(db.execute("SELECT lesson,mode FROM lesson_modes"))
    return dict(db.execute("SELECT lesson,mode FROM lesson_modes WHERE scope=?", (scope,)))


def set_mode(db, scope, lesson, mode):
    db.execute("CREATE TABLE IF NOT EXISTS lesson_modes (scope TEXT,lesson TEXT PRIMARY KEY,mode TEXT NOT NULL)")
    db.execute("DELETE FROM lesson_modes WHERE lesson=? AND scope=?", (lesson, scope))
    if mode != "auto":
        db.execute("INSERT INTO lesson_modes VALUES(?,?,?)", (scope, lesson, mode))

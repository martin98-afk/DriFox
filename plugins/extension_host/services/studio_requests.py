"""试制工作区的请求与回执。只处理当前数据根下的项目，安装另行确认。"""

from hashlib import sha256
import json
from pathlib import Path
import runpy
from uuid import uuid4

from . import ui_sources
from .studio import _check_name, _folder, name_taken


def _studio_write(folder: Path, name: str, data: dict) -> None:
    temporary = folder / (".studio-" + uuid4().hex)
    temporary.write_bytes(json.dumps(data, ensure_ascii=False).encode())
    temporary.replace(folder / name)


def accept_request_v1(project, plugin, request_id, invalid_first):
    try:
        folder = _folder(project)
    except OSError, ValueError:
        return plugin, request_id, invalid_first
    request = _StudioRequest(folder, plugin, request_id, invalid_first)
    request.accept_request()
    return request.plugin, request._request_id, request._invalid_first


class _StudioRequest:
    def __init__(self, folder, plugin, request_id, invalid_first):
        self.folder = folder
        self.work = folder / "work"
        self.plugin = plugin
        self._request_id = request_id
        self._invalid_first = invalid_first

    def _create_draft(self, data: dict) -> None:
        name, title = data.get("name"), data.get("title")
        position, mode = data.get("position"), data.get("ui", "native")
        if not isinstance(name, str) or not isinstance(title, str) or len(title) > 60:
            raise ValueError("请提供插件目录名 name 和不超过 60 字的 title")
        _check_name(name)
        if self.plugin or any(p.is_dir() for p in self.work.iterdir()):
            raise ValueError("工作区已有插件，请直接修改已有副本")
        script = ui_sources.studio_resource("ui-plugin-creator/scripts/scaffold_ui.py")
        helpers = runpy.run_path(str(script))
        if position not in helpers["POSITIONS"] or mode not in helpers.get("UI_MODES", ("native", "web")):
            raise ValueError("请指定有效的 position 和 ui 类型 native、web 或 web-list")
        if name_taken(name):
            raise ValueError("插件名已占用，请另取名称")
        helpers["scaffold"](self.work / name, title.strip(), position, mode)

    def _accept_first(self) -> None:
        """首版只需一次完整写入。尾标到达前不创建目录，也不执行半截代码。"""
        path = self.work / "first.py"
        if self.plugin or self._request_id or path.is_symlink() or not path.is_file():
            return
        if path.stat().st_size > 65536:
            return
        raw = path.read_bytes()
        if sha256(raw).digest() == self._invalid_first or not raw.rstrip().endswith(b"\n# play"):
            return
        first = raw.splitlines()[0]
        if not first.startswith(b"# "):
            return
        try:
            meta = json.loads(first[2:])
            if not isinstance(meta, dict):
                raise ValueError("首行需要 name、title 和 position")
            self._create_draft({**meta, "ui": "native"})
        except (ValueError, RuntimeError, OSError) as exc:
            self._invalid_first = sha256(raw).digest()
            _studio_write(self.folder, "reply.json", {"id": 0, "ok": False, "error": str(exc)[:300]})
            return
        name = meta["name"]
        dest = self.work / name / "ui/page.py"
        dest.write_bytes(raw)
        self._request_id = 1
        self.plugin = name
        _studio_write(self.work, "request.json", {"id": 1})
        _studio_write(self.folder, "ready.json", {"revision": "1", "hint": str(meta.get("hint", ""))[:70]})
        _studio_write(
            self.folder,
            "reply.json",
            {"id": 1, "ok": True, "revision": "1", "plugin": name, "page": str(dest)},
        )

    def accept_request(self) -> None:
        """处理当前试制任务的文件请求。模型只需读写文件，不必启动本地解释器。"""
        path = self.work / "request.json"
        if self.folder.resolve() != self.folder or self.work.resolve() != self.work or path.is_symlink():
            return
        try:
            if not path.is_file() or path.stat().st_size > 8192:
                return
            data = json.loads(path.read_bytes())
        except OSError, ValueError, RecursionError:
            return  # 编辑器可能先截断再写入，等完整的下一次通知。
        if data == {"id": 0}:
            self._accept_first()
            return
        number = data.get("id") if isinstance(data, dict) else None
        if type(number) is not int or not self._request_id < number <= 2**53 - 1:
            return
        self._request_id = number
        action = data.get("action")
        reply = {"id": number, "ok": True}
        try:
            if action == "create":
                self._create_draft(data)
                reply["plugin"] = data["name"]
            elif action == "progress":
                ready = self.folder / "ready.json"
                base = ""
                if ready.is_file() and not ready.is_symlink() and ready.stat().st_size <= 8192:
                    base = json.loads(ready.read_bytes()).get("revision", "")
                _studio_write(
                    self.folder,
                    "progress.json",
                    {
                        "base": base,
                        "id": str(number),
                        "message": str(data.get("message", ""))[:60],
                        "decision": str(data.get("decision", ""))[:45],
                    },
                )
            elif action == "stage":
                revision = str(number)
                _studio_write(
                    self.folder,
                    "ready.json",
                    {
                        "revision": revision,
                        "entry": str(data.get("entry", ""))[:128],
                        "hint": str(data.get("hint", ""))[:90],
                        "changes": str(data.get("changes", ""))[:90],
                    },
                )
                reply["revision"] = revision
            else:
                raise ValueError("action 仅支持 create、progress、stage。安装由用户在灵感位确认")
        except (ValueError, RuntimeError, OSError, AttributeError) as exc:
            reply.update(ok=False, error=str(exc)[:500])
        _studio_write(self.folder, "reply.json", reply)

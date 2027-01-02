"""Project queries and commands shared by desktop history and workspace settings."""

import os
from pathlib import Path

from ..dependencies import active, base_paths, base_settings


def _selected_paths(paths, original=()):
    roots = base_paths.normalize_workspace_paths(paths)
    if len(roots) != len(paths):
        raise ValueError("工作区不能为空或重复")
    seen = set()
    for path in roots:
        if not os.path.isabs(path) or (path not in original and not os.path.isdir(path)):
            raise ValueError("请选择可用的工作区目录")
        # Preserve the selected spelling. Resolve only for identity comparisons.
        key = os.path.normcase(os.path.realpath(path))
        if key in seen:
            raise ValueError("目标目录已绑定到其他工作区")
        seen.add(key)
    return roots


def _default_root(name):
    if not name or name in {".", ".."} or "/" in name or "\\" in name or os.path.splitdrive(name)[0]:
        raise ValueError("请使用有效的目录名，或选择工作区")
    override = str(base_settings().default_workspaces_dir.value or "")
    base = Path(base_paths.get_default_workspaces_dir(override)).resolve()
    root = base / name
    if root.is_symlink() or root.resolve().parent != base:
        raise ValueError("默认项目目录越界")
    root.mkdir(parents=True, exist_ok=True)
    return str(root)


class ProjectOperations:
    @staticmethod
    def open_window_roots(roots):
        """Only live window bindings, including independent worktrees, active first."""
        unique = {}
        for path in roots:
            if isinstance(path, str) and os.path.isabs(path):
                unique.setdefault(os.path.normcase(os.path.normpath(path)), path)
        return tuple(unique.values())

    def export_bound_project(self, project, output_path):
        root = self.project_root_dirs([project]).get(project, "")
        return self.export_project_archive(project, root, output_path, with_summary=True)

    def import_project_bundle(self, archive):
        """Only restore the staging directory produced by this import; never accept one from a client."""
        from .project_transfer import restore_files

        result = self.import_project_archive(archive) or {}
        project = result.get("project_name") or "导入项目"
        count = result.get("session_count", 0)
        total = result.get("total", count)
        issues = {}
        for key in ("pending", "failed", "file_errors"):
            items = result.get(key) or []
            if items:
                issues[key] = {"count": len(items), "names": [Path(item).name for item in items[:3]]}
        for key in ("missing", "missing_files", "skipped_files"):
            if result.get(key):
                issues[key] = result[key]
        restored = None
        if count and result.get("extract_dir"):
            try:
                override = str(base_settings().default_workspaces_dir.value or "")
                workspace = base_paths.get_default_workspaces_dir(override)
                known_root = self.project_root_dirs([project]).get(project, "")
                restored = restore_files(result, workspace, known_root)
            except Exception:
                # Sessions already committed. Do not retry the import or delete the staged files.
                issues["staged"] = str(result["extract_dir"])
        return {
            "project": project,
            "imported": count,
            "total": total,
            "copies": result.get("copies", 0),
            "issues": issues,
            "restored": restored,
            "status": "empty" if not total else "partial" if issues or count < total else "complete",
        }

    def recover_project_workspace(self, project, expected):
        """Recover only the bound root or an independent worktree of the bound root."""
        from loguru import logger

        roots = self.project_workspaces(project)
        if not roots or not expected:
            return expected
        bound, path = Path(roots[0]), Path(expected)
        if not path.is_absolute() or ".." in path.parts:
            return expected
        main = path.parent.parent if path.parent.name == ".worktrees" else None
        if bound != path and bound != main:
            return expected
        if path.is_dir() or path.is_symlink():
            return expected
        if main is not None and main.is_dir() and not path.parent.is_symlink():
            if bound == path:
                try:
                    self.edit_project_settings(project, project, roots, [str(main), *roots[1:]], workspaces_only=True)
                except Exception as exc:
                    logger.warning(f"[Project] 回落主树写回失败: {exc}")
            return str(main)
        if bound != path:
            return expected
        override = str(base_settings().default_workspaces_dir.value or "")
        for choice in (override, ""):
            base = Path(base_paths.get_default_workspaces_dir(choice)).resolve()
            if path.resolve().is_relative_to(base) and path.resolve() != base:
                path.mkdir(parents=True, exist_ok=True)
                break
        return expected

    def project_metadata(self, names=None):
        return {
            name: {"sessions": row["sessions"], "worktrees": row["worktrees"]}
            for name, row in self.frontend_project_directory(names).items()
        }

    def project_root_dirs(self, names=None):
        repo = active().project_workdir
        names = None if names is None else tuple(dict.fromkeys(names))
        if names is not None and len(names) <= 1:
            paths = {name: repo.get(name) for name in names}
        else:
            all_paths = repo.list_all()
            paths = all_paths if names is None else {name: all_paths.get(name) for name in names}
        return {name: path for name, path in paths.items() if path}

    def openable_project_root(self, project):
        # Only the durable binding can authorize a shell operation.
        root = self.project_root_dirs([project]).get(project)
        if not root:
            return ""
        if not os.path.isabs(root) or not os.path.isdir(root):
            raise FileNotFoundError(project)
        return root

    def match_project(self, name):
        return next((p for p in self.get_projects() if p.casefold() == name.casefold()), None)

    def ensure_project_root(self, project):
        repo = active().project_workdir
        roots = repo.get_workspaces(project)
        if roots:
            return roots[0]
        root = _default_root(project)
        if not repo.set(project, root):
            raise RuntimeError("无法保存工作区")
        return root

    def project_workspaces(self, project):
        return active().project_workdir.get_workspaces(project)

    def bind_new_project(self, project, paths):
        if not project.strip() or self.match_project(project):
            raise ValueError("项目名称已被占用")
        roots = _selected_paths(paths)
        if not roots or not active().project_workdir.set_workspaces(project, roots):
            raise RuntimeError("无法保存工作区")
        return roots[0]

    def edit_project_settings(self, project, name, original, paths, *, workspaces_only=False):
        if not name.strip() or (workspaces_only and (name != project or not paths)):
            raise ValueError("无效的项目设置")
        if self.project_workspaces(project) != original:
            raise ValueError("项目工作区已更改，请重新打开设置")
        changed = paths != original
        if changed:
            if not paths:
                paths = [_default_root(name)]
            paths = _selected_paths(paths, original)
        if name != project:
            saved = self.rename_project(project, name, workspaces=paths if changed else None)
        elif changed:
            saved = active().project_workdir.set_workspaces(project, paths)
        else:
            return ""
        if not saved:
            raise RuntimeError("项目名称已被占用或无法写入项目设置")
        return paths[0] if paths[:1] != original[:1] else ""

    def replace_additional_workspace(self, project, source, target):
        original = self.project_workspaces(project)
        key = os.path.normcase(os.path.normpath(source))
        for index, path in enumerate(original[1:], 1):
            if os.path.normcase(os.path.normpath(path)) == key:
                paths = original.copy()
                paths[index] = target
                self.edit_project_settings(project, project, original, paths, workspaces_only=True)
                return
        raise ValueError("原工作区已变更")

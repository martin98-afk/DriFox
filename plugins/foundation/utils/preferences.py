"""桌面首个插件启动前建立配置镜像。只有主进程执行迁移、凭据处理与保存。"""

from copy import deepcopy
from threading import RLock

from drifox_zero.application import notification
from loguru import logger

from . import app_state


def _items(settings):
    # 同步台账、账号绑定和凭据存储策略由主进程独占。
    return {
        item.key: item
        for item in settings._items()
        if item.group not in {"System", "Patch", "PersonalInfo"}
        and item.name not in {"SecretKdfSalt", "SecretMode", "UseSystemKeyring"}
    }


def _values(items, baseline=None):
    """初始快照完整复制。后续只复制已同步且发生变更的项，避免每次切模型都复制整个目录。"""
    values = {}
    for key, item in items.items():
        if baseline is not None and key not in baseline:
            continue
        value = item.serialize()
        if baseline is None or value != baseline[key]:
            values[key] = deepcopy(value)
    return values


class _Owner:
    """按键做乐观并发检查。序号用于丢弃比同步回执更晚到达的旧通知。"""

    def __init__(self, settings, notify):
        self.settings = settings
        self.items = _items(settings)
        self.notify = notify
        self.version = 0
        self.values = _values(self.items)
        self.lock = RLock()
        self.changed = {}
        # 选模型/切智能体可以先改变运行态、稍后保存。弱订阅只随当前镜像存活。
        self.models = {k: item for k, item in self.items.items() if item.group == "LLM"}
        for item in self.models.values():
            item.valueChanged.connect(self._model_changed)

    def _model_changed(self):
        if self.settings._owner is self and not self.settings._suppress_save_reason:
            self.publish(self.models)

    def publish(self, items=None):
        with self.lock:
            delta = _values(items or self.items, self.values)
            if not delta:
                return
            self.values.update(delta)
            self.version += 1
            self.changed.update(dict.fromkeys(delta, self.version))
            try:
                self.notify(self.version, delta)
            except ConnectionError, OSError, PermissionError, RuntimeError:
                if self.settings._owner is self:
                    self.settings._owner = None
                    logger.debug("[Settings] 执行进程已断开，停止配置通知")

    def snapshot(self):
        with self.lock:
            return self.version, self.values.copy()

    def commit(self, patch):
        # 与主进程加载和云合并串行，避免校验通过后正好进入重载保护期。
        with self.settings._save_lock:
            if self.settings._owner is not self:
                raise RuntimeError("配置连接已失效")
            return self._commit_locked(patch)

    def _commit_locked(self, patch):
        if self.settings._suppress_save_reason or self.settings._closing_down:
            raise RuntimeError("配置正在同步或关闭，暂时无法提交")
        # 只允许镜像内的配置项。主进程有更新时保留新值，回执将校正旧副本。
        if not patch.keys() <= self.items.keys():
            raise ValueError("未知配置项")
        with self.lock:
            edits = []
            for key, (revision, value) in patch.items():
                item = self.items[key]
                if self.changed.get(key, 0) <= revision <= self.version and item.serialize() == self.values[key]:
                    # 先反序列化整批，再应用，避免某一项无效时只更新一半。
                    edits.append((item, item.validator.correct(item.serializer.deserialize(value))))
            with self.settings.suppress_save("preference-commit"):
                for item, value in edits:
                    item.value = value
        if edits:
            self.settings.save()
        else:
            self.publish()
        with self.lock:
            return self.version, {key: self.values[key] for key in patch}


def open_owner(notify):
    from .config import Settings

    settings = Settings.get_instance()
    owner = _Owner(settings, notify)
    settings._owner = owner
    return dict(initial=owner.snapshot(), commit=owner.commit, snapshot=owner.snapshot, state=app_state._commit)


class _Replica:
    def __init__(self, settings):
        self.settings = settings
        self.items = _items(settings)
        self.remote = {}
        self.revisions = {}
        self.base = {}
        self.lock = RLock()

    def apply(self, version, values, *, full=False):
        with self.lock:
            # 回执可能先于较早的通知到达。按键比较，不能丢弃其它键的更新。
            with self.settings.suppress_save("preference-replay"):
                for key, value in values.items():
                    previous = self.revisions.get(key, -1)
                    if key not in self.items or version < previous or (version == previous and not full):
                        continue
                    item = self.items[key]
                    # 主题由前端插件动态注册，执行进程不能用自己的默认列表否决主进程的选择。
                    if item is self.settings.ui_theme_style and value and value not in item.options:
                        item.options.append(value)
                    item.deserializeFrom(value)
                    self.revisions[key] = version
                    self.base[key] = deepcopy(item.serialize())
                self.settings.theme = self.settings.themeMode.value

    def save(self):
        with self.lock:
            changes = _values(self.items, self.base)
            patch = {key: (self.revisions[key], value) for key, value in changes.items()}
        if patch:
            self.apply(*self.remote["commit"](patch), full=True)


def bind_worker(connect):
    from .app_paths import get_app_data_dir
    from .config import Settings, config_items

    settings = Settings._instance or Settings()
    settings.file = get_app_data_dir() / "app.config"
    replica = _Replica(settings)
    settings._replica = replica
    replica.remote = connect(notification(replica.apply))
    app_state._submit = replica.remote["state"]
    replica.apply(*replica.remote["initial"], full=True)
    config_items.qconfig.bind(settings)
    Settings._config_loaded = True

# -*- coding: utf-8 -*-
"""
全局配置管理

使用单例模式管理全局配置，包括：
- LLM 模型配置（API URL、模型名称、认证方式）
- 界面配置（主题、字体）
- 用户偏好配置

配置持久化到 JSON 文件。
"""

import atexit
import os
import threading
from copy import deepcopy
from contextlib import contextmanager
from enum import Enum
from typing import Any, Callable, List

import orjson as json
from loguru import logger

from . import config_items
from .file_transaction import exclusive, replace_bytes, stamp
from .secret_store import MODE_KEYRING, MODE_NONE, MODE_PASSWORD

ConfigSerializer = config_items.ConfigSerializer


class PatchPlatform(Enum):
    GITHUB = "github"
    GITCODE = "gitcode"


class ListDictValidator(config_items.ConfigValidator):
    def correct(self, value):
        if isinstance(value, list):
            return value
        return []


class ProviderListValidator(config_items.ConfigValidator):
    """配置加载、云端回填和本机编辑共用同一模型目录规则。"""

    def correct(self, value):
        if not value:
            return value
        from ..dependencies import provider_profiles

        return provider_profiles.clean_provider_lists(value)


class OptionalFolderPathValidator(config_items.ConfigValidator):
    """可空目录路径：空 = 用内置默认；非空时按存在性校验，但**不自动建目录**。

    校验目录时只读，不创建目录。配置可能
    随云同步落到另一台机器，加载时就地建目录会在别人的盘符上造出一堆空目录。
    路径失效时不改值（保留用户设置），运行时由 get_default_workspaces_dir()
    回退内置默认。
    """

    def validate(self, value):
        text = str(value or "").strip()
        if not text:
            return True
        try:
            return os.path.isdir(os.path.expanduser(text))
        except OSError:
            return False

    def correct(self, value):
        return str(value or "").strip()


# 配置迁移注册表（P0-7）：启动时由 Settings._run_migrations 串行执行。
#
# 契约：每项签名 ``(instance) -> bool``，返回「是否已改动配置」；落盘由各迁移项
# 自行负责（通常是「构造新值 → 比较 → 有变化才 save」）。单项抛异常被隔离，
# 不中断启动，后续迁移继续。
#
# 新增迁移：追加到列表尾部（顺序敏感——后面的迁移可能依赖前面已完成的形态）。
# 条目写成模块级转发函数而非 lambda：`__name__` 可用于日志定位，且**运行期**
# 解析 Settings 属性，测试 monkeypatch 类方法后注册表条目同样失效，隔离手段有效。


def _migrate_saved_providers_entry(instance) -> bool:
    """注册表首项：服务商配置 config_id 迁移（原 get_instance 裸调用项）"""
    return Settings._migrate_saved_providers(instance)


def _migrate_remove_opencode_free_provider_entry(instance) -> bool:
    """注册表次项：移除内置注入的「opencode免费模型」配置（免费模型已下线）。

    OpenCode 免费模型不可用后，旧的自动注入逻辑已删除；存量用户配置里
    仍留有自动注入的条目（name="opencode免费模型"），保留只会让用户在模型
    选择器里选中后请求 403。一次性清理：
    - 删除 saved_providers 中 name 完全匹配的条目；
    - llm_selected_model 指向被删条目时置空（加载链回退首项）；
    - 同步清理 _cipher_backup 中对应的孤儿密文（密码模式下）。
    用户自建/改名的 OpenCode Zen/Go 配置一律不受影响。
    """
    return Settings._migrate_remove_opencode_free_provider(instance)


def _migrate_theme_mode(instance) -> bool:
    """外观模式：旧版只有布尔 LightMode，升级时按当前值固化 ThemeMode。

    全新安装（配置文件里没有 UI.LightMode）不迁移，保留默认 auto —— 新用户
    开箱跟随系统；老用户则保持升级前的深浅，不会突然变色。
    """
    path = getattr(instance, "file", None)
    if path is None or not path.exists():
        return False
    try:
        import orjson as json

        raw = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return False
    ui = raw.get("UI") or {}
    if "ThemeMode" in ui or "LightMode" not in ui:
        return False
    mode = "light" if ui.get("LightMode") else "dark"
    instance.ui_theme_mode.value = mode
    instance.save()
    logger.info(f"[配置迁移] 外观模式：LightMode={ui.get('LightMode')} → ThemeMode={mode}")
    return True


def _migrate_theme_mode_entry(instance) -> bool:
    """注册表末项：布尔深浅 → 三态外观模式（默认 auto 仅对新安装生效）"""
    return _migrate_theme_mode(instance)


_LEGACY_TITLE_GEN_CONFIG_KEY = ("LLM", "TitleGenDefaultModel")
_TITLE_GEN_PLUGIN_NAME = "system-title-generator"
_TITLE_GEN_MODEL_KEY = "title_model"


def _migrate_title_gen_default_model(instance) -> bool:
    """旧全局标题生成模型 → system-title-generator 插件设置（一次性）。

    值为空或插件已配置时不迁移；写入成功后由 instance.save() 全量回写，
    旧键因不再是 ConfigItem 而自然消失。迁移失败不阻断启动。
    """
    path = getattr(instance, "file", None)
    if path is None or not path.exists():
        return False
    try:
        import orjson as json

        raw = json.loads(path.read_text(encoding="utf-8"))
        legacy = str((raw.get("LLM") or {}).get("TitleGenDefaultModel") or "").strip()
        if not legacy:
            return False
        from ..dependencies import plugin_config_store

        store = plugin_config_store.PluginConfigStore()
        if str(store.get(_TITLE_GEN_PLUGIN_NAME, _TITLE_GEN_MODEL_KEY) or "").strip():
            return False
        if not store.set_values(_TITLE_GEN_PLUGIN_NAME, {_TITLE_GEN_MODEL_KEY: legacy}):
            return False
        instance.save()
        logger.info(f"[配置迁移] 标题生成默认模型已迁入 {_TITLE_GEN_PLUGIN_NAME}.{_TITLE_GEN_MODEL_KEY}")
        return True
    except Exception:
        logger.exception("[配置迁移] 标题生成默认模型迁移失败（已跳过）")
        return False


_MIGRATIONS: List[Callable[[Any], bool]] = [
    _migrate_saved_providers_entry,
    _migrate_remove_opencode_free_provider_entry,
    _migrate_theme_mode_entry,
    _migrate_title_gen_default_model,
]


# 各深浅模式的默认主题（切模式且该模式没有用户记忆时的落点）。
# 这是全仓唯一的主题名字面量来源：ui_theme_style 的默认值、theme_mode 的
# 模式切换都引用这里，别再散落到各处。
DEFAULT_LIGHT_THEME = "lumia"
DEFAULT_DARK_THEME = "true-black"


class Settings(config_items.QConfig):
    _instance = None
    _suppress_since: float | None = None
    _owner = None
    _replica = None
    _baseline = None
    # 类级别关闭标志 — 一旦设置，任何实例的 save() 都会跳过
    _closing_down = False
    # 进程内写盘互斥：token 刷新（同步后台线程）与主线程 UI 可能并发 save，
    # 整文件覆盖非原子，交错写会丢一方变更甚至写坏 JSON；
    _save_lock = threading.RLock()
    # 配置是否成功从文件加载（用于外部判断默认值与实际值的区别）
    _config_loaded = False

    def __new__(cls):
        if cls._instance is None:
            cls._instance = super().__new__(cls)
            # 密钥模式运行时状态（见 secret_mode / _apply_secret_mode）
            cls._instance._unlock_prompt_claimed = False
            cls._instance._secrets_locked = False  # 密码模式下密钥未解锁
            cls._instance._cipher_backup = {}  # config_id → 密文（locked 期间落盘回写用）
            cls._instance._secret_password = ""  # 本次会话已解锁的密码（仅内存）
            cls._instance._provider_vault_ciphertext = ""  # 最近同步到的云端服务商密钥包
            cls._instance._pending_cloud_secret_mode = ""  # 等用户验证密码后采用的云端密钥模式
            cls._instance._pending_cloud_provider_records = None  # 解锁后应用首轮云端供应商配置
            # 云同步合并写盘期间的落盘保护：合并结果由后台线程直接写文件，
            # 此刻内存还是合并前的旧值。这段窗口里任何 save() 都会用旧内存态
            # 整文件覆盖磁盘上的合并结果（真实事故：合并后 21 秒被插件迁移的
            # save() 覆盖，云端配置项全丢）。置位期间 save() 改为丢弃本次写入。
            cls._instance._suppress_save_reason = ""
        return cls._instance

    @contextmanager
    def suppress_save(self, reason: str = ""):
        """在 with 块内丢弃 save() 写入（用于同步合并写盘与内存重载之间的窗口）。

        合并由后台线程直接写文件，Settings 内存要到主线程重载时才跟上。这段
        窗口里任何 save() 都会把旧内存态整文件写回，覆盖掉刚合并的云端配置。
        嵌套调用安全：内层结束后恢复到外层的原因，全部退出才真正解除。
        """
        prev = getattr(self, "_suppress_save_reason", "")
        self._suppress_save_reason = reason or prev or "sync-merge"
        try:
            yield
        finally:
            self._suppress_save_reason = prev

    @classmethod
    def _set_closing_down(cls):
        """设置关闭标志，阻止所有后续写入"""
        cls._closing_down = True
        if cls._instance is not None:
            cls._instance._closing = True

    @classmethod
    def get_instance(cls):
        """获取配置实例（单例模式）"""
        if cls._instance is None:
            cls._instance = cls()
            # 配置文件路径：使用数据目录
            from .app_paths import get_app_data_dir

            app_data_dir = get_app_data_dir()
            cls._instance.file = app_data_dir / "app.config"
            try:
                # 在加载配置前先扩展主题选项验证器，防止保存的主题被拒绝
                # 注意：此时 PluginManager 可能未初始化，只能加载系统主题
                # 所以要把已保存的主题值也加入验证器，避免被拒绝重置
                cls._extend_theme_validator_before_load()
                cls._instance.load()
                cls._config_loaded = True  # 标记配置成功加载
                # 迁移旧格式配置（注册表串行执行，单项失败不中断启动）
                cls._run_migrations(cls._instance)
            except Exception:
                logger.exception("无法加载配置文件")
                cls._config_loaded = False

            config_items.qconfig.bind(cls._instance)

            # 必须在 load 之后（拿到磁盘条目表）、qconfig 接管之后（信号链就绪）。
            try:
                cls._bind_sync_recorder(cls._instance)
            except Exception:
                logger.debug("同步记账器绑定失败，云同步将退化为纯 union 合并", exc_info=True)
        return cls._instance

    @classmethod
    def _bind_sync_recorder(cls, instance) -> None:
        """把云同步的条目记账器接到 Settings 上（进程启动早期，早于 ConfigSync.enable）。

        不绑的后果：enable() 之前用户改的每一项配置都只落盘、不打 Lamport 时间戳，
        条目在 SyncMeta 里仍指向旧值指纹。随后合并时云端上次会话上传的那份
        「更高 t 的旧内容」会赢得 LWW，本地改动被静默回滚（实测：切好的主题被刷回）。

        记账器是全局单例，此处绑定后 enable() 里的 bind_settings 直接复用。
        """
        from ..dependencies import meta_recorder

        meta_recorder.bind_settings(instance)

    # ── 配置迁移基建（P0-7） ────────────────────────────────
    #
    # 注册表 `_MIGRATIONS` 定义在模块级（本类之前）。契约：迁移函数签名
    # ``(instance) -> bool``，返回「是否已改动配置」；落盘由各迁移项自行负责。

    @classmethod
    def _run_migrations(cls, instance) -> bool:
        """串行执行全部注册迁移，返回「是否有任一迁移改动了配置」。

        单项异常被吞并记录：迁移失败不应阻断启动（用户仍能用旧配置打开软件），
        后续迁移继续执行。
        """
        changed = False
        for migrate in _MIGRATIONS:
            try:
                if migrate(instance):
                    changed = True
            except Exception:
                logger.exception(f"配置迁移失败（已跳过）: {getattr(migrate, '__name__', migrate)}")
        return changed

    @classmethod
    def _migrate_saved_providers(cls, instance) -> bool:
        """迁移旧格式的服务商配置：键统一为 apikey 的稳定 hash（替代旧 uuid）。

        - 旧格式 1（provider_name 为键）→ 新格式
        - 旧格式 2（uuid 为键但 value 内缺 config_id 字段）→ 补齐 config_id，
          并把 key 重映射为 apikey hash（与 value 内一致）
        - 同 apikey 的重复条目：合并为 1 条（dict 顺序中后写入者胜出）

        Returns:
            True = 配置被改动并已落盘；False = 无需改动（含被跳过的情形）。
        """
        saved_providers = instance.llm_saved_providers.value
        if not saved_providers or not isinstance(saved_providers, dict):
            return False
        # 密码模式未解锁：API_KEY 仍是密文（AES-GCM nonce 随机 → 密文每次不同），
        # 此时按 hash 重算 config_id 会让 id 每次启动漂移，导致服务商条目与
        # 已选模型映射错乱 → 整段跳过，解锁后由 unlock_secrets 补跑。
        if getattr(instance, "secrets_locked", False):
            logger.info("[_migrate_saved_providers] 密钥未解锁，跳过 config_id 重算")
            return False

        from ..dependencies import provider_profiles

        new_saved_providers: dict = {}
        old_to_new: dict = {}

        for old_key, info in saved_providers.items():
            if not isinstance(info, dict):
                info = {}
            # 构造临时表项走 apply_provider_save：
            #   1) 计算新 hash；2) 合并同 apikey 重复条目；3) 写入 config_id 字段
            # 来自云端、尚未填写本机密钥的同 URL 供应商不能按空密钥合并。
            if (str(old_key).startswith("pending-") and info.get("config_id") == old_key
                    and not info.get("API_KEY")):
                new_saved_providers[old_key] = dict(info)
                old_to_new[old_key] = old_key
                continue
            existing_id = str(info.get("config_id") or old_key).strip()
            if existing_id and info.get("config_id"):
                new_saved_providers[existing_id] = {**info, "config_id": existing_id}
                old_to_new[old_key] = existing_id
                continue
            # 旧数据没有 config_id 时，才按兼容规则生成稳定 ID。
            tmp_info = dict(info)
            tmp_info.pop("config_id", None)
            new_key = provider_profiles.apply_provider_save(new_saved_providers, tmp_info, info.get("provider_name", old_key))
            old_to_new[old_key] = new_key

        # 没变化就别动磁盘
        if new_saved_providers.keys() == saved_providers.keys() and all(
            isinstance(v, dict) and v.get("config_id") == k for k, v in new_saved_providers.items()
        ):
            return False

        instance.llm_saved_providers.value = new_saved_providers
        # 同步更新已选模型：旧 key → 新 key
        selected = instance.llm_selected_model.value
        if selected and selected in old_to_new:
            instance.llm_selected_model.value = old_to_new[selected]
        instance.save()
        logger.info(
            f"已迁移 {len(saved_providers)} 个服务商配置到 apikey hash 格式 （合并后 {len(new_saved_providers)} 条）"
        )
        return True

    @classmethod
    def _migrate_remove_opencode_free_provider(cls, instance) -> bool:
        """移除内置注入的「opencode免费模型」服务商配置（OpenCode 免费模型已下线）。

        - 按 name 精确匹配删除（用户改名/自建配置不受影响）；
        - llm_selected_model 指向被删条目时置空，避免选中已删除的服务商；
        - 密码模式：同步清理 _cipher_backup 中对应孤儿密文。
        """
        saved_providers = instance.llm_saved_providers.value
        if not saved_providers or not isinstance(saved_providers, dict):
            return False

        removed_ids = {
            str(cfg_id)
            for cfg_id, info in saved_providers.items()
            if isinstance(info, dict) and info.get("name") == "opencode免费模型"
        }
        if not removed_ids:
            return False

        instance.llm_saved_providers.value = {k: v for k, v in saved_providers.items() if str(k) not in removed_ids}
        selected = instance.llm_selected_model.value
        if selected and str(selected) in removed_ids:
            instance.llm_selected_model.value = ""
        backup = getattr(instance, "_cipher_backup", None)
        if isinstance(backup, dict):
            for cfg_id in removed_ids:
                backup.pop(cfg_id, None)
        instance.save()
        logger.info(f"已移除内置「opencode免费模型」服务商配置 {len(removed_ids)} 条（免费模型已下线）")
        return True

    @classmethod
    def _extend_theme_validator_before_load(cls):
        """加载配置前扩展主题验证器，确保已保存的主题不会被拒绝

        此时 PluginManager 可能未初始化，只能获取系统/内置主题。
        通过直接读取配置文件中的已保存主题值，将其也加入验证器列表，
        避免 load() 时验证器拒绝未知的插件主题 ID 并重置为默认值。
        """
        try:
            themes = list(cls._instance.ui_theme_style.validator.options)

            # 直接在文件中读取已保存的主题值（不触发 load 的验证）
            if cls._instance.file and cls._instance.file.exists():
                try:
                    raw = cls._instance.file.read_text(encoding="utf-8")
                    import orjson as json

                    data = json.loads(raw)
                    saved_theme = data.get("UI", {}).get("ThemeStyle")
                    if saved_theme and saved_theme not in themes:
                        themes.append(saved_theme)  # 临时加入，防止 load 时被拒绝
                except Exception:
                    pass

            cls._instance.ui_theme_style.validator.__init__(themes)
        except Exception as e:
            import logging

            logging.warning(f"[_extend_theme_validator_before_load] failed: {e}")

    def set(self, item, value, save=False, copy=True):
        """set the value of config item

        Parameters
        ----------
        item: ConfigItem
            config item

        value:
            the new value of config item

        save: bool
            whether to save the change to config file

        copy: bool
            whether to deep copy the new value
        """
        # 值未变化时不触发信号或写盘
        if item.value == value:
            return

        # deepcopy new value
        try:
            item.value = deepcopy(value) if copy else value
        except Exception:
            item.value = value

        if save:
            self.save()

        if item.restart:
            self._cfg.appRestartSig.emit()

        if item is self._cfg.themeMode:
            self.theme = value
            self._cfg.themeChanged.emit(value)

        if item is self._cfg.themeColor:
            self._cfg.themeColorChanged.emit(value)

    def local_cloud_binding(self) -> bool | None:
        """只由绑定/断开流程写入。旧版无独立标志，沿用 app.config。"""
        try:
            raw = self.file.with_name(".repo-connected").read_bytes()
        except FileNotFoundError:
            return None
        except OSError:
            logger.warning("[Settings] 无法读取本机云同步绑定标志，暂停自动恢复")
            return False
        return raw == b"1"

    @classmethod
    @contextmanager
    def write_transaction(cls, path):
        """独立 CLI、同步任务和桌面共用同一把锁。锁文件不会随配置原子替换。"""
        path.parent.mkdir(parents=True, exist_ok=True)
        with cls._save_lock, exclusive(path.with_suffix(".config.lock")):
            yield

    def _external_changes(self, current):
        # 独立进程可能在本次加载之后写入。保持按配置项合并，直至显式重载。
        if not self._baseline or self._baseline[0] != self.file:
            return None
        _, revision, previous = self._baseline
        if stamp(self.file) == revision or not self.file.is_file():
            return None
        latest = json.loads(self.file.read_bytes())
        if not isinstance(latest, dict):
            raise ValueError("app.config 需要对象")
        # 凭据存储模式和服务商内容必须作为整体处理，不能跨模式拼接。
        credentials = (("General", "SecretMode"), ("General", "SecretKdfSalt"), ("LLM", "SavedProviders"))
        editing = any(current[g][k] != previous[g][k] for g, k in credentials)
        if editing and (latest.get("General") or {}).get("SecretMode") != previous["General"]["SecretMode"]:
            raise RuntimeError("凭据存储模式已更改，请重新加载配置")
        for group, values in current.items():
            for key, value in values.items():
                if value != previous[group][key] or (editing and (group, key) in credentials):
                    latest.setdefault(group, {})[key] = value
        return latest, editing

    def save(self):
        """save config - 关闭时不写入磁盘，防止覆盖用户粘贴的配置"""
        # 三层防护：类级别关闭标志 | 实例级别关闭标志 | app 正在退出
        if Settings._closing_down:
            return
        if getattr(self, "_closing", False):
            return
        # 云同步合并写盘期间：内存是合并前旧值，此刻落盘会覆盖磁盘上的合并
        # 结果。丢弃本次写入（值仍在内存，合并后的重载会以磁盘为准覆盖回来）。
        _suppress = getattr(self, "_suppress_save_reason", "")
        if _suppress:
            logger.debug(f"[Settings] 同步合并写盘期间跳过一次保存: {_suppress}")
            return
        if self._replica is not None:
            self._replica.save()
            return
        with self.write_transaction(self.file):
            if self._suppress_save_reason:
                return
            # toDict() 内层值与 item.value 共享引用，必须深拷贝后剥钥，
            # 否则会污染内存态导致 UI 回显 / API 请求丢 key
            logical = deepcopy(self.toDict())
            external = self._external_changes(logical)
            data, process_secrets = external if external else (deepcopy(logical), True)
            # 绑定状态由独立标记决定。
            bound = self.local_cloud_binding()
            if bound is not None:
                data.setdefault("PersonalInfo", {})["RepoConnected"] = bound
            # 本机模型选择不进 app.config：真源在 cache/app_state.json
            # （LLM.SelectedModel 只表示本机上次选的服务商，不该随云同步跨设备）
            try:
                from .app_state import set as _state_set

                selected = logical["LLM"]["SelectedModel"]
                previous = self._baseline[2] if self._baseline and self._baseline[0] == self.file else None
                if previous is None or previous["LLM"]["SelectedModel"] != selected:
                    _state_set("selected_model", str(selected or ""))
            except Exception:
                logger.debug("[Settings] 本机模型选择写缓存失败", exc_info=True)
            _llm = data.get("LLM")
            if isinstance(_llm, dict):
                _llm.pop("SelectedModel", None)
            # 同步元数据以记账器为准：内存里的 System.SyncMeta 是启动时快照，
            # 记账器每次 tick 只更新自身状态、不回写 ConfigItem，直接用 toDict()
            # 落盘会把条目表回滚到旧版本（本地刚改的值仍配着旧 t，下一次合并必
            # 被远端更高 t 的旧内容覆盖，表现为「改完过一阵自己变回去」）。
            try:
                from ..dependencies import meta_recorder

                _rec = meta_recorder.get_bound_recorder()
                if _rec is not None:
                    _sys = data.get("System")
                    if not isinstance(_sys, dict):
                        _sys = {}
                        data["System"] = _sys
                    _sys["SyncMeta"] = _rec.dump()
            except Exception:
                logger.debug("[Settings] 同步元数据落盘失败，沿用内存值", exc_info=True)
            mode = str(self.secret_mode.value or MODE_KEYRING)
            if process_secrets and mode != MODE_NONE:
                try:
                    from .secret_store import SecretStore, seal_secrets, strip_secrets

                    if mode == MODE_PASSWORD:
                        # 首次下载后即使取消解锁或离线重启，也能从本机密文恢复。
                        if bound and self._provider_vault_ciphertext:
                            data.setdefault("System", {})["PendingProviderKeys"] = self._provider_vault_ciphertext
                        # 密码模式：明文加密落盘；locked 期间用备份密文原样回写。
                        # 备份 = 磁盘现有密文 ∪ 内存备份：内存备份可能不完整
                        # （切模式 / 跨设备同步后的中间态），只靠它会在缺密码时
                        # 无处可取，最终把已有密钥置空。磁盘值是最后一道保险。
                        seal_secrets(
                            data,
                            self._secret_password,
                            self._disk_cipher_backup() | dict(self._cipher_backup),
                            kdf_salt=self._password_kdf_salt(),
                        )
                    else:
                        strip_secrets(data, SecretStore(), mode=mode)
                except Exception:
                    if mode == MODE_PASSWORD:
                        logger.exception("[SecretStore] 密钥加密失败，保留原文件")
                        raise
                    logger.exception("[SecretStore] 密钥剥出失败，本次按明文落盘")
            replace_bytes(self.file, json.dumps(data, option=json.OPT_INDENT_2))
            self._baseline = (self.file, None if external else stamp(self.file), logical)
        if self._owner is not None:
            self._owner.publish()

    def load(self):
        """load config，加载后按 secret_mode 回填服务商 API_KEY。

        必须在 _migrate_saved_providers（get_instance 中紧随 load 调用）之前
        完成：config_id 是 (API_URL, API_KEY) 的 hash，回填晚了会算错 hash。
        """
        if self._replica is not None:
            self._replica.apply(*self._replica.remote["snapshot"](), full=True)
            return
        self.clear_pending_cloud_keys()
        # 反序列化期间的服务商记录尚未回填密钥，不向执行进程发送中间态。
        with self.suppress_save("preference-load"), self.write_transaction(self.file):
            super().load()
            revision = stamp(self.file)
        self._baseline = None
        bound = self.local_cloud_binding()
        if bound is not None:
            self.personal_cloud_connected.value = bound
        try:
            self._migrate_secret_mode()
            self._apply_secret_mode()
            if bound and self.secret_mode.value == MODE_PASSWORD:
                from .secret_store import is_ciphertext

                raw = json.loads(self.file.read_bytes())
                blob = (raw.get("System") or {}).get("PendingProviderKeys")
                if blob and is_ciphertext(blob):
                    self._provider_vault_ciphertext = blob
                    self._pending_cloud_provider_records = self.llm_saved_providers.value
                    self._secrets_locked = True
        except Exception:
            logger.exception("[SecretStore] 密钥回填失败，按文件值继续")
        self._load_local_state_items()
        if self._baseline is None:
            self._baseline = (self.file, revision, deepcopy(self.toDict()))
        if self._owner is not None:
            self._owner.publish()

    def _load_local_state_items(self) -> None:
        """设备本地态配置项：真源在缓存目录，app.config 里的值只用于首次迁移。

        迁移规则：缓存里还没有该 key 时，取 app.config 的旧值一次性迁入
        （升级前的选择不丢）；此后一律以缓存为准，忽略配置文件里的残留值。
        """
        try:
            from .app_state import get as _state_get, set as _state_set
        except Exception:
            return
        item = self.llm_selected_model
        try:
            saved = _state_get("selected_model", None)
            if saved is None:
                saved = str(item.value or "")
                if saved:
                    _state_set("selected_model", saved)
            item.value = str(saved or "")
        except Exception:
            logger.debug("[Settings] 本机模型选择读缓存失败，沿用配置文件值", exc_info=True)

    def _recover_flat_secrets_from_keyring(self):
        """一次性回迁：v0.5.11 keyring 化误剥的扁平 token 从凭证库迁回 app.config。

        恢复旧版曾迁入系统凭据库的 GitHub Token。
        """
        from .secret_store import LEGACY_FLAT_ACCOUNTS, SecretStore

        store = SecretStore()
        recovered = False
        for account in LEGACY_FLAT_ACCOUNTS:
            back = store.get(account)
            if not back:
                continue
            item = {
                "github/patch_token": self.github_token,
            }.get(account)
            if item is not None and not str(item.value or ""):
                item.value = back
                recovered = True
            store.delete(account)
        if recovered:
            self.save()
            logger.info("[SecretStore] 已从凭证库回迁扁平 token 至 app.config")

    # ── 密钥加密模式：keyring（本机凭证库）/ password（密码加密）/ none（明文） ──

    def _migrate_secret_mode(self):
        """旧布尔项 UseSystemKeyring → 新模式项 SecretMode（一次性迁移）。

        文件已存在 SecretMode 则以文件为准；缺失时按旧布尔项推导并落盘固化，
        保证老用户升级后行为不变（关闭过 keyring 的仍是明文模式）。
        """
        if self.secret_mode.value not in (MODE_KEYRING, MODE_PASSWORD, MODE_NONE):
            self.secret_mode.value = MODE_KEYRING
        if self._file_has_secret_mode():
            return
        self.secret_mode.value = MODE_NONE if self.use_system_keyring.value is False else MODE_KEYRING
        self.save()

    def _file_has_secret_mode(self) -> bool:
        """配置文件原始 JSON 中是否已存在 General.SecretMode 键"""
        try:
            with open(self.file, "rb") as f:
                raw = json.loads(f.read() or b"{}")
        except Exception:
            return False
        return "SecretMode" in (raw.get("General") or {})

    def _apply_secret_mode(self):
        """按 secret_mode 回填密钥（load 与解锁后复用同一入口）"""
        mode = str(self.secret_mode.value or MODE_KEYRING)
        self._secrets_locked = False
        if mode == MODE_NONE:
            return
        from .secret_store import (
            MASTER_PASSWORD_ACCOUNT,
            SecretStore,
            collect_ciphertexts,
            unwrap_secrets,
        )

        store = SecretStore()
        # toDict(serialize=False) 外壳是新 dict、内层是 item.value 原引用，
        # unwrap_secrets 就地改内层即写回内存态（仅对 dict 类 value 有效）
        data = self.toDict(serialize=False)
        if mode == MODE_PASSWORD:
            password = store.get(MASTER_PASSWORD_ACCOUNT)
            self._secret_password = password
            # 解密前先备份密文：解密失败会置空，落盘靠这份备份原样回写
            self._cipher_backup = collect_ciphertexts(data)
            unwrap_secrets(data, store, mode=mode, password=password)
            self._secrets_locked = self._has_locked_cipher()
            if self._secrets_locked:
                logger.info("[SecretStore] 密码模式：本机无记住的密码或解密失败，等待用户解锁")
            else:
                # 自动解锁成功（本机记住的密码可用）：备份密文只在 locked 期间用于
                # 原样回写，解锁后留着会让「是否存在未解密密文」的判断失准 —— 设置卡
                # 据此显示「等待解锁」，表现为每次启动都误报未解锁（明文实际已就绪）。
                self._cipher_backup = {}
            return
        unwrap_secrets(data, store, mode=mode)
        self._recover_flat_secrets_from_keyring()

    def _has_locked_cipher(self) -> bool:
        """是否存在「有密文备份但内存为空」的条目（即未解开的密钥）"""
        if not self._cipher_backup:
            return False
        saved = self.llm_saved_providers.value
        if not isinstance(saved, dict):
            return False
        for cfg_id in self._cipher_backup:
            info = saved.get(cfg_id)
            if isinstance(info, dict) and not str(info.get("API_KEY") or ""):
                return True
        return False

    def _disk_cipher_backup(self) -> dict[str, str]:
        """磁盘文件里现存的密文（config_id → 密文），作为落盘时的最后兜底。

        内存的 ``_cipher_backup`` 只在 load 读到密文时才填充；切模式、跨设备
        同步等中间态下它可能为空，此刻若既无密码又无备份，密钥就无处可取。
        磁盘值不依赖内存状态，始终可用。
        """
        try:
            with open(self.file, encoding="utf-8") as f:
                raw = json.loads(f.read())
        except Exception:
            return {}
        from .secret_store import collect_ciphertexts

        return collect_ciphertexts(raw)

    def _password_kdf_salt(self) -> str:
        """密码模式批量 KDF salt（持久化复用，避免每次保存重复付 scrypt；nonce 仍每次随机）"""
        value = str(self.secret_kdf_salt.value or "")
        if not value:
            import secrets

            value = secrets.token_hex(16)
            self.secret_kdf_salt.value = value
        return value

    @property
    def secrets_locked(self) -> bool:
        """密码模式下密钥是否未解锁（True 时应提示用户输入密码）"""
        return bool(self._secrets_locked)

    def clear_pending_cloud_keys(self):
        self._provider_vault_ciphertext = ""
        self._pending_cloud_secret_mode = ""
        self._pending_cloud_provider_records = None
        self._secrets_locked = bool(self._cipher_backup)
        self._unlock_prompt_claimed = False

    def verify_secret_password(self, password: str) -> bool:
        """校验密码能否解开本机密文或最近下载的云端服务商密钥包。"""
        import json as _json

        from .secret_store import decrypt_secret

        for token in self._cipher_backup.values():
            try:
                decrypt_secret(token, password)
            except Exception:
                return False
        cloud_vault = str(getattr(self, "_provider_vault_ciphertext", "") or "")
        if cloud_vault:
            try:
                from ..dependencies import provider_vault

                data = _json.loads(decrypt_secret(cloud_vault, password))
                keys = data[provider_vault.VAULT]
                if not isinstance(keys, dict) or not all(isinstance(v, str) and v for v in keys.values()):
                    return False
            except Exception:
                return False
        return True

    def unlock_secrets(self, password: str) -> bool:
        """用密码解锁密钥：成功则回填明文、清除 locked，返回 True"""
        if not self.verify_secret_password(password):
            return False
        from .secret_store import SecretStore, is_ciphertext, unwrap_secrets

        # locked 期间内存里是空值（密文只留在 _cipher_backup），先把密文填回
        # 内存再解密，否则 unwrap 对空值无动作、解锁后仍拿不到明文
        saved = deepcopy(self.llm_saved_providers.value or {})
        for cfg_id, token in self._cipher_backup.items():
            info = saved.get(cfg_id)
            if isinstance(info, dict) and not info.get("API_KEY"):
                info["API_KEY"] = token
        unwrap_secrets({"LLM": {"SavedProviders": saved}}, SecretStore(), mode=MODE_PASSWORD, password=password)
        pending_mode = self._pending_cloud_secret_mode
        pending_providers = self._pending_cloud_provider_records
        if isinstance(pending_providers, dict):
            try:
                from ..dependencies import provider_vault
                from ..dependencies import repository
                from .secret_store import decrypt_secret

                records = deepcopy(pending_providers)
                # 跨设备残留的密文占位不是可用密钥：先清掉，让云端密钥包回填，
                # 云端没有该条时 restore_providers 会保留本机刚解出的明文。
                for info in records.values():
                    if isinstance(info, dict) and is_ciphertext(info.get("API_KEY")):
                        info.pop("API_KEY", None)
                if self._provider_vault_ciphertext:
                    cloud_keys = json.loads(decrypt_secret(self._provider_vault_ciphertext, password))[provider_vault.VAULT]
                    for key, info in records.items():
                        if not isinstance(info, dict):
                            continue
                        uid = str(info.get("config_id") or key).strip()
                        if uid in cloud_keys and not info.get("API_KEY"):
                            info["API_KEY"] = cloud_keys[uid]
                saved = repository.restore_providers(saved, records, remove_missing=True)
            except Exception:
                logger.exception("[SecretStore] 解锁后应用云端供应商配置失败")
                return False
        # 全部解开再替换，触发 valueChanged，让已有的聊天窗口也能拿到密钥。
        self._secret_password = password
        self._cipher_backup = {}
        self.clear_pending_cloud_keys()
        self.llm_saved_providers.value = saved
        if pending_mode in (MODE_KEYRING, MODE_PASSWORD, MODE_NONE):
            # 云端模式切换若遇到本机锁定密文，等用户验证密码后通过统一迁移入口
            # 落盘，避免无密码保存时清空现有 API Key。
            ok, message = self.switch_secret_mode(
                pending_mode,
                new_password=password,
                old_password=password,
            )
            if not ok:
                logger.error(f"[SecretStore] 采用云端密钥模式失败: {message}")
                self._secrets_locked = True
                return False
        # 解锁后明文就绪，补跑被跳过的 config_id 迁移（此时 hash 才稳定）
        self._migrate_saved_providers(self)
        # 新设备的云端模式可能要求用户首次输入密码。统一保存一次，让旧配置中
        # 暂存的明文 key 立即落成密文，也确保密码模式不会在重启时丢失。
        self.save()
        logger.info("[SecretStore] 密码模式：密钥已解锁")
        return True

    def set_secret_password(self, new_password: str, old_password: str = "") -> bool:
        """设置/修改加密密码：先用旧密码解开 locked 项，再用新密码加密落盘。

        存在未解开密文（locked）时必须给出正确的旧密码，否则拒绝——
        空密码过不了校验，密文不会被空值覆盖。
        """
        if not new_password:
            return False
        if self.secrets_locked and not self.unlock_secrets(old_password):
            return False
        self._secret_password = new_password
        self._cipher_backup = {}
        self._secrets_locked = False
        self.secret_kdf_salt.value = ""  # 换密码后换 salt（卫生习惯）
        self.save()
        return True

    def switch_secret_mode(self, new_mode: str, new_password: str = "", old_password: str = "") -> tuple[bool, str]:
        """切换加密方式的统一迁移入口，供设置界面和云端同步共用。

        返回 (是否成功, 提示)。

        - 切到 password：需新密码；当前有未解开密文时还需正确旧密码。
        - 从 password 切出（keyring / none）：若有未解开密文，需旧密码解开后
          才能以新形态落盘（明文都没有的话切过去只会得到空 key）。
        - 明文已在内存（keyring 已回填 / password 已解锁）时三者互切不需要重配 key。
        """
        if new_mode not in (MODE_KEYRING, MODE_PASSWORD, MODE_NONE):
            return False, "未知的加密方式"
        current = str(self.secret_mode.value or MODE_KEYRING)
        if current == new_mode:
            return True, ""

        if new_mode == MODE_PASSWORD:
            if not new_password:
                saved = self.llm_saved_providers.value
                has_keys = isinstance(saved, dict) and any(
                    isinstance(info, dict) and bool(str(info.get("API_KEY") or ""))
                    for info in saved.values()
                )
                if has_keys or self._cipher_backup:
                    return False, "切换到密码加密需要先设置密码"
                # 云端密码模式尚无任何 API Key 时可先采用模式，再由用户之后设置密码。
                self.secret_mode.value = MODE_PASSWORD
                self._secret_password = ""
                self._cipher_backup = {}
                self._secrets_locked = bool(self._provider_vault_ciphertext)
                self.save()
                return True, ""
            if self._cipher_backup and not self.unlock_secrets(old_password):
                return False, "旧密码不正确，无法完成切换"
            # 先切模式再落盘：否则中间那次 save 会按旧模式把明文写进文件
            self.secret_mode.value = MODE_PASSWORD
            self._secret_password = new_password
            self._cipher_backup = {}
            self._secrets_locked = False
        else:
            # 从 password 切出：先解开 locked 项（没密码就没明文，切过去等于丢 key）
            if current == MODE_PASSWORD and self._cipher_backup and not self.unlock_secrets(old_password):
                return False, "旧密码不正确，无法解密已有密钥"
            if current == MODE_PASSWORD:
                self.forget_secret_password()
            self._secret_password = ""
            self._cipher_backup = {}
            self._secrets_locked = False
            self.secret_mode.value = new_mode

        self.save()
        return True, ""

    def remember_secret_password(self, password: str) -> bool:
        """把密码记到本机钥匙串（keyring 不可用时返回 False）"""
        from .secret_store import MASTER_PASSWORD_ACCOUNT, SecretStore

        return SecretStore().set(MASTER_PASSWORD_ACCOUNT, password)

    def forget_secret_password(self) -> None:
        """清除本机记住的密码"""
        from .secret_store import MASTER_PASSWORD_ACCOUNT, SecretStore

        SecretStore().delete(MASTER_PASSWORD_ACCOUNT)

    def reset_locked_secrets(self) -> None:
        """忘记密码兜底：清空所有已保存 API Key 与密文，转明文模式（不可恢复）"""
        saved = self.llm_saved_providers.value
        if isinstance(saved, dict):
            for info in saved.values():
                if isinstance(info, dict):
                    info["API_KEY"] = ""
        self._cipher_backup = {}
        self._secret_password = ""
        self._secrets_locked = False
        self.clear_pending_cloud_keys()
        self.secret_mode.value = MODE_NONE
        self.forget_secret_password()
        self.save()
        logger.warning("[SecretStore] 已重置密码模式：所有已保存 API Key 被清空")

    # 开机自启
    auto_start = config_items.ConfigItem("General", "AutoStart", False, config_items.BoolValidator())

    # 版本信息
    current_version = "v0.8.7"
    # 构建变体：pyqt5 | pyside6。同一 Release 同时挂两套安装包，更新器据此选包，
    # 插件市场据此选官方插件库分支（pyqt5 → main，pyside6 → pyside6）。
    # CI 构建期由 release.yml 的 Inject build_variant 步骤按 matrix 覆写，缺省取本分支值。
    # 注意：这是构建期注入的类属性，不是用户配置项，勿手改——改错会拉到跨 Qt 绑定的包。
    build_variant = "pyqt5"
    # 通用设置
    # 默认项目目录根：未绑定根目录的项目在此自动建目录（空 = 内置默认
    # ~/.drifox/workspaces；指定 DRIFOX_DATA_DIR 时随实例隔离）。
    # 只影响之后自动创建的目录，不迁移已有项目的已持久化工作目录。
    default_workspaces_dir = config_items.ConfigItem(
        "General", "DefaultWorkspacesDir", "", OptionalFolderPathValidator()
    )
    auto_check_update = config_items.ConfigItem("General", "AutoCheckUpdate", True, config_items.BoolValidator())
    # 接收 Beta 更新：开启后检查更新拉 releases 列表（含 prerelease），否则仅走正式版 latest
    allow_beta_update = config_items.ConfigItem("General", "AllowBetaUpdate", False, config_items.BoolValidator())
    # 进入时崩溃通知：检测到上次崩溃 dump 后是否弹 InfoBar 提示用户。
    # 关闭后仍会扫描日志目录并把 .reported 标记已读（不重复扫描），
    # 仅不展示横幅；用户可手动到日志目录查看 dump 文件。
    crash_notify_on_startup = config_items.ConfigItem("General", "CrashNotifyOnStartup", True, config_items.BoolValidator())

    # 更新下载代理模式：direct=直连 / system=跟随系统 / prefix=加速前缀 / http=手动代理
    # 注意：加速前缀只作用于安装包下载；检查更新始终直连 api.github.com
    update_proxy_mode = config_items.ConfigItem(
        "Update",
        "ProxyMode",
        "direct",
        config_items.OptionsValidator(["direct", "system", "prefix", "http"]),
    )
    # 加速前缀地址（prefix 模式使用），如 https://ghfast.top/
    update_proxy_prefix = config_items.ConfigItem("Update", "ProxyPrefix", "https://ghfast.top/")
    # 手动代理地址（http 模式使用），形如 http://127.0.0.1:7890；不支持 socks5
    update_proxy_url = config_items.ConfigItem("Update", "ProxyUrl", "")

    # 单实例限制：开启后同时只允许运行一个 Drifox 实例（重启生效）
    enable_single_instance = config_items.ConfigItem("General", "EnableSingleInstance", False, config_items.BoolValidator())
    remember_desktop_state = config_items.ConfigItem("General", "RememberDesktopState", True, config_items.BoolValidator())

    # 闲置会话自动归档：off 关闭 / 7 / 14 / 30 天无新消息自动归档为 jsonl+zstd
    # 归档文件并从历史列表移除（内容不删，可在归档页恢复）
    session_auto_archive_days = config_items.ConfigItem(
        "General",
        "SessionAutoArchiveDays",
        "off",
        config_items.OptionsValidator(["off", "7", "14", "30"]),
    )

    # 系统密钥存储（keyring）：开启后服务商 API Key / OAuth token 迁入 OS 凭证库，
    # app.config 落盘不含明文；关闭则回退明文落盘（与旧版一致）。
    # 注意：v0.5.12 起真正判定源是 secret_mode，本项仅用于老配置的一次性迁移。
    use_system_keyring = config_items.ConfigItem("General", "UseSystemKeyring", True, config_items.BoolValidator())

    # API Key 加密方式：keyring=本机钥匙串（云同步文件明文）/
    # password=密码加密（密文随配置同步）/ none=明文落盘和云同步
    secret_mode = config_items.ConfigItem(
        "General",
        "SecretMode",
        MODE_KEYRING,
        config_items.OptionsValidator([MODE_KEYRING, MODE_PASSWORD, MODE_NONE]),
    )

    # 密码模式批量 KDF salt（hex，持久化复用；nonce 每次随机，安全性不受影响）
    secret_kdf_salt = config_items.ConfigItem("General", "SecretKdfSalt", "")

    # 版本管理设置
    patch_platform = config_items.ConfigItem(
        "Patch",
        "Platform",
        "github",
        config_items.OptionsValidator([p.value for p in PatchPlatform]),
    )

    # GitHub 配置
    github_repo = "martin98-afk/DriFox"
    github_token = config_items.ConfigItem("Patch", "GitHub/Token", "")

    # ========== 大模型对话默认配置 ==========
    # 保存的免费/自定义服务商配置
    llm_saved_providers = config_items.ConfigItem("LLM", "SavedProviders", {}, ProviderListValidator())
    # 按模型名覆盖的参数（最大Token、温度、思考相关等），key=模型名
    llm_model_overrides = config_items.ConfigItem("LLM", "ModelOverrides", {})
    # 最近选择的模型
    llm_selected_model = config_items.ConfigItem("LLM", "SelectedModel", "")
    # 子智能体默认模型（用于 subagent_para，空字符串表示使用主模型）
    llm_subagent_default_model = config_items.ConfigItem("LLM", "SubagentDefaultModel", "")
    # 启用的技能列表
    llm_enabled_skills = config_items.ConfigItem(
        "LLM",
        "EnabledSkills",
        [
            "brainstorming",
            "visualization",
            "writing-plans",
            "find-skills",
            "drifox-help",
            "skill-creator",
            "git-commit",
            "plugin-creator",
            "ui-plugin-creator",
            "ui-plugin-studio",
        ],
    )
    # 主智能体选择（单选，通过 inject_agent_identity hook 注入系统提示词）
    llm_primary_agent = config_items.ConfigItem("LLM", "PrimaryAgent", "")
    llm_agent_runtime = config_items.ConfigItem("LLM", "AgentRuntime", "fox-runtime")
    # 控制主助手主动制作和展示视觉成果的偏好，不限制用户明确请求的工具。
    llm_visual_preference = config_items.ConfigItem("LLM", "VisualPreference", True, config_items.BoolValidator())
    # 智能体完成通知
    llm_notify_enabled = config_items.ConfigItem("LLM", "NotifyEnabled", True, config_items.BoolValidator())
    # 窗口在焦点时不触发通知（关闭后窗口在前台也通知）
    llm_notify_skip_focused = config_items.ConfigItem("LLM", "NotifySkipFocused", True, config_items.BoolValidator())
    # 桌面自动化总开关 (mouse/keyboard/screenshot 3 工具)
    # 默认禁用, 需用户在设置卡显式开启后才能被 LLM 调用
    llm_desktop_automation_enabled = config_items.ConfigItem("LLM", "DesktopAutomationEnabled", True, config_items.BoolValidator())
    # 通知提示音类型
    llm_notify_sound = config_items.OptionsConfigItem(
        "LLM",
        "NotifySound",
        "short",
        config_items.OptionsValidator(config_items.NOTIFICATION_SOUNDS),
    )
    # 繁忙时 Enter 键行为（仅智能体运行时生效，反向快捷键由发送方式决定）
    # interject=插话发送（hook 式注入当前对话流，不停 worker）；queue=排队发送（排队卡片，结束后自动续发）
    ctrl_enter_send = config_items.ConfigItem("General", "CtrlEnterSend", False, config_items.BoolValidator())
    busy_enter_behavior = config_items.OptionsConfigItem(
        "General",
        "BusyEnterBehavior",
        "interject",
        config_items.OptionsValidator(["interject", "queue"]),
    )
    # 对话正文；沿用原存储键，空字符串表示跟随系统字体。
    llm_font_family = config_items.ConfigItem("LLM", "FontFamily", "")

    # ========== UI appearance ==========
    ui_font_family = config_items.ConfigItem("UI", "FontFamily", "")
    # 界面字号档位：delta 键 "-5".."10"（实际字号 = 14 + delta，步进 1px）
    class _FontSizeValidator(config_items.OptionsValidator):
        """字号档位校验：旧档位键（small/medium/large/superlarge）读取时自动迁移到 delta 键"""

        _legacy = {"small": "-1", "medium": "0", "large": "2", "superlarge": "4"}

        def correct(self, value):
            if value in self._legacy:
                return self._legacy[value]
            return super().correct(value)

    ui_font_size = config_items.OptionsConfigItem(
        "UI",
        "FontSize",
        "2",
        _FontSizeValidator([str(d) for d in range(-5, 11)]),
    )
    ui_theme_style = config_items.OptionsConfigItem(
        "UI",
        "ThemeStyle",
        DEFAULT_LIGHT_THEME,
        config_items.OptionsValidator([DEFAULT_LIGHT_THEME]),  # 运行时动态补充
    )
    # 外观模式真源：auto=跟随系统 / light / dark。ui_light_mode 是「生效值」，
    # 既有主题过滤与主题卡读取点保持不变（见 plugins/qt_frontend/utils/theme_mode.py）
    ui_theme_mode = config_items.OptionsConfigItem(
        "UI",
        "ThemeMode",
        "auto",
        config_items.OptionsValidator(["auto", "light", "dark"]),
    )
    ui_light_mode = config_items.ConfigItem("UI", "LightMode", True, config_items.BoolValidator())

    # 工具区折叠显示（简洁模式）：工具调用/思考块集中在卡片顶部可滚动容器
    ui_compact_tool_area = config_items.ConfigItem("UI", "CompactToolArea", True, config_items.BoolValidator())

    # 主题背景音乐音量（0~100）；用户调过之后恒优先于主题推荐音量。
    # 只作用于 backgrounds.music，视频覆盖层恒静音不受影响。
    ui_music_volume = config_items.RangeConfigItem("UI", "MusicVolume", 60, config_items.RangeValidator(0, 100))

    # 对话区限宽档位：窗口过宽时限制对话内容宽度并居中留白
    # narrow=720 / standard=900 / wide=1200 / full=不限宽（铺满）
    ui_chat_width = config_items.OptionsConfigItem(
        "UI",
        "ChatWidth",
        "standard",
        config_items.OptionsValidator(["narrow", "standard", "wide", "full"]),
    )

    # 消息身份行：每条消息顶部显示发送者头像 + 名称（插件可覆盖身份）；出厂默认关闭
    ui_message_identity = config_items.ConfigItem("UI", "MessageIdentity", False, config_items.BoolValidator())

    ui_startup_animation = config_items.ConfigItem("UI", "StartupAnimation", "system/fox-startup")
    # 早期版本可能自动保存 FullStartupAnimation=false。仅用户明确选择提前进入才缩短动画。
    ui_early_entry = config_items.ConfigItem("UI", "EarlyStartupEntry", False, config_items.BoolValidator())

    # 系统「减少动态效果」关闭时是否仍播放动效（外观页「始终播放动效」）。
    # 默认 False = 尊重系统辅助功能偏好；True 时不查询系统开关。
    ui_motion_always_on = config_items.ConfigItem("UI", "MotionAlwaysOn", False, config_items.BoolValidator())

    # 对话页（TabPanel）显示模式：list=列表 / tree=工作区树
    tab_panel_mode = config_items.OptionsConfigItem("UI", "TabPanelMode", "list", config_items.OptionsValidator(["list", "tree"]))

    # 注：上次项目/上次欢迎 tab/树折叠态等「上次状态」已迁至 app_state（.drifox/cache/app_state.json），
    # 不再作为系统配置项；旧 app.config 中的值由 app_state 首次加载时一次性迁入。

    # ========== 欢迎卡片模式（sessions / 插件注册 tab）==========
    # 内置 mode 仅保留 sessions；其余（📜 更新 等）由插件注册，禁用插件后自动消失。
    welcome_mode = config_items.OptionsConfigItem("UI", "WelcomeMode", "sessions", config_items.OptionsValidator(["sessions"]))

    # 侧边栏折叠态记忆：仅记用户手动操作（标题栏按钮/拖拽把手松手）的终态，
    # 挤压等自动折叠不落盘，重启恢复用户意图而非临时状态
    ui_sidebar_collapsed = config_items.ConfigItem("UI", "SidebarCollapsed", False, config_items.BoolValidator())
    # 工作台显隐记忆：仅记用户手动开关（标题栏「右侧边栏」按钮）终态
    ui_workbench_visible = config_items.ConfigItem("UI", "WorkbenchVisible", False, config_items.BoolValidator())

    # ========== LLM API 服务配置 ==========
    llm_api_enabled = config_items.ConfigItem("LLM", "APIEnabled", False, config_items.BoolValidator())
    llm_api_port = config_items.RangeConfigItem("LLM", "APIPort", 8765, config_items.RangeValidator(1024, 65535))

    # ========== 云同步元数据 ==========
    # 存 JSON 字符串：{"version": 1, "clock": <lamport>, "entries": {路径: {h,t,d}}}
    # 由 plugins/integrations/sync/meta_recorder.py 维护，UI 不展示、不提供编辑入口。
    # 放在 System 分组是为了随 app.config 一次 PUT 原子上云（云端文件 API
    # 一次只能写一个文件，独立元数据文件会引入两文件不一致的窗口）。
    sync_meta = config_items.ConfigItem("System", "SyncMeta", "{}")
    # 仅本机：缓存中的合并基准必须属于当前 app.config 的这一次落盘。
    preferences_base_hash = config_items.ConfigItem("System", "PreferencesBaseHash", "")

    # 主对话工具定义的加载偏好，不改变插件开关和执行审批。
    tool_loading = config_items.OptionsConfigItem("Tools", "Loading", "auto", config_items.OptionsValidator(["auto", "full"]))
    pinned_tools = config_items.ConfigItem("Tools", "Pinned", [])
    ai_capability_management = config_items.ConfigItem("Tools", "AIManagement", False, config_items.BoolValidator())
    ai_capability_state = config_items.ConfigItem("Tools", "AIState", {})

    # ========== MCP 服务器配置 ==========
    mcp_servers = config_items.ConfigItem("MCP", "Servers", [], ListDictValidator())
    mcp_enabled = config_items.ConfigItem("MCP", "Enabled", True, config_items.BoolValidator())
    mcp_discovered = config_items.ConfigItem("MCP", "Discovered", False, config_items.BoolValidator())

    # ========== 插件系统配置 ==========
    enabled_plugins = config_items.ConfigItem("Plugin", "EnabledPlugins", [])
    disabled_plugins = config_items.ConfigItem("Plugin", "DisabledPlugins", [])
    # 组件级禁用（D9）：["plugin:component", ...]，如 "calendar:hooks"
    disabled_plugin_components = config_items.ConfigItem("Plugin", "DisabledComponents", [])

    # ========== Hook 安全配置（A2） ==========
    # Python hook 可调用的外部模块。插件自带函数使用相对路径。
    safe_python_modules = config_items.ConfigItem("Hooks", "SafePythonModules", [])
    # http hook 是否放行私网地址（默认拦截 127/8、10/8、172.16/12、192.168/16、169.254/16、::1）
    hook_allow_private_network = config_items.ConfigItem("Hooks", "AllowPrivateNetwork", False, config_items.BoolValidator())

    # ========== 插件市场安全配置（C1） ==========
    # 市场源 url 类型允许的 git host 扩展（叠加在内置 github/gitlab/bitbucket/gitcode 之上，
    # 内网 git 源显式加白用）
    marketplace_allowed_git_hosts = config_items.ConfigItem("Marketplace", "AllowedGitHosts", [])

    # ========== 插件覆盖策略（同名覆盖显性化） ==========
    # false 时用户目录同名插件跳过、系统版生效；默认 true 保 junction 部署工作流
    allow_user_override = config_items.ConfigItem("Plugin", "AllowUserOverride", True, config_items.BoolValidator())

    # ========== MCP/LSP 启动确认白名单（P1-3） ==========
    # 键格式 "<kind>:<plugin>:<server>"（如 "mcp:user-custom:fetch"），
    # 用户对非内置源 server 首次启动点「允许」后写入；拒绝仅本会话生效不落盘
    confirmed_plugin_servers = config_items.ConfigItem("Plugin", "ConfirmedPluginServers", [])

    # ========== 个人信息（设备本地） ==========
    personal_nickname = config_items.ConfigItem("PersonalInfo", "Nickname", "")
    personal_cloud_connected = config_items.ConfigItem("PersonalInfo", "RepoConnected", False, config_items.BoolValidator())
    personal_cloud_auto = config_items.ConfigItem("PersonalInfo", "RepoAuto", True, config_items.BoolValidator())

    # ========== LSP 配置 ==========
    lsp_auto_diagnose = config_items.ConfigItem("LSP", "AutoDiagnose", False, config_items.BoolValidator())

    # ========== 工具开关控制 ==========
    tool_toggles = config_items.ConfigItem("Tools", "Toggles", {})
    tool_off_behavior = config_items.ConfigItem("Tools", "OffBehavior", "deny")
    # per-tool 关闭策略：{tool_name: "deny"|"ask"}，缺失回退 tool_off_behavior
    tool_permission_policy = config_items.ConfigItem("Tools", "PermissionPolicy", {})
    # 工具热重载风险通知（True=每次热重载弹提醒；False=用户选择不再提醒，持久化）
    tool_reload_risk_notice = config_items.ConfigItem("Tools", "ReloadRiskNotice", True, config_items.BoolValidator())

    # ========== 锁屏远程 ==========
    # 开启后锁屏状态下也保持系统唤醒、屏幕常亮，便于手机远程操控与自动化持续运行
    lock_screen_remote_enabled = config_items.ConfigItem("System", "LockScreenRemote", False, config_items.BoolValidator())

    # ========== 插件 pip 依赖安装 ==========
    # 市场插件 dependencies.pip 声明的依赖安装源（uv/wheel 回退共用）；
    # 空串 = PyPI 官方源；国内可填如 https://pypi.tuna.tsinghua.edu.cn/simple
    pip_index_url = config_items.ConfigItem("Pip", "IndexURL", "")

    # ========== Tab 管理器 ==========
    enable_tab_manager = config_items.ConfigItem("UI", "EnableTabManager", True, config_items.BoolValidator())
    # 原 tab_panel_width / tab_panel_collapsed / tab_manager_geometry 配置项已移除。
    # 桌面窗口现场由 qt_frontend 写入本机 app_state，不参与配置同步。
    window_always_on_top = config_items.ConfigItem("UI", "WindowAlwaysOnTop", False, config_items.BoolValidator())

    # 自动档沿用 Qt WARP 和 Servo 硬件优先；显式软件档让两者都使用 WARP。
    render_backend = config_items.OptionsConfigItem(
        "Render",
        "RenderBackend",
        "auto",
        config_items.OptionsValidator(["auto", "software", "hardware", "software_gl", "vulkan", "d3d9"]),
    )
    # Qt 桌面界面的上下文共享开关。
    render_share_gl_contexts = config_items.ConfigItem("Render", "ShareGLContexts", True, config_items.BoolValidator())


def update_theme_options():
    """从 ThemeManager 动态更新主题选项验证器

    注意：此函数只更新验证器选项列表，**不重置当前值**。
    即使当前值不在列表中（插件主题尚未加载），也不在此处回退。
    由 _reload_themes_from_plugins() 中的安全网在插件主题加载完成后统一恢复。
    """
    try:
        from ..dependencies import appearance

        themes = list(appearance.themes()) if appearance else []
        if themes:
            settings = Settings.get_instance()
            settings.ui_theme_style.validator.__init__(themes)
    except Exception as e:
        import logging

        logging.warning(f"[update_theme_options] failed: {e}")


# 注册解释器退出时关闭配置写入保护
atexit.register(Settings._set_closing_down)


def motion_override() -> bool:
    """读取现有外观偏好，不触发设置初始化。"""
    instance = Settings._instance
    return instance is not None and bool(instance.ui_motion_always_on.value)

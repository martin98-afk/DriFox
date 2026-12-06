---
description: Storages（会话存储引擎）开发指南——主契约 6 方法、可选能力 4 个、消费方 20+ 方法清单、自查脚本、激活方式与排障
---

# Storages（会话存储引擎）组件开发

替换主程序的会话持久化后端。默认实现是 `plugins/system-storages/storages/sqlite.py`（id=`sqlite`），它本身只是对 `SessionStore` 的薄包装。

**这是所有组件里对齐成本最高的一类**。做不好不会报错，而是某条历史路径静默崩。动手前必须跑完本文末尾的自查脚本。

### 文件位置

```
your-plugin/
├── .drifox-plugin/plugin.json   ← components.storages: true
└── storages/*.py                ← 每个文件暴露 register(registry) 与引擎类
```

```python
# storages/my_engine.py
class MyStorageEngine:
    id = "my-engine"
    # ... 方法实现

def register(registry):
    registry.register(MyStorageEngine())
```

### 三层接口

#### 第一层：主契约（6 个方法，必须实现）

`SessionStorageEngine` 契约（`app.plugins.contracts.storage`，可 import）

```python
def save(self, session: Dict) -> bool: ...
def get(self, session_id: str) -> Optional[Dict]: ...
def get_all(self, limit: int = 100, offset: int = 0) -> List[Dict]: ...
def get_by_project(self, project: str, limit: int = 100) -> List[Dict]: ...
def get_projects(self) -> List[str]: ...
def delete(self, session_id: str) -> bool: ...
```

外加属性 `id: str`。

#### 第二层：可选能力（4 个 Protocol，缺了消费方安全降级）

消费方用 `isinstance(engine, XxxCapability)` 探测，**不实现不报错**，只是那条路径退化。

| Protocol | 方法 | 缺了会怎样 |
|---|---|---|
| `SessionTitleCapability` | `update_session_title(session_id, title) -> bool` | 改标题走旧路径或失败 |
| `SessionCountsCapability` | `get_session_counts() -> Dict[str, int]` | 项目会话数统计不可用 |
| `InputHistoryCapability` | `get_input_history(limit) -> Optional[List]`<br>`add_input_history(content, attachments) -> bool` | 输入框历史上下键失效 |
| `SessionBulkGetCapability` | `get_by_ids(session_ids) -> Dict[str, Dict]` | 团队恢复退化为逐个 `get()`（N+1） |

#### 第三层：消费方调用集（**必对齐，否则静默崩**）

这一层不在任何 Protocol 里，是 `history_manager` / `memory_manager` / `session_handler` 实际调用的方法名。**缺一个就有一条历史路径炸**。

来源：`plugins/system-storages/storages/sqlite.py`（`def` 全量，行号为该文件行号）

**属性探测**（消费方 `hasattr` / `getattr` 判断，缺了走降级分支）
| 名称 | 行 | 语义 |
|---|---|---|
| `store` | 32 | 底层 SessionStore，用于 db 签名、repo 构造等底层访问 |
| `is_initialized` | 37 | 是否已初始化，降级判据 |
| `_db_path` | 42 | db 文件路径 |

**主契约**（同第一层）
`save`(46) `get`(49) `get_all`(57) `get_by_project`(60) `get_projects`(63) `delete`(66)

**批量与 extras**
| 方法 | 行 | 语义 |
|---|---|---|
| `get_by_ids(session_ids)` | 52 | 批量取回，返回剥离态主 blob |
| `load_msg_extras(session_id, idxs=None)` | 69 | message_extras 懒读（UI 渲染 / agent_trace Thinking 回看） |
| `get_full_messages(session_id)` | 73 | 主 blob + extras 合并的全量消息（导出用） |

**消费方方法**
| 方法 | 行 |
|---|---|
| `save_session(session)` | 80 |
| `get_session(session_id)` | 83 |
| `get_sessions(limit, offset)` | 86 |
| `get_sessions_lightweight(limit, offset, project=None)` | 89 |
| `get_sessions_by_team_run_id(run_id)` | 92 |
| `get_team_first_question_candidates(run_id)` | 95 |
| `delete_session(session_id)` | 103 |
| `get_session_count()` | 106 |
| `update_session_project(session_id, project)` | 109 |
| `update_session_pinned(session_id, pinned)` | 112 |
| `archive_sessions_by_project(project)` | 121 |
| `clear_old_subagent_tasks(days=7)` | 124 |
| `force_cleanup_project(project_name)` | 127 |

**文件操作记录**（撤销/回滚功能依赖）
| 方法 | 行 |
|---|---|
| `record_file_operation(session_id, call_id, tool_name, file_path, backup_path)` | 130 |
| `get_file_operations_by_call_id(session_id, call_id)` | 133 |
| `get_all_file_operations(session_id)` | 136 |
| `clear_session_file_operations(session_id)` | 139 |
| `remove_file_operation(session_id, call_id)` | 142 |

**可选能力实现**
| 方法 | 行 |
|---|---|
| `update_session_title(session_id, title)` | 147 |
| `get_session_counts()` | 150 |
| `get_input_history(limit=50)` | 153 |
| `add_input_history(content, attachments=None)` | 156 |

合计 **35 个成员**（`id` + 3 个探测属性 + 31 个方法）。

### 自查脚本

**别靠肉眼数方法**。技能包自带校验脚本：

```bash
python assets/check_storage_engine.py <引擎文件路径> <类名>

# 例：验证内置 sqlite 引擎
python assets/check_storage_engine.py \
    plugins/system-storages/storages/sqlite.py SqliteStorageEngine
```

输出 `成员: 35/35` + `[全齐]` 才算齐。缺失时按层标注（主契约 / 可选能力 / 消费方），告诉你缺的那一项会导致什么后果。

脚本源码在 `assets/check_storage_engine.py`，`REQUIRED` 列表就是完整成员清单。自己加成员时同步更新那份列表。

### 激活方式

注册只是让引擎进候选表，**不会自动生效**。两种激活：

**方式 A：用户在设置里选**
设置 → 会话存储 → 选你的引擎。走 `StorageRegistry.set_active(engine_id)`。

**方式 B：`config_schema` 自激活**
插件在自己的 `register_ui` 或启动钩子里检查配置项并调 `set_active`。参考 `jsonl-storage` 插件。

**激活失败的回退**（`storage_registry.py:get_active`）：
1. 取 `_active` 对应引擎
2. 取不到则取 `id == "sqlite"` 的引擎
3. 都没有则返回内置 `BuiltInNoopStorageEngine` + warning：save 接受但不持久化，get 返回 `None`/`[]`，**不抛错**

所以「我的数据没了」的第一现场往往是插件没加载，降级到 noop 了。

### 实现建议

**别从零写**。最低成本路线：

1. 读 `plugins/system-storages/storages/sqlite.py`（166 行，全是委托）
2. 读 `drifox-plugins2` 仓库 `plugins/jsonl-storage/`（约 588 行，真正的独立实现）
3. 按上面自查脚本的 35 项逐个实现，缺一项立刻补

**为什么 588 行是正常体量**：这不是「存个 JSON」的活。会话主 blob、message_extras 分离存储、文件操作记录、团队运行索引、输入历史，四套数据各有各的查询模式。省环节就是省功能。

**并发**：宿主可能有多个线程调你的引擎（后台任务、网关、UI）。默认 sqlite 实现内部有连接池与锁。你的实现要么保证线程安全，要么显式声明约束——但宿主不会替你把调用串行化。

### 排障

| 症状 | 原因 |
|---|---|
| 会话列表空白但进程正常 | 引擎未激活，降级到 noop（查日志 `[StorageRegistry] 未加载任何 StorageEngine 插件`） |
| 改标题失败 | 没实现 `update_session_title`，非 `SessionTitleCapability` |
| 输入框上下键没历史 | 没实现 `get_input_history` / `add_input_history` |
| 撤销文件修改报错 | 文件操作记录那 5 个方法缺了 |
| 团队会话恢复极慢 | 没实现 `get_by_ids`，退化为逐个 `get()` |
| Thinking 块内容空白 | `load_msg_extras` 没实现或返回格式不对（应为 `{消息索引: extras_dict}`） |
| 导出会话丢内容 | `get_full_messages` 只返主 blob，没合并 extras |
| 多线程偶发数据错乱 | 引擎没做线程安全，宿主不代管 |

### 参考

**以下路径仅源码仓库可见**，装机环境里没有 `.py` 文件。办法不够时，本文已给出完整 35 成员清单与自查脚本。

- 主契约：`app/plugins/contracts/storage.py`（可 import）
- 注册表：`app/plugins/registries/storage_registry.py`（可 import，含回退逻辑）
- 默认实现：`plugins/system-storages/storages/sqlite.py`（**装机环境可见**，166 行全委托，是最好的逐方法对照样本）
- 独立实现案例：`drifox-plugins2` 仓库 `plugins/jsonl-storage/`（约 588 行，可移植）
- 消费方：主程序内部模块，不可读；行为靠本文的「消费方方法」表格得知

---
cover:
  image: attachments/AGENTS-cover-20261114-024204.jpg
  actualRatio: '16:9'
  pixelWidth: 2000
  pixelHeight: 1125
  displayWidth: 100
  displayHeight: 320
  positionX: 50
  positionY: 50
---
# DriFox 项目笔记

AI Agent 操作手册与约束。Python 3.14+ / PyQt5 桌面 LLM 聊天应用。

## 1. 目标与边界

- **允许**: 读写顶层 `/docs`；执行 lint/构建/测试；增改功能、修复问题
- **禁止**: 改 CI（除非明确要求）、改 LICENSE、硬编码密钥、大范围重构
- **敏感**: `.github/workflows/*.yml`、`.env*`

## 2. 构建/测试命令

```bash
uv sync --all-groups          # 全平台依赖（Win）
ruff check . && ruff format --check .   # lint（行宽120）
pyright .                              # 类型
pytest tests/ -x                       # 全量测试（pytest-asyncio auto 模式）
pytest tests/test_xxx.py -v            # 单文件
pytest tests/test_xxx.py::test_name -v # 单用例
pytest tests/perf -v                   # 性能基准（默认收集已排除，须显式指定）
pytest tests/ui -m ui                  # A 档全链 UI 测试（默认收集已排除）
```

- **依赖组**：dev/build/mac-build/linux-build/gateway；Windows 用 `--all-groups`，mac 用 `build+mac-build`，Linux 用 `build+linux-build`
- **打包**：`python build.py`（Win+Linux）；mac 额外需 `dmgbuild`+`Pillow`
- **pytest markers**：`perf`（基准）、`perf_long`（≥30s/场景长跑）、`stress`（稳定性）、`ui`（全链 UI）；`asyncio_mode=auto`
- **桌面隔离**：pytest 在导入应用前强制设置 Qt `offscreen`，UI 与 perf 测试及其子进程均继承隔离环境；禁止测试激活真实窗口、驱动系统鼠标/键盘或清除 `QT_QPA_PLATFORM`。原生桌面合成基准不在 pytest 自动化中运行。
- **默认收集排除**：`tests/ui` 与 `tests/perf` 由 `addopts` 排除（前者构建完整主窗口，后者含 25 轮基准与 ≥30s/场景长跑），须显式指定路径才运行
- **卡死兜底**：`pytest-timeout` 全局 `timeout = 300` + `timeout_method = "thread"`（Windows 可用）。单用例超 300s 即 fail 并打 Python 栈，替代此前无限挂起

### 行尾（EOL）纪律 —— 提交前必查

- Windows 上 `open(p, "w")` 会把 `\n` 静默转成 `\r\n`。patch 脚本一次误写 = 整文件行尾翻转 = 声明改动上千行、实质改动几十行，真实 diff 被淹没且 blame 全毁（2026-09-06 一次评审连中 3 个文件）。
- **写文件一律用** `tools/eol_guard.py` 的 `write_text_keep_eol(path, text)`（内部 `newline=""`，保持原行尾）。禁止裸 `open(p, "w")` 写源码。
- **提交前**：`python tools/eol_guard.py check`（或 `--cached`）。`scripts/hooks/pre-commit` 已自动拦截（阈值：噪声占比 ≥80% 且改动 ≥20 行）；确属整文件重写时用 `git commit --no-verify`。
- 钩子安装：`git config core.hooksPath scripts/hooks`（每个克隆执行一次）。
- 误翻转修复：`python tools/eol_guard.py fix <file>`（按 HEAD 版本风格还原，保留内容改动）。
- 全仓归一化：暂无受支持的子命令（argparse 仅 `check`/`fix`），如需统一行尾须另行立项评估。

## 3. 目录结构

| 目录                        | 职责                                                                                                                          |
| ------------------------- | --------------------------------------------------------------------------------------------------------------------------- |
| `app/core/`               | 引擎：backend/chat_session/hook_manager/workers + lsp/store/team                                                               |
| `app/core/context/`       | 上下文管理 tier cascade：view/pipeline/budget/config/tool_prune + tiers/                                                          |
| `app/gateway/`            | 多平台网关适配层                                                                                                                    |
| `app/tools/`              | 工具框架(registry/loader/classifier/mapper)+共享服务(task/team/mcp)                                                                 |
| `app/widgets/`            | UI 组件、设置卡片、像素宠物                                                                                                             |
| `app/plugins/contracts/`  | Protocol：ModelAdapter/LoopPolicy/SessionStorageEngine/MessageSerializer/ContextPolicy                                       |
| `app/plugins/registries/` | 四注册表单例(adapter/loop policy/storage/serializer)                                                                              |
| `plugins/system-*`        | 系统插件（`plugins/` 下共 38 个插件目录）：tools/model_adapters/loop_policies/storages/serializers/context_tiers/budget_resolvers/hooks/skills/themes/commands/ui |
| `~/.drifox/plugins/`      | 用户级社区插件(watchfiles 热扫描)                                                                                                     |
| `tests/`                  | 与源码按模块对齐：core/widgets/plugins/utils/perf/gateway/debug；`tests/ui`（全链 UI，需显式跑）与 `tests/perf`（基准）默认不收集                        |
| `docs/`                   | plugins/perf/security/superpowers 四大知识库                                                                                     |

## 4. 插件化硬约束

**工具注册**：`plugins/<name>/tools/<模块>.py` 用 `register(registry)` 注册（schema+impl+danger+icon+cn_name+group+description+aliases）。registry 为单一数据源（驱动 LLM schema/图标/分组/ToolNameMapper 别名）；增删改热生效。

**配置契约 E1**：`.drifox-plugin/plugin.json` 声明 `config_schema`（title+fields[{key,label,type,default,env,placeholder,description}]）。type：`text/password/bool/select/number/textarea`。主程序自动渲染设置卡 + 存储 `<app_data_dir>/plugins/<plugin>/config.json`。三级链：环境变量→存储→默认。

**运行时组件**：`model_adapters/*.py`、`loop_policies/*.py`、`storages/*.py`、`serializers/*.py` 各自 `register(registry)`。user 根覆盖 system 根。激活 `LoopPolicyRegistry.get_instance().set_active(<id>)`。序列化单入口 `MessageSerializer.serialize(messages, ctx)`，按 `ctx.flags.use_responses_api` 路由。

**上下文策略**（插件 `context_tiers/*.py` 与 `budget_resolvers/*.py` 各自 `register(registry)`）：契约见 `app/plugins/contracts/context_policy.py`。tier cascade 分由轻到重 4 层（order 12-20，见 `plugins/system-context/context_tiers/`：tool_normalize 无损规范化 12 / tool_offload 长结果落盘 15 / tool_result_shape JSON 骨架化 18 / tool_prune 工具截断 20），三个 stage `ingest`（允许落盘副作用）/`send`／`ui`（禁止副作用）共用同一链。tier 只产出新 messages 列表、不得修改 view 输入、阈值一律走 config_schema（`system-context` 插件）；同 order 后注册覆盖先注册，默认 tier 不可删。入口统一为 `ContextPipeline`（`ingest_tool_results` / `project_for_send` / `project_for_ui`），禁止在调用点手工重复截断。

**Gateway**：插件在 `gateways/<platform>.py` 注册 `GatewayPlatformDef`；主程序查 `GatewayPlatformRegistry.get_instance()`，零平台 if。SDK vendor 到 `<插件>/deps/`，顶层 `sys.path.insert(0,_deps)` 优先，本体函数内延迟导入（教训：dingtalk_stream 顶层导入致 gateway 包加载失败）。仓库内暂无实装平台（无插件携带 `gateways/`），机制就绪。

**平台特定依赖**：含原生扩展的依赖必须按平台分目录落地，`deps/<platform>/`（darwin/win32/linux）优先于公共 `deps/`。装在错误平台的 `.pyd`/`.so` 会让插件 import 静默失败、进而整个 `gateways` 组件不进 registry，表现为「配置里 enabled=true 但日志无任何连接记录、设置卡开关无效」。安装器侧 `_platform_wheel_tags()` 已按 `sys.platform` 裁剪候选集并覆盖 `macosx_10_9_universal2`（回归测试 `tests/plugins/test_deps_installer_wheel_tags.py`）。

**UI 扩展点**（插件 `ui/__init__.py` 导出 `register_ui`）：`register_content_renderer`/`register_welcome_tab`/`register_message_factory`/`register_floating_card`/`register_sidebar_item`/`register_input_button`（icon_path 深色 + icon_light_path 浅色，主题切换自动刷新）/`register_context_menu_action`/`register_settings_card`/`register_footer_stat`（消息卡片页脚左区信息项，provider 回调 `(ctx) -> Optional[{"text","color","tooltip"}]`，卡片构建/回合落定/流式节拍时刷新）/`register_footer_action`（页脚右区 hover 按钮组，与内置分支/复制同排；`role` 参数 `"assistant"|"user"|"both"`，user/both 渲染在用户气泡底部操作行且位于内置按钮左侧）/`register_window`（插件独立弹窗：壳复用 `FramelessWindow`+`CustomTitleBar`，自动入左侧自定义插件栏点击开/关切换、右键菜单「弹出」重开；`group` 参数 `"system"|"custom"` 覆盖左侧栏分组（常驻区/自定义折叠区，默认跟随插件归属）；条目归属优先序：用户右键「固定到常驻区」（app_state `pinned_plugins`）> 注册 group > 插件归属（含用户根同名副本覆盖内置版的 overridden_by 场景）；生命周期随应用退出 aboutToQuit / 插件卸载销毁）。回调 context 含 window_id/main_widget/card/role/model_name/round_index/message_index/elapsed/token_usage/streaming/live_text/live_gen_s（流式期间 `live_text` 为本流累计原文、`live_gen_s` 为首字至今秒数，token 估算与统计口径由 provider 定）；`unload_plugin` 幂等清理。

## 5. 代码风格

- **按任务大小控制探索范围**：字体、颜色、文案、单个控件等局部需求，先按界面文案/符号/文件名做一次定点搜索，只读命中文件及直接相关代码；不全仓盘点、不组队、不写计划。目标明确时直接修改；只有局部证据表明必须扩展时才继续，并说明原因。
- **局部改动按范围验证**：纯样式或文案改动不跑全量测试；只做与改动相称的格式或局部检查。涉及逻辑行为时再运行相关单测。
- **格式化**：ruff（双引号）；**类型**：pyright 严格；**导入**：标准→三方→本地
- **命名**：英文代码、小写中划线文件、中文注释；**设计**：函数短小单一职责
- **Python 3.14+** 支持无括号多异常 `except A, B:`（PEP 758），勿用于 <3.14 兼容代码

## 6. CI / 提交

- CI：`.github/workflows/marketplace.yml` + `release.yml`
- 提交：`feat|fix|docs|chore|refactor|test: scope - summary`，强制同步更新文档

## 7. 调试 / 部署

- **单实例**：`app/core/single_instance.py` 保证唯一进程
- **日志**：`logs/` 目录（loguru）
- **会话存储**：`ChatBackend.get_session_storage()` 门面，能力用 `isinstance` 探测
- **热更新**：watchfiles 监控 `~/.drifox/plugins/`，插件 reload 触发 `PluginChanged` 钩子
- **多平台打包**：Win PyInstaller（onefile，see `Drifox.spec`）；mac dmgbuild；Linux AppImage

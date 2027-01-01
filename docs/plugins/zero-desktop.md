# 在原生 Qt 桌面运行 Zero 装配入口

三个命令都从 DriFox 仓库根目录执行。Windows 请使用对应虚拟环境的 Python。

| 启动命令 | 用途 | 数据与单实例 |
| --- | --- | --- |
| `.venv/bin/python main.py` | 默认原生桌面 | 沿用原有配置和窗口 |
| `.venv/bin/python main.py --zero-preview` | 单独开一个原生窗口试用 | 预览数据在 `~/.drifox-zero-preview`，单实例名为 `DrifoxZeroPreview` |
| `.venv/bin/python main.py --zero-desktop` | 用原配置运行新装配入口 | 复用默认数据路径、用户插件和 `Drifox` 单实例名 |

两个入口都使用原版 PyQt5 的标签管理器、历史侧栏、工作台、消息卡、输入区和设置页。预览不迁移原配置、历史、密钥或用户插件，第一次启动会看到欢迎页。预览只隔离 DriFox 的应用数据路径和单实例名，文件系统、外部工具、系统凭据和操作系统权限仍由当前用户共享。不要把它当作执行不可信插件的沙箱。

需要用原有历史时，先正常退出原桌面，再从相同目录以 `--zero-desktop` 启动。原应用开启单实例时，同名实例会转交给已有窗口。若关闭了单实例，仍需避免用两个实例同时操作同一个数据库或 IM 网关。恢复默认入口只需退出后不带参数启动。

### 重复启动和窗口通知

启用单实例后，同名进程先用临时目录中的 `QLockFile` 确认归属。锁不按运行时长失效，正常释放或进程意外结束后可再次启动。共享内存标记和通常长度的监听名称保留旧版兼容性。Unix 上临时路径过长时缩短套接字名称，必要时使用带用户标识的短路径。重复启动的进程最多用约两秒等待接收端开始监听。主窗口异步读取显示请求，未写完的连接在一秒后断开。

窗口通知和进程归属分别判断。通知服务暂时不可用时，已持有文件锁的实例仍负责后台会话。不同用户、不同临时目录、禁用单实例或旧版无法启动监听的情况需要单独核对。

```bash
QT_QPA_PLATFORM=offscreen .venv/bin/python -m pytest -q tests/widgets/test_single_instance.py tests/plugins/test_backend_worker_ownership.py
```

## 装配和所有权

1. `main.py` 在第一次插件发现之前选定分发模式。`--zero-preview` 和 `--zero-desktop` 共用 `zero-desktop` 模式。引擎用 `system_services.entries` 找到 `zero_desktop`。
2. 装配插件仅在 `system_services.uses` 声明 `frontend.desktop`、`desktop.runtime`。它不导入 Qt、模型、存储或宿主单例。任一契约没有实现都会在构造窗口前报错。原入口和新入口共用同一套实现，原入口继续由 Qt 启动。
3. `qt_frontend` 实现 `frontend.desktop`，持有事件循环、真实主窗口、分帧调度和回收。首个会话直接绑定标签管理器。工具重载提醒只需 `service.tool_service:subscribe_reloads`。
4. `extension_host` 实现 `desktop.runtime`，只提供分步启动、重载空闲时长和索引准备。首个会话需要的智能体和钩子同步加载，失败才入队重试。服务商及上下文策略在宿主预热，Qt 不再发起第二套扫描。
5. `service.extension_host:ui_startup` 负责启动计划、加载前复核、错开后台导入和作用域预览。挂载结束与窗口销毁共用幂等释放函数。`ui_sources` 管理动画来源、草稿校验和内置制作资源。启动动画的子进程会复查来源和清单。主题来源也由宿主提供。重载时主题列表暂时为空，Qt 直接取自己的初始颜色，主题就绪后继续使用实际配色。插件市场的启停通过 `apply_component_state` 在宿主完成清理和广播。
6. 工具和模型插件各自持有 watcher。宿主只取来源集合、对齐结果和装卸结果。每轮组件差异探测只读取一次启用集合、禁用键和对应注册来源，不跨轮缓存。探测异常按未知处理。工具等待按当前回合所见的注册项判断是否取消，不会因其他会话仍持有旧版本而一直占用订阅。
7. 市场诊断与安装通过 `service.extension_host:plugin_management` 的 `runtime_snapshots()` 和 `core_plugin_names()` 读取装卸状态和不可停用名单。该内部服务不再导出 `PluginManager` 类，工具注册检测仍使用 `has_tool_register`。
8. 技能的命名空间按启用的技能源解析，指定来源不可用时不回退到同名的其他插件。存储退出只调用历史模块的提交和未写入数据接口，保留失败重试与下次启动恢复。

### 桌面服务边界

| Qt 订阅的服务 | 提供的操作 |
| --- | --- |
| `extension_host:ui_catalog`、`config_schemas` | 查询清单、运行状态、配置声明。列表每次刷新批量取快照，搜索只复用本轮的公开展示文字。 |
| `extension_host:ui_control` | 订阅变更、重试、定向重载、暂停文件监听。窗口销毁只释放自己的订阅，暂停和恢复按次配对。 |
| `extension_host:component_switches`、`mcp_sources` | 读写组件和细项开关、管理 MCP 源。一次展开复用本次细项开关快照，修改后重读。 |
| `model_service:provider_catalog` | 读取服务商资料、余额支持和就绪状态，注册就绪通知。 |
| `context_service:context_editor` | 读取和应用布局、发送前复核、试跑声明可预览的策略。入库试跑必须使用专用临时目录。 |
| `model_service:transport_choices` | 只读取协议名称与标识。 |
| `runtime_service:executor_kinds` | 读取可选的子代理执行器。注册和清理由运行时组件管理。 |
| `tool_service:lsp_settings` | 查询语言服务器状态和安装提示，确认仍待批准的同一启动配置，退出时停止服务。客户端、授权判断和异步循环由工具插件管理。 |

表中省略了能力 ID 的 `service.` 前缀。Qt 在清单中声明这些依赖，通过 `dependencies.py` 的 Zero 链接取操作。其他仍在使用旧接口的插件可独立迁移。窗口内的查询结果不应当作长期授权，重载或执行操作时要重新进入服务。

### 动画与历史重绘

默认完整播放所选启动动画，同时在后台准备会话。首窗就绪不会打断狐狸的 5760 毫秒演出。用户点击跳过、单实例唤起、异常退出或超时仍可提前结束。只有在「设置 → 外观 → 动效」手动开启「就绪后提前进入主窗口」后，才会在首窗就绪时显示窗口并让动画在 140 毫秒内淡出。关闭启动动画和系统减弱动效仍然有效。启动选项下次运行时生效。过渡版本可能自动写入的 `UI.FullStartupAnimation=false` 不会被视为用户同意提前进入。新开关 `UI.EarlyStartupEntry` 默认为关闭。

历史滚动的自适应缓存初始上限为 2 MiB。近期重复曝光的行带按需扩容，每个滚动场景最多 8 MiB。单次扫过的非共享行以及借自原图的像素不另存一份。停止滚动恢复控件、隐藏或切换样式时释放缓存。显式指定的预算不会被扩容。

历史滑块松开后，回复异步排版与滚动定位使用同一段可阅读区域。被标题栏或输入栏挡住的卡片不参与高度补偿，阅读偏移仍按原始视口坐标保存。

### Qt 热更新时序

- 首窗可能早于文件监听启动。后台先调用 Zero 的 `track_sources(refresh_only=True)` 记录可刷新的源码，再进行可选的 UI 预编译。文件监听完成注册后由 `missed_changes()` 补查，避免预编译期间保存的内容被当作起始版本。

- 标题栏在 Zero 完成本批服务注入以后再同步，直接加载和回滚都走同一路径。否则分支控件可能在工作树服务就绪之前就尝试检测，此后一直隐藏。卸载时仍立即摘掉旧控件。
- 欢迎页初次布局、卡片创建与会话切回均按有效页签选择。记忆中的插件已卸载时复用原生首页，保留偏好，在插件重新注册后恢复对应页签。

## 复验

```bash
QT_QPA_PLATFORM=offscreen .venv/bin/python -m pytest -q tests/plugins/test_zero_desktop.py tests/core/test_plugin_host_component_diff.py
QT_QPA_PLATFORM=offscreen .venv/bin/python -m pytest -q drifox-zero/tests -rs
.venv/bin/python tools/verify_zero_desktop.py
.venv/bin/python tools/verify_zero_reload.py --zero-desktop --stress --artifacts .perf_out/zero-desktop/stress
.venv/bin/python tools/verify_zero_reload.py --zero-desktop --stream --artifacts .perf_out/zero-desktop/stream
```

`verify_zero_desktop.py` 在临时分发副本中启动三个隔离的离屏 Qt 进程，按标识比较已发现和启用的插件、工具、服务商、界面命令、设置卡、工作台和已发布服务。它用 Git 在临时目录里初始化一个 main 分支，检查实际数据目录和主要控件位置，并比较 1220 × 800 首屏与 820 × 640 草稿页截图。随后在每个入口卸载并重装工作树插件三次，等待分支标签可见后点击，检查左侧工作树、右侧分享记录和输入草稿。原始记录和图片默认输出到 `.perf_out/zero-desktop/parity/`。差异探测计时为启动完成后的 50 次采样，不代表整机启动时间。

要防止三个入口共同漏掉原有功能，可另传 `--baseline 旧版记录目录`。同一台机器、相同 Qt 配置的旧目录需包含 `result.json`、`stage-chat.png` 和 `stage-compact.png`。发送按钮动画完成后才截图。校验同时对比旧版与当前三个入口，通过后写出 `comparison.json`，列出新增项、各组数量、布局和探测耗时。请为新的一轮指定独立的 `--artifacts` 目录。

`verify_zero_reload.py` 每次只运行一个场景。不加场景参数检查界面更新、错误回滚、服务绑定与状态恢复。还可分别传入 `--history`、`--context`、`--team`、`--team-mail`、`--subagent`、`--mailbox` 和 `--handoff`。启动的是真实应用和本地测试服务，使用临时会话、模拟模型响应与本机 IM，测试不操作用户现有窗口。WASI 场景需要[单独配置运行时](managed-extensions.md)。

空配置下，`system-team` 和 `capability-manager` 的工具分别受团队开关和 AI 接管开关约束。差异探测会把清单声明但未注册的工具列在 `probe.missing` 中。该字段是补载候选列表，不能直接用来统计功能丢失。不得为了消除提示强行启用这些工具。

## 启动性能对照

在仓库根执行以下命令，基线参数填写本地可信的原版提交。两组都使用工作区当前的 Zero 和本机依赖。每一轮都把应用复制到新的离屏目录，单独使用空数据、相同解释器和无项目字节码的源码，保留依赖包缓存和操作系统文件缓存。不会切换 Git 工作树或写入已有用户配置。

```bash
.venv/bin/python tools/perf/benchmark_zero_desktop.py --baseline ea567b986 --pairs 8 --artifacts .perf_out/zero-desktop/startup-default
.venv/bin/python tools/perf/benchmark_zero_desktop.py --baseline ea567b986 --pairs 8 --no-animation --artifacts .perf_out/zero-desktop/startup-off
```

每对交换先后顺序。计时起点是创建子进程前，`input_ms` 要求主窗口、会话和输入框都可见，输入框可编辑，发送 Qt 键盘事件并在下一轮事件循环读回字符。`ui_ms` 单独观察界面插件分帧加载完成，之后复核已加载插件与工具清单。默认等待动画播放完毕，测量包含这段等待。第二条命令仅在临时配置里把启动动画设为关闭，用来区分应用准备时间和动画等待。

`timing.json` 保留每次环境检查和原始数据。每次启动另执行七批、每批五十次组件差异检查，取各批每次平均耗时的中位数为本进程样本。跨进程统计使用中位数和极差。只有组间差异达到组内最大极差两倍，且两组各自极差均不超过中位数的 30% 时才输出变化百分比。离屏测量无法代表实际屏幕第一帧、用户历史数据规模或在线模型用时。

### 离屏交互对照

比较两个都支持 Zero 桌面入口的版本时，可以使用同一个入口，配合 `--interactions` 核对相同数据下的操作。将提交号替换为本地可信的对照版本。

```bash
.venv/bin/python tools/perf/benchmark_zero_desktop.py --baseline f1eea11ae --zero-baseline --interactions --pairs 5 --artifacts .perf_out/qt-default
.venv/bin/python tools/perf/benchmark_zero_desktop.py --baseline f1eea11ae --zero-baseline --interactions --no-animation --pairs 5 --artifacts .perf_out/qt-off
```

每个进程在启动后执行 24 次按键与输入框抓图，交替点击 10 次 Servo 历史列表并核对目标会话、回复卡及视口，再在原 Qt 插件设置页连续过滤 10 个前缀。每次等待过滤生效、核对实际可见的插件名称并抓取窗口。两组的工具、界面插件和每个前缀的命中列表必须一致。历史卡片就绪记入 `switch_ms`，过渡遮罩完全消失并再次抓图记入 `clear_ms`。首屏仍等待排版和定位稳定，就绪后使用 80 毫秒点击反馈动效完成交接。离屏测量不包含系统桌面合成、显示器刷新或真实模型网络耗时。

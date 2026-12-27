# 插件权限、独立服务与开发验证

## 更新时会发生什么

插件市场在确认页分别显示主插件和当前要安装或升级的前置插件。旧索引缺少能力声明时会先尝试获取远端清单，无法取得的项会显示明确警告。只有信任发布者时才继续。旧版兼容授权可能覆盖本入口全部宿主能力，跨插件服务仍须逐项声明。

- 确认与本次来源、版本、清单、依赖计划绑定。新页面还会核对单次确认票据，旧页面的单参数接口保留。安装器在临时目录读取实际清单。下载包超出预览范围时，先停止本次安装，再到市场重新审查。摘要不符或清单复核失败后不会自动切换备用源。
- 单项更新需要扩大权限时显示差异。批量、定时和工具更新没有新增授权，已装插件以磁盘上的清单和已有确认记录为上限。安装工具继续使用原有危险操作审批，索引提供能力声明时还会核对下载结果。旧索引缺少声明时建议从市场手动安装。
- 下载和复核完成后才通知主线程释放旧界面。替换失败会尝试还原原目录并恢复已释放的插件。已成功安装的前置插件保留。依赖包安装仍按原有方式独立报告，插件代码已经造成的外部副作用无法撤销。
- 已审查的安装会写入 `<数据目录>/plugin_grants/<插件名>.json`。只记录身份、版本、确认时间、声明与隔离模式。受管更新按实际安装的声明缩小授权。重新发现、缓存恢复和定向热更新都会检查收据。新增未确认能力、撤掉隔离或损坏收据会阻止加载。检查市场详情中的本地授权，在确认当前代码来源和权限后再复核。
- 过去未生成收据的插件与开发链接沿用原加载路径。收据用于发现权限变化，不能防止有本机写权限的代码删除或改写授权文件。清单审核也不能限制同进程代码对文件和网络的直接访问。

## 哪些服务适合按需启动

低频调用且可停止的纯计算服务可以使用下面的配置。需要常驻监听、定时器或极低首调延迟的服务保留原有启动方式。进程内插件、原有独立服务和 Qt 界面的默认模式均不变。

```json
{
  "name": "echo-demo",
  "api_version": 2,
  "components": {"services": true},
  "capabilities": ["service.echo-demo:ping"],
  "service_process": {
    "actions": ["ping"],
    "lazy": true,
    "idle_timeout_ms": 30000,
    "restart_limit": 2
  }
}
```

```python
# services/__init__.py
def register_services(pool):
    pool.provide("service.echo-demo:ping", lambda: "pong")
```

消费者在自己的清单中声明 `service.echo-demo:ping`，通过 `await pool["service.echo-demo:ping"]()` 调用。独立服务的 `actions` 必须与运行时实际导出完全一致。

| 设置 | 默认 | 生效范围 |
| --- | --- | --- |
| `lazy` | `false` | 首次注册只制作源码快照，首次调用启动进程并检查健康状态。并发首调用同一个进程 |
| `idle_timeout_ms` | `0` | 关闭回收。启用时为 250 至 86400000 毫秒。周期检查时只回收无正在执行调用的进程，实际回收可能晚一个检查周期 |
| `restart_limit` | `0` | 每代每分钟允许 0 至 10 次无状态服务重启。有可回退的旧代时优先回退。失败调用不会自动重放 |
| `sandbox` | 省略 | 实验值 `"scoped"` 只在 macOS 源码模式可用，其他平台、打包模式或初始化失败会拒绝执行 |

同一清单下的源码更新即使在休眠期间也会试载新代。注册、恢复或健康检查未通过时保留旧代。旧会话绑定的无状态版本可从对应快照唤醒。快照会占用临时磁盘，适合代码和资源较小的服务。需要保留内存状态时实现 `LIVE_SCHEMA`、`dump_live()` 和 `restore_live(schema, saved)`。导出应快速、无副作用且可以往返 JSON。恢复成功必须明确返回 `True`。未实现导出时按无状态处理。检查点只在宿主内存中保存，不能替代持久化或崩溃恢复。详见[状态迁移示例](plugin-reload.md#将有原生依赖的服务放入独立进程)。

`scoped` 供可信的纯计算服务试用。子进程在导入服务前清空 Python 环境变量并应用 macOS 限制，仅开放本代服务副本、标准库和部分系统文件的读取。本机已验证外部测试文件读取、文件创建和端口绑定被阻止。实现依赖 Apple 已标为不再支持的 `sandbox_init`。它没有经过完整安全审计，不能据此运行不可信代码。普通独立进程仅限制故障传播。在线移除 `scoped` 会被拒绝。

## 不安装插件也能验证

以下命令使用源码版的 Python 环境。`check` 只做静态检查，`test` 和 `preview` 会执行入口，只能使用可信源码。

```bash
python cli.py plugin init ~/work/echo-demo --template process
python cli.py plugin check ~/work/echo-demo --strict
python cli.py plugin test ~/work/echo-demo --strict --json
python cli.py plugin test ~/work/reader --with-plugin ~/work/echo-demo --json

python cli.py plugin init ~/work/echo-tool --template tool --service service.echo-demo:ping
python cli.py plugin check ~/work/echo-tool --strict

python cli.py plugin init ~/work/status-panel --template web-list --title 状态列表
python cli.py plugin preview ~/work/status-panel --out ~/work/previews --json
```

- 默认 `service` 模板沿用进程内执行。`process` 和 `scoped` 创建可休眠的独立服务。`test` 触发真实进程握手和健康检查，并覆盖重新发布与释放。试载不会猜测参数或执行任意业务动作。
- `reader` 代表已有的同级消费者目录。可以按依赖顺序重复 `--with-plugin`，只加载指定的普通服务。所有目录通过静态检查后才开始试载，严格模式也会检查前置插件的警告。先重新加载前置插件，检查主插件的服务集合和绑定，再重新加载主插件。需要断言业务结果时使用 `PluginTestRuntime(..., dependencies=[...])` 显式调用。
- `tool` 模板生成一个单独的同步工具插件，调用指定的无参异步服务。清单只声明这一项服务和对应的前置插件。工具入口在宿主内运行，默认按危险操作审批，独立服务处理业务。先加载服务插件，再加载工具插件，注册工具时不唤醒服务。工具实现按调用查找服务，更新服务源码不必重新注册工具。
- `native`、`web` 和 `web-list` 生成原生卡片、Web 卡片和长列表。`preview` 在离屏宿主生成窄屏与宽屏截图，输出目录须在插件目录外。多入口插件可传 `--entry`。预览不代表真实桌面输入验收。

## 复测按需启动

`python -m benchmarks.bench_plugin_activation` 交替运行两种配置各三轮，每轮生成 12 个临时服务，只调用其中一个。按需组启用 500 毫秒回收。立即调用和等待所有服务准备完毕后再调用分两次启动测量。进程数按存活的服务子进程统计。RSS 相加包含重复的共享页，排除宿主、资源跟踪进程与磁盘快照。

| 本机 macOS 源码版，三轮中位数 | 预启动 | 按需启动 |
| --- | ---: | ---: |
| 注册返回 | 4.06 ms | 5.71 ms |
| 从启动到立即调用拿到结果 | 93.27 ms | 63.22 ms |
| 准备完成后首次调用 | 0.30 ms | 59.40 ms |
| 连续 50 次调用的中位数 | 0.101 ms | 0.114 ms |
| 连续 50 次调用的 P95 | 0.157 ms | 0.158 ms |
| 调用前、调用后、空闲 1.25 秒的进程数 | 12 / 12 / 12 | 0 / 1 / 0 |
| 调用后服务子进程 RSS 合计 | 382.58 MiB | 31.63 MiB |
| 空闲后服务子进程 RSS 合计 | 382.58 MiB | 0 MiB |
| 空闲后再次调用 | 0.57 ms | 66.67 ms |

以上只衡量 DriFox 两种配置下的小型本地服务。多服务同时使用、真实模型调用、较大插件、不同平台或完整桌面启动需要单独测量。


## 开发命令的本机对照

运行 `python -m benchmarks.bench_plugin_validation --hana-server /path/to/installed/server`。脚本需要已信任的本机 Hana Server 分发包。分别使用两个产品的脚手架在临时目录创建一个后端样例，设置独立的用户和应用数据目录。每个命令先预热一次，再交替先后顺序各运行六次。仅在子进程成功结束、JSON 结果显示真实后端就绪时记录命令耗时。生成模板的耗时未计入。

| 样例和命令 | 六轮范围 | 中位数 |
| --- | ---: | ---: |
| DriFox `process` 模板，`plugin test DIR --strict --json` | 148.85 至 164.80 ms | 159.66 ms |
| HanaAgent 1.6.74-beta `tool` 模板，`validate-app.mjs --dir DIR --smoke --json` | 898.98 至 989.67 ms | 923.07 ms |

DriFox 在独立服务中注册 ping，验证进程健康、重新发布与释放。Hana 使用随包 Node 26.13.1 检查 App 清单、图标、SDK 与单工具 AppHost 加载。两套模板、语言和验证范围不同。该结果只能比较开发者运行这两个命令的等待时间。桌面启动、相同业务的调用性能、模型响应、隔离强度和生态成熟度需要另外评估。

## 热更新复测

在 macOS 源码版、Qt 离屏模式下运行以下命令。两项都在独立副本中修改正在使用的界面代码。流式场景使用本地测试模型。

```bash
QT_QPA_PLATFORM=offscreen python tools/verify_zero_reload.py --stream
QT_QPA_PLATFORM=offscreen python tools/verify_zero_reload.py --stress
```

- 流式生成过程中更换前端，桌面和 IM 分别交付并保存 640 段。并行版本、不同会话、草稿、回复信息、独立服务崩溃恢复，以及原生界面后台进程的异常、崩溃与挂起处理均通过检查。
- 连续编辑大模块 20 次，从保存到界面可见变化的中位数为 71.95 ms，P95 为 76.13 ms。主线程提交耗时 P95 为 3.00 ms。使用 2 ms Qt 计时器，更新期间记录到的最大间隔为 6.00 ms，空闲对照最大间隔为 2.73 ms。
- 布局更新成功 50 次，另外注入 10 次失败，均回滚。50 次按钮调用均只触发一次。每 10 次采样并回收后，旧按钮引用剩余 0，控件数 276，宿主进程 RSS 约 401.4 MiB。这些是固定时点采样，未测瞬时峰值和长时间使用后的内存。

# 插件权限、独立服务与开发验证

## 在两个入口之间校对项目

只开发服务时可单独安装 Zero。下面的两个入口共用同一份插件、运行时授权逻辑和 JSON 回归用例。命令在仓库根目录执行，使用可信 Node.js 24+ 和空的临时目录。

```bash
work="$(mktemp -d)"
python -m drifox_zero init "$work/stats" --template typescript-data
python cli.py plugin init "$work/report" --use stats:summarize
python -m drifox_zero init "$work/panel" --template frontend --use report:run
printf '%s\n' '[{"operation":"request","args":[[2,3]],"expect":{"count":2,"sum":5,"min":2,"max":3}}]' > "$work/cases.json"
python cli.py plugin test "$work/panel" --with-deps --use-path --strict --cases "$work/cases.json" --json
python -m drifox_zero run "$work/panel" --with-deps --use-path --args '[[2,3]]' --json
```

`--use-path` 仅为选中的服务临时采用本机 Node.js 和 Swift。生产宿主应按插件目录显式配置可信路径。普通服务和独立前端插件通过能力池协作。以下原生 UI、预览、卡片和用户目录命令由 DriFox 适配。

## 用目标语言直接开发界面

选一种方式即可。三种模板都在侧栏注册卡片，插件目录只有清单和目标语言源码。插件业务通过标准输入输出收发 JSON，不传图片。需要调用宿主服务时，沿用下文的独立服务与能力池，不能通过 UI 协议直接调用宿主。

| 模板 | 编辑入口 | 谁创建控件 | 保存后可以更新什么 |
| --- | --- | --- | --- |
| `typescript-ui` | `ui/view.mts` | 宿主根据声明创建原生 Qt 控件 | 控件、顺序、绑定、业务逻辑 |
| `node-ui` | `ui/view.mjs` | 同上 | 同上 |
| `swift-ui` | `ui/View.swift` 和 `ui/main.swift` | Swift 创建并持有 AppKit 控件 | 业务、标题、按钮文案、间距及其他由视图开放的属性。修改编译后的视图代码需要重新编译、授权并重启宿主 |

### 直接试用 TypeScript 或 JavaScript

在仓库根目录激活项目环境。下面的示例在临时数据目录中开发，使用支持类型擦除的 Node.js 24 或更新版本。请在独立终端执行，桌面单实例运行时可单独使用 `plugin test`。

```bash
export DRIFOX_DATA_DIR="$(mktemp -d)"
panel="$DRIFOX_DATA_DIR/plugins/hello-panel"
python cli.py plugin init "$panel" --template typescript-ui --title "问候"
python cli.py plugin test "$panel" --runtime "$(command -v node)" --strict
export DRIFOX_SERVICE_RUNTIMES="$(python -c 'import json,pathlib,sys; print(json.dumps({str(pathlib.Path(sys.argv[1]).resolve()):{"node":sys.argv[2]}}))' "$panel" "$(command -v node)")"
python main.py
```

打开侧栏的“问候”，输入名字，按回车或点确认。保存 `ui/view.mts` 后，同一 ID、同一类型的输入框会保留。使用纯 JavaScript 时将模板换为 `node-ui`。两者都只需要修改 `ui(message)`。模板已处理协议、错误和进程启动。

### 在 macOS 内嵌真实 AppKit 视图

安装 Swift 工具链后，在仓库根目录运行 `python -m tools.verify_native_stdio_ui`。该命令用临时目录编译示例，在禁止激活的隐藏 Cocoa 窗口中检查原生视图父子关系、输入、替换选区、连点、布局更新、撤销、重做、试载失败回退、恢复和回收。它不会启动日常桌面，也不会在 pytest 中改变 Qt 平台。

自己开发时，在独立终端中执行下列命令。示例只对刚生成且已核实的本地源码有效。不要把从陌生来源下载的代码直接交给编译器或授权给宿主。

```bash
export DRIFOX_DATA_DIR="$(mktemp -d)"
panel="$DRIFOX_DATA_DIR/plugins/swift-panel"
python cli.py plugin init "$panel" --template swift-ui --title "原生问候"
python cli.py plugin test "$panel" --runtime /usr/bin/swift --strict
python cli.py plugin build-view "$panel" --out "$DRIFOX_DATA_DIR/Panel.dylib" --json > "$DRIFOX_DATA_DIR/view.json"
export DRIFOX_NATIVE_VIEWS="$(python -c 'import json,sys; print(json.dumps(json.load(open(sys.argv[1]))["DRIFOX_NATIVE_VIEWS"]))' "$DRIFOX_DATA_DIR/view.json")"
export DRIFOX_SERVICE_RUNTIMES="$(python -c 'import json,pathlib,sys; print(json.dumps({str(pathlib.Path(sys.argv[1]).resolve()):{"swift":"/usr/bin/swift"}}))' "$panel")"
python main.py
```

`plugin test` 连续两次验证业务进程挂载和关闭，不加载动态库。`build-view` 只支持单文件 Swift 视图，输出到插件目录外的新文件，返回真实目录、动态库路径与 SHA-256。它不更改桌面权限。示例环境变量仅对本终端启动的进程生效。多插件环境请将各目录下的授权合并为同一 JSON 对象。

**原生库拥有宿主进程权限。** 业务子进程可以在后台超时和回收。原生库的初始化、视图创建、更新和释放在主线程执行，库出错可能阻塞或终止整个宿主。仅加载可信库，摘要用于匹配已核实的二进制，不能判断其是否可信。启用 `DRIFOX_REQUIRE_ISOLATED_UI=1` 时会拒绝 AppKit 原生库。已经装入的 Swift / Objective-C 类型可能仍被系统持有，宿主保留库直到进程退出。撤回权限后请退出并重启以完全卸载代码。

Swift 直接返回 `NSView`，由 `QMacCocoaViewContainer` 将该视图挂入当前窗口。系统负责文本编辑、选区和控件事件。只要能提供相同 C ABI 和有效的 macOS 原生视图，其他语言也可以实现以下三个入口。指针只能在同一进程内使用。

```c
#include <stddef.h>
#include <stdint.h>
typedef void (*emit_fn)(const void *bytes, size_t length);
void *drifox_create_v1(emit_fn emit);
int32_t drifox_patch_v1(void *view, const void *bytes, size_t length);
void drifox_release_v1(void *view);
```

创建函数返回持有一次引用的视图。更新函数接收 UTF-8 状态差量，成功返回 1。控件在主线程调用 `emit`，提交含 `id`、`event` 和 `patch` 的 JSON 对象，最多 65536 字节。所有字节指针仅在调用期间有效。释放时必须注销回调并释放引用，之后不能再调用 `emit`。

### 自定义语言对接 stdio

清单包含 `"components":{"ui":true}`、`"capabilities":[]` 和下列配置。运行时由宿主指定，入口位于 `ui/` 下，不能混用其他执行入口。

```json
{"ui_worker":{"view":"controls","title":"问候","stdio":{"runtime":"node","entry":"main.mjs"},"timeout_ms":5000}}
```

每行一个 UTF-8 JSON 数组。下例首行由插件输出，随后依次为宿主请求和插件响应。原生库使用 `"view":"appkit"`，挂载响应省略 `controls`。

```jsonl
[0,true,["ui"]]
[1,"@health",[],{}]
[1,true,true]
[2,"ui",[{"type":"mount","state":{}}],{}]
[2,true,{"defaults":{"name":""},"controls":[{"id":"name","type":"input","bind":"name"},{"id":"hello","type":"label","bind":"greeting"}],"patch":{"greeting":"请输入名字"}}]
[3,"ui",[{"type":"event","id":"name","event":"change","patch":{"name":"小林"},"state":{"name":"小林","greeting":"请输入名字"}}],{}]
[3,true,{"patch":{"greeting":"你好，小林"}}]
```

- 控件支持 `input`、`textarea`、`number`、`checkbox`、`button`、`label`，`bind` 指向状态键，`enabled` 和 `visible` 指向布尔状态键。每张卡片拥有独立进程和状态，关闭时释放。跨关闭持久化需要插件自己实现。
- 同一视图内串行处理，合并相邻的同字段 `change`，保留 `submit` 和 `click` 的顺序。待处理队列达到 32 项时暂停接收新操作，待积压下降后恢复。事件只返回 `patch`。每次挂载最多 128 个控件、128 个状态键。值限布尔、安全整数或最多 16384 个字符的字符串，状态总计最多 256 KiB。
- 保存时先在后台启动候选进程，验证协议、授权及源码版本，再应用新状态。试载失败继续使用上一版。当前连接中断、权限撤回或超时会停用该连接，修复后重新加载。不会自动重放已发送的点击。标准输出只写协议，错误写到标准错误。
- 普通 stdio 进程继承当前用户的操作系统权限。协议不提供操作系统沙箱，也不传输另一个进程的原生视图对象。Windows 和 Linux 的直接原生挂载需要各自的平台实现。

## 用一个函数接上服务和卡片

先在仓库根目录激活 Python 环境。下面用本机已安装且可信的 Node.js，模板不需要安装 npm 包。命令适用于 macOS 和 Linux，在 PowerShell 里把 `"$(command -v node)"` 换成 `(Get-Command node.exe).Source`。

```bash
python cli.py plugin init ./hello --template node --with-card
python cli.py plugin test ./hello --strict --runtime "$(command -v node)"
python cli.py plugin run ./hello ping --runtime "$(command -v node)"
python cli.py plugin preview ./hello-card --out ./previews
```

第三条命令输出 `pong`。改 `hello/services/actions.mjs` 后再执行它。只改返回值时不用碰注册表、通信代码或卡片。

```js
export function ping() {
  return "你好，DriFox"
}
```

想从第一天就使用自己的操作名，可以直接生成 `read_weather` 函数、清单、能力契约和对应卡片。

```bash
python cli.py plugin init ./weather --template node --action read_weather --with-card
```

生成器会打印一条试运行命令。`--action` 也适用于 Python 服务和 `data`，名称以小写字母开头，最多 64 个小写字母、数字或下划线。改业务后记得更新契约摘要和签名。模板的健康检查不会调用业务函数，业务行为用 `run` 验证。

- `hello` 是服务，`hello-card` 是调用它的原生 Qt 卡片。两者分别声明权限、分别重载。卡片在后台调用服务，界面只显示有限长度的纯文本。预览用于检查窄屏和宽屏，真正联调时要同时加载两个目录。
- `plugin check DIR --strict` 不运行插件。`test` 会真实启动、探测、重载并释放，不猜测业务参数。`run` 只调用目标插件实际发布的 `service.<目录名>:<操作名>`。请只对可信代码使用试载、调用和预览。
- `--with-card` 也支持默认 Python 服务和无参的 `process`、`scoped`、`wasi`、`swift` 模板。已有服务可用 `--template service-card --service service.hello:ping`。只写前端可用 `native`、`web` 或 `web-list`，给模型提供工具可用 `tool`。TypeScript 独立服务使用下方的 `typescript` 或 `typescript-data`。
- 添加或改名时，同步修改 `.drifox-plugin/plugin.json` 中的 `service_process.actions`、`capabilities` 和 `service_contracts`，并更新使用方的依赖。只导出要发布的函数，内部辅助函数不要导出。服务报告的操作集合必须与清单一致。

### 用 TypeScript 直接发布 DriFox 服务

`typescript`、`typescript-data`、`node` 和 `data` 都走与 [Swift 示例](../../drifox-zero/examples/stdio-swift/worker.swift) 相同的 `service_process.stdio` 接口。宿主启动可信的程序，通过标准输入发送请求，从标准输出读取逐行 JSON 响应。三种语言共享握手、健康检查、调用、热重载和撤权流程。

```bash
python cli.py plugin init ./hello-ts --template typescript --with-card
python cli.py plugin test ./hello-ts --strict --runtime "$(command -v node)"
python cli.py plugin run ./hello-ts ping --runtime "$(command -v node)"
```

TypeScript 直接使用支持原生类型擦除的 Node.js，建议 24 或更新版本。通信入口 `services/main.mjs` 与 JavaScript 模板共用，业务只需修改 `services/actions.mts`，例如将返回内容改为下面的文字。

```ts
export function ping(): string {
  return "你好，TypeScript"
}
```

可以用 `--action read_weather` 指定操作名，配套原生 Qt 卡片会同步使用它。桌面授权里的运行时标识仍为 `node`。启动桌面并加载插件后，保存 `.mts` 会触发热更新。JS 和 TS 代码都应把标准输出留给协议，避免在业务里调用 `console.log`。模板不依赖 npm、MCP 或预编译，类型擦除不会执行静态类型检查。若安装了 TypeScript，可选用 `tsc --strict --noEmit --module nodenext --target es2022 hello-ts/services/actions.mts` 检查类型。

```bash
python cli.py plugin init ./stats-ts --template typescript-data --with-card
printf '[[2,5,10]]\n[[-3,8]]\n' | python cli.py plugin run ./stats-ts summarize --jsonl --runtime "$(command -v node)"
```

两行各返回一批统计，求和结果分别为 17 和 5。需要兼容现有 MCP 客户端时才选 `mcp-typescript`。它同样走 stdio，消息格式为 MCP JSON-RPC。要迁移已有 MCP 服务，先把业务逻辑提取为 `actions.mts` 的导出函数，再核对清单与调用方的服务 ID。只改清单无法转换两种协议。

### 用 Swift 发布服务

```bash
python cli.py plugin init ./hello-swift --template swift --action read_status --with-card
python cli.py plugin run ./hello-swift read_status --runtime "$(command -v swift)"
```

编辑 `services/main.swift` 中的 `handle` 函数。它接收位置参数数组，返回能写入 JSON 的值。返回 `nil` 表示拒绝这次调用。握手、健康检查和消息分帧由模板完成。这里使用带 Foundation 的 Swift 解释器。需要 AppKit 视图时另选 `swift-ui`。

### 在桌面启用外部服务

`--runtime` 只授权本次 CLI 进程。桌面宿主需要在启动前配置环境变量 `DRIFOX_SERVICE_RUNTIMES`，按**插件真实绝对路径**和**运行时标识**查找可信的可执行文件。以下示例假定已将两个完整目录放到宿主数据目录下的 `plugins/`，请换成实际路径。也可在未运行宿主的用户插件目录直接创建。跨语言服务不支持 `plugin link`。

```bash
export DRIFOX_SERVICE_RUNTIMES='{"/Users/example/.drifox/plugins/hello":{"node":"/opt/homebrew/bin/node"}}'
```

下面的 macOS、Linux 示例使用临时数据目录，避免影响日常配置。先退出正在运行的单实例桌面程序，再在仓库根目录执行。执行前请确认 `command -v node` 指向可信的 Node.js。子 shell 退出后不会保留环境变量。

```bash
(
  set -e
  export DRIFOX_DATA_DIR="$(mktemp -d)"
  plugin_dir="$DRIFOX_DATA_DIR/plugins/numbers"
  python cli.py plugin init "$plugin_dir" --template data --with-card
  export DRIFOX_SERVICE_RUNTIMES="$(python -c 'import json,sys,pathlib; print(json.dumps({str(pathlib.Path(sys.argv[1]).resolve()): {"node": sys.argv[2]}}))' "$plugin_dir" "$(command -v node)")"
  python main.py
)
```

运行时必须位于插件目录之外。清单不接受命令、参数拼接或 shell。授权按目录绑定，同名的其他目录不会继承。请同时确认这个目录中的代码可信，**普通子进程仍能以当前用户权限访问系统资源**。宿主不传递环境变量，Windows 只保留可用的 `SystemRoot` 和 `WINDIR`。不能把 `stdio` 与 Python 沙箱组合，强制 WASI 的宿主会拒绝该服务。受管更新改变运行时或入口需复核，市场索引及预览应包含实际的 `service_process`。

在左侧自定义插件栏点击卡片名，或在输入区用同名斜杠命令打开。临时目录示例对应 `/numbers-card`，上面的问候示例对应 `/hello-card`。

在问候卡片中点击“获取结果”，保存 `actions.mjs` 再次点击。正常更新会切换服务，语法错误、操作不符或健康检查失败时，同一服务的旧健康实例仍可响应。修好后保存即可重试。停用或撤权会关闭相应入口，不能靠回退绕过授权。独立服务无法撤销已写出的文件、网络请求等外部副作用。

### 一行一批处理数据

```bash
python cli.py plugin init ./stats --template data
printf '[[1,2,3]]\n[[5,8]]\n' | python cli.py plugin run ./stats summarize --jsonl --runtime "$(command -v node)"
```

输入的每一行都是位置参数数组。双层括号表示把一组数字作为一个参数。第一行返回 `{"ok":true,"line":1,"result":{"count":3,"sum":6,"min":1,"max":3}}`，第二行独立统计得到总和 13。单次输入也可用 `--args '[[1,2,3]]'`。CLI 每次读取一行，等待结果并输出后再读下一行。失败时报告阶段和所在行，停止后续处理。已完成的批次不会自动重放。每行输入和每个跨语言协议帧上限均为 4 MiB，分批时要给协议字段预留空间。

要直接操作数据，可在创建时加 `--with-card`。例如 `python cli.py plugin init ./numbers --template data --with-card`。配套卡片用原生 `QLineEdit` 接收数字数组，按回车或点“计算”都会调用独立进程，结果显示在可选中和复制的 `QPlainTextEdit`。这条调用链传递 JSON，运行时不使用预览截图。卡片输入限 8192 个字符，长任务用上面的分批命令。

模板使用 JavaScript `Number`，精确大整数、金额或长时间累加应选用匹配的数字类型和编码。大文件可在调用端分批合并统计量。此示例验证单机流式处理，未提供分布式作业调度。[批处理与重载实测](../perf/perf-ledger.md#plugin-stdio-20261229)给出了测量方法。

### 让其他语言发布服务

外部程序只需读写 UTF-8 JSON Lines。可从 `node` 模板开始，保留能力声明，替换 `services/` 下的业务和入口文件。清单中的进程片段如下。

```json
{"service_process":{"actions":["ping"],"stdio":{"runtime":"node","entry":"main.mjs"}}}
```

宿主以该代快照中的 `services/` 为工作目录，执行已授权程序，唯一参数为快照入口的绝对路径。入口须为该目录下单个普通文件名。快照不允许链接。标准输出专供协议使用，每条消息换行并立即刷新，宿主默认丢弃标准错误。不要输出凭据。启动后按下表交互。

| 方向 | 一行消息 | 用途 |
| --- | --- | --- |
| 服务 → 宿主 | `[0,true,["ping"]]` | 报告全部操作 |
| 宿主 → 服务 | `[1,"@health",[],{}]` | 健康检查 |
| 服务 → 宿主 | `[1,true,true]` | 通过检查 |
| 宿主 → 服务 | `[2,"ping",[],{}]` | 序号、操作、位置参数、关键字参数 |
| 服务 → 宿主 | `[2,true,"pong"]` 或 `[2,false,"Error"]` | 原序号、成功标记、结果或错误 |

只传有限 JSON 数字。Node 模板用位置参数或一个对象接收输入，不接受关键字参数。每个实例串行执行，`max_pending` 限制接纳量为 1 至 4。支持按需启动、空闲回收和有限重启，超时或崩溃后不自动重放失败请求。跨语言进程按无状态服务管理，休眠和换代不迁移进程内变量。服务通过返回值与调用方通信，不能通过此协议反向调用宿主。

编译型语言可让宿主启动可信的程序，把配置作为入口。参见 [Swift 工作进程](../../drifox-zero/examples/stdio-swift/worker.swift) 和[配套清单](../../drifox-zero/examples/stdio-swift/swift-demo/.drifox-plugin/plugin.json)。以下命令使用本机 Swift 编译器。

```bash
example=drifox-zero/examples/stdio-swift
out="$(mktemp -d)"
swiftc "$example/worker.swift" -o "$out/worker"
python cli.py plugin run "$example/swift-demo" ping --runtime "$out/worker"
```

这里监听的是 `services/config.json`。重新编译或更换宿主可执行文件由部署方负责，插件目录内的保存只负责服务快照换代。

## 在插件市场查找插件

默认排序优先显示名称或标识完全匹配的插件，其次是开头匹配、名称中包含关键词，最后是简介和标签等信息匹配。手动选择的排序方式优先。清空搜索框立即恢复列表。市场已加载且没有可用更新时，可直接切到已安装插件。

## 更新时会发生什么

插件市场在确认页分别显示主插件和当前要安装或升级的前置插件。旧索引缺少能力声明时会先尝试获取远端清单，无法取得的项会显示明确警告。只有信任发布者时才继续。旧版兼容授权可能覆盖本入口全部宿主能力，跨插件服务仍须逐项声明。

- 确认与本次来源、版本、清单、依赖计划绑定。新页面还会核对单次确认票据，旧页面的单参数接口保留。安装器在临时目录读取实际清单。下载包超出预览范围时，先停止本次安装，再到市场重新审查。摘要不符或清单复核失败后不会自动切换备用源。
- 单项更新需要扩大权限时显示差异。批量、定时和工具更新没有新增授权，已装插件以磁盘上的清单和已有确认记录为上限。安装工具继续使用原有危险操作审批，索引提供能力声明时还会核对下载结果。旧索引缺少声明时建议从市场手动安装。
- 下载和复核完成后才通知主线程释放旧界面。替换失败会尝试还原原目录并恢复已释放的插件。已成功安装的前置插件保留。依赖包安装仍按原有方式独立报告，插件代码已经造成的外部副作用无法撤销。
- 已审查的安装会写入 `<数据目录>/plugin_grants/<插件名>.json`。只记录身份、版本、确认时间、声明与隔离模式。受管更新按实际安装的声明缩小授权。重新发现、缓存恢复和定向热更新都会检查收据。新增未确认能力、撤掉隔离或损坏收据会阻止加载。检查市场详情中的本地授权，在确认当前代码来源和权限后再复核。
- 过去未生成收据的插件与开发链接沿用原加载路径。收据用于发现权限变化，不能防止有本机写权限的代码删除或改写授权文件。清单审核也不能限制同进程代码对文件和网络的直接访问。

## 第三方服务的进程边界

桌面宿主保持原有装载方式。启动前指定 `DRIFOX_REQUIRE_ISOLATED_SERVICES=1`，用户目录与 Claude 目录中包含服务组件的插件必须声明 `service_process`。发现和恢复缓存时都会检查来源，清单自报 `type: system` 无法豁免。未适配的混合插件会被整体标为阻止加载。需要继续使用它时，可把依赖宿主对象的部分拆到可信插件中。该开关只针对宿主管理的服务插件，独立引擎没有内置第三方目录分类。第三方 UI 另有 `DRIFOX_REQUIRE_ISOLATED_UI=1`。两个开关均不提供操作系统沙箱。

声明 `service_process`、`ui_process` 或 `ui_worker` 后，工具、服务商与运行时组件加载器会拒绝在宿主执行其附带的 Python 入口。兼容无清单的旧入口，存在却无法核实的清单会阻止执行。原生视图模式 `ui_worker` 仍由可信的宿主视图与独立业务进程配合。

### 通过 WASI 限制纯 Python 服务

源码模式可在 `service_process` 里加 `"sandbox": "wasi"`。只有宿主能指定运行时路径、解释器、启动参数和目录映射。服务在单独的 Wasmtime 进程中使用 CPython WASI，预开放只读标准库和本代只读快照（含协议辅助代码）。不透传宿主环境、网络或额外的宿主目录。标准输入输出用于有长度限制的 JSON 消息，服务注册项必须与清单一致。每个实例限制 128 MiB 线性内存，这个数字不含运行时、编译器和宿主进程。超时关闭出错进程，允许重启时仅后续请求可使用新进程。

将桌面宿主的 `DRIFOX_REQUIRE_ISOLATED_SERVICES` 设为 `wasi` 可要求第三方服务使用该模式。默认关闭，原值 `1` 仍接受普通独立进程。范围为桌面插件管理器识别出的第三方服务，其他工具、Qt、安装器与依赖安装阶段不因此隔离。在线撤掉或更换已有沙箱会被拒绝，受管安装的隔离收据也会在下次发现时复核。运行时缺失、目录无效、启动失败均不会改用宿主解释器执行插件。

**用独立的可信目录安装**。需要 uv、项目 Python 和本地压缩包 [python-3.14.11-wasi_sdk-24.zip](https://github.com/brettcannon/cpython-wasi-build/releases/download/v3.14.11/python-3.14.11-wasi_sdk-24.zip)。这是第三方 CPython 构建，部署前请核对来源与许可。安装脚本校验固定 SHA-256，创建新目录，安装 wasmtime 51.0.0 并复制宿主启动脚本。目录应在插件目录外，仅允许宿主管理者写入。不要使用插件提供的运行时或缓存。升级时在新目录重建后切换路径。

```bash
python -m tools.setup_wasi_runtime ./python-3.14.11-wasi_sdk-24.zip "$HOME/.local/share/drifox-wasi"
export DRIFOX_WASI_RUNTIME="$HOME/.local/share/drifox-wasi"
python cli.py plugin init ./echo-wasi --template wasi
python cli.py plugin check ./echo-wasi --strict
python cli.py plugin test ./echo-wasi --strict --json
QT_QPA_PLATFORM=offscreen python -m pytest drifox-zero/tests/test_service_activation.py -k wasi
```

PowerShell 中使用 `python -m tools.setup_wasi_runtime .\python-3.14.11-wasi_sdk-24.zip "$HOME\drifox-wasi"` 和 `$env:DRIFOX_WASI_RUNTIME = "$HOME\drifox-wasi"`。只在已安装的运行时与平台有对应二进制时可用。本轮在 macOS arm64 源码环境和最小 PyInstaller 目录包完成运行验证。发行配置已增加两个只读引擎辅助文件。Windows、Linux 与完整桌面安装包尚未实机验收。

WASI 服务建立快照时，宿主检查插件目录和服务目录边界，拒绝链接、目录联接和有多个硬链接的文件。已打开文件的链接数须为 1，读完再次核对。若打包工具用硬链接复用依赖，应先复制成独立文件。普通进程模式仍使用原有文件规则。

显式卸载时，宿主关闭该服务各代的存活管道，无需等待正在运行的业务调用释放锁。此后才完成启动的进程拿不到启动许可。回收线程负责等待退出、清理管道和快照。普通版本更新依旧保护进行中的回合。这里的中断能力只适用于 WASI 服务，不能撤销已产生的外部副作用。

宿主和启动器另有一条独立存活管道，与插件的输入输出分开。宿主意外退出后，即使插件陷入死循环，客户机外的监控线程也会终止运行时进程。Windows 通过显式句柄列表传递读端，POSIX 只传递指定描述符。旧版启动器不支持这一协议，已有试验运行时应先用当前安装脚本在新目录重建，再更新 `DRIFOX_WASI_RUNTIME`。

适用于同步注册和同步处理的纯计算服务。调用方仍通过能力池异步调用。依赖本机原生扩展、宿主对象、套接字、线程或任意文件访问的服务需要保留原模式或先拆分。首次启动含 Wasm 编译开销。此模式不能限制插件已经得到的业务数据如何使用，也不提供整个进程的内存配额或宿主级安全审计。参考 [Wasmtime 安全模型](https://docs.wasmtime.dev/security.html) 和 [Python API](https://bytecodealliance.github.io/wasmtime-py/)。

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
| `max_pending` | `4` | 取 1 至 4，限制同一服务正在执行与等候派发的请求总数。超额立即拒绝，进程内仍串行处理 |
| `lazy` | `false` | 首次注册只制作源码快照，首次调用启动进程并检查健康状态。并发首调用同一个进程 |
| `idle_timeout_ms` | `0` | 关闭回收。启用时为 250 至 86400000 毫秒。周期检查时只回收无正在执行调用的进程，实际回收可能晚一个检查周期 |
| `restart_limit` | `0` | 每代每分钟允许 0 至 10 次无状态服务重启。有可回退的旧代时优先回退。失败调用不会自动重放 |
| `sandbox` | 省略 | `"scoped"` 仅 macOS 源码模式，`"wasi"` 需要上方独立运行时。初始化失败时拒绝执行 |

能力池在排队后、冷启动后和交付结果前复核异步调用链。发送前观察到取消或撤权时跳过请求。请求发出后，取消等待或撤权无法撤销外部副作用，宿主不会重放操作，也不会把结果交给已失效的调用者。

独立引擎使用 `await manager.start_async()` 或 `await manager.reload_async(name)` 时等候独立服务试载完成。首次按需启动只制作快照，首次业务调用才唤醒。相同清单换代失败会抛出异常，旧服务仍可调用。异步卸载与关闭等待相关进程回收。Qt 继续使用非阻塞的启动和回收路径。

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

python cli.py plugin init ~/work/ts-demo --template typescript
python cli.py plugin test ~/work/ts-demo --strict --runtime "$(command -v node)"

# 仅用于 MCP 客户端
python cli.py plugin init ~/work/mcp-demo --template mcp-typescript
python cli.py plugin check ~/work/mcp-demo --strict

python cli.py plugin init ~/work/status-panel --template web-list --title 状态列表
python cli.py plugin preview ~/work/status-panel --out ~/work/previews --json
```

- 默认 `service` 模板沿用进程内执行。`process`、`scoped` 和 `wasi` 创建可休眠的独立服务。`test` 触发真实进程握手和健康检查，并覆盖重新发布与释放。试载不会猜测参数或执行任意业务动作。
- `reader` 代表已有的同级消费者目录。可以按依赖顺序重复 `--with-plugin`，只加载指定的普通服务。所有目录通过静态检查后才开始试载，严格模式也会检查前置插件的警告。先重新加载前置插件，检查主插件的服务集合和绑定，再重新加载主插件。需要断言业务结果时使用 `PluginTestRuntime(..., dependencies=[...])` 显式调用。
- [Pulse 请求回放台](../../drifox-zero/examples/pulse/README.md) 演示了多层依赖。对可信的服务项目，`check`、`test`、`run` 可选择 `--with-deps` 自动加载清单中必需的同级服务，或用多个 `--with-plugin DIR` 按顺序指定，两种方式互斥。`check` 仅读取文件。`test` 和 `run` 通过 `--runtime-for 插件名=绝对路径` 为每个外部前置插件分别指定解释器，目标插件自身仍用 `--runtime`。这些参数不修改桌面授权。
- `tool` 模板不传 `--service` 时生成本地字符计数工具，入口为 `tools/entry.py`。传入 `--service` 时调用指定的无参同步或异步服务，清单只声明这一项服务和对应的前置插件，默认按危险操作审批。先加载服务插件，再加载工具插件，注册工具时不唤醒服务。工具实现按调用查找服务，更新服务源码不必重新注册工具。
- `mcp-typescript` 生成无需构建依赖的 Node 24 TypeScript stdio MCP 服务（`server.mts`），清单与 `.mcp.json` 默认关闭。静态 `check` 检查三种 MCP JSON 格式、传输类型、参数类型和常见路径占位符误写，不启动程序；可直接通过 Node 验证协议，再在 DriFox 中由用户明确启用并通过启动确认。它是独立协议进程，不是进程内 Python Zero SDK 插件。源码保存不会自动完成 MCP 服务的原子换代，重新连接前须验证候选程序。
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

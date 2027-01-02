# 桌面插件迁移验收

[兼容矩阵](frontend-compat.json) 固定在 dev 的 aab12c3，历史对照为可用本地快照 56fb997。两份快照只比较内置清单和 Qt 导出，不代表全部已发布社区版本。基线 marketplace.json 的 79 个名称与 plugins/*/.drifox-plugin/plugin.json 一致。未安装外部插件。

## 读矩阵

- contracts 按原 ID 保存 [权限级别, 允许的 surface]。两版 62 项一致。sdk 存储 147 个名称到原绑定的映射。旧导入由 extension_host/loaders/legacy_sdk.py 在已安装插件的命名空间内按公开成员解析，不要全局挂载旧模块。
- historical_declarations 汇总两版相同的 Qt 能力及 service.qt_frontend:* 声明。共 33 份清单、134 对声明，含 Qt 自身。host_tool_exports 单列允许跨进程的六项工具。服务名不等于转授权。
- lookups 以 ID、路径、行号和取用表达式定位基线。扫描 plugins 下非 deps、非 assets 的 Python AST，检查下标、首个字面量实参和显式 SDK 导入。排除注册、目录探测和需求列表。手工复核多参数 use、工具池变量、分享导入分支。examples_and_drivers 单列脚手架和驱动。sdk_imports 收录 110 个显式导入名，包含示例路径。行号仅供基线定位。
- 41 个能力 ID 有静态取用证据，其中 37 个在 Qt 插件之外也有取用。indirect 记录槽位附加授权。declaration_only 的 14 对没有查到直接或已核实的间接取用，不能据此撤权。动态拼接、别名、第三方安装包和未执行分支仍需追踪。源码取用不能证明每次运行都会调用。
- routes 的值为 [分类, 目标, 适用范围]。62 项中 qt 42 项保留桌面语义，split 12 项可由列出的内部服务处理部分业务，private 8 项仅对独立会话有近似命令或查询。另列 14 个桌面服务名。候选目标供 owner 内部实现，不向插件追加能力，也不承诺等价替换。清单不作为运行时授权来源。

## 按调用方迁移

1. history-manager/ui/history_web_page.py 通过 _api 分别取历史读写。读取、归档和重命名可沿 session_storage 的 history 实现。保留草稿、窗口刷新和写权限校验。share-history/ui/cards.py 按记录选择导入会话或投放项目文件，二者不得共用写授权。session.library 有独立高权限及个人会话范围，不能用来替换任意历史访问。
2. mobile-remote/ui/core/bridge.py 仍依赖 model.set、permission.control 和 question.control。仅新建的独立会话适合 configure、permission 和 answer。保留 session_id、request_id、call_id，活动窗口切换后旧请求必须拒绝。system-timer 的调度器与 session.lifecycle 还需要窗口移除事件。
3. file-tree/ui/__init__.py 通过 ui.slots 注册 file:opener，仍需 file.open。窗口、剪贴板、输入、主题、预览卡、原生面板与 host.raw 留在桌面。project.roots 枚举窗口上下文。不得把窗口或服务对象序列化给新前端。
4. Qt 的 register_chat_frontend 通过 frontend_binding 分流。原会话仅借用 session.active，审批和面板分别选择加入。退出释放订阅。独立会话走 session.state / session.command / session.events。Web 模板还经 frontend_actions 逐项核对授权，不能继承所有桌面方法。
5. [Electron 主进程示例](frontend.md) 复用 frontend-gateway/stdio.mjs 和 client.mjs。仅向渲染层暴露选定操作。Swift 的 swift-ui 模板生成 AppKit 视图和 stdio Worker，默认无能力，原生库另需匹配授权。库内未见独立 Electron 或 Swift 聊天应用。语音工具、Zero 示例 Worker 与客户端分开计数。

## 复验

在隔离的 HOME、DRIFOX_DATA_DIR 与 QT_QPA_PLATFORM=offscreen 下运行，使用项目 Python 和 Node。第一条覆盖历史清单、真实 Qt 注册入口、桌面与独立会话分流、历史写隔离、JS 协议和 Swift 模板。第二条使用仓库自带的本地合成模型与真实 CLI。第三条覆盖实际插件和 Qt 控件。AppKit 需要 macOS。

```sh
python -m pytest -q tests/plugins/test_frontend_compat_matrix.py
python -m pytest -q tests/plugins/test_frontend_contract.py::test_headless_cli_im_and_independent_clients
python -m pytest -q tests/plugins/test_stdio_native_ui.py tests/plugins/test_file_tree_capability_fallback.py tests/plugins/test_share_history_transfer.py::test_import_does_not_consult_ambient_qt_sender
```

迁移时可删除已替换的调用方。历史快照不要求继续使用旧接口。保留注册 ID、SDK 绑定和既有权限边界，跨域调整由集成方复核。此补丁不改变 Qt 后端直连计数。

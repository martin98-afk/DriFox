# 模型供应商的 OAuth 登录与云同步

## 使用方式

在「设置 → 供应商」中编辑要使用的连接，点击「登录」，完成浏览器授权后回到 DriFox 保存。使用同一台电脑、同一系统用户的开发版和安装版时，两边选中同一条供应商配置即可共用最新的续期状态。升级后需要重启正在运行的旧进程。

不同设备各自完成一次授权。若云端出现同名的另一条登录，原来的登录会保留。建议给各台设备使用的配置起不同的名字，便于切换。若确实要移除某条配置，请单独删除它。

Codex 报 `refresh_token_reused` 表示服务端拒绝再次使用这枚续期令牌。当前访问凭据可能仍能列模型、发送消息。请在到期前重新登录并保存，避免会话中断。无需删除配置或修改 Codex CLI 的登录。

## 存储与续期

- `drifox_zero.sdk.OAuthCache` 按供应商和原始配置密钥定位记录。同一登录续期时只更新本机记录，保留原始配置和 `config_id`。同一账号多次独立授权仍是不同记录。
- macOS 默认根目录为 `~/Library/Application Support/Drifox/.drifox`，Windows 和 Linux 为 `~/.drifox`。开发版按需导入项目 `.drifox` 下同一索引的较新旧版记录。显式设置 `DRIFOX_DATA_DIR` 后仅使用指定目录。
- 读取以磁盘为准。临期或收到鉴权失败时，按登录加进程锁，在锁内复读、续期并原子替换。缓存文件含敏感数据，按本机私密文件管理，不能加入仓库或整体跨设备同步。
- OpenAI Codex、Anthropic、Kimi Coding、xAI 使用刷新令牌。Meta 用有效的身份凭据签发短期密钥，GitHub Copilot 用 GitHub 凭据换取短期令牌。OpenCode Zen 和 Go 保留组织上下文。CodeBuddy 的后台任务只更新任务数据，避免写回旧令牌。OpenRouter 登录后得到长期 API Key，无需周期性换取。
- 共用 OAuth 客户端对暂时失败设置重试间隔，允许用尚未过期的访问凭据继续请求。明确被拒绝重用、已过期、已失效或被撤销的刷新令牌会停止重试，重新登录后使用新的凭据。

## 同步边界

原有 `API_KEY` 随当前密钥保护模式同步。密码模式使用加密密钥包，钥匙串和明文模式沿用已有的配置同步方式。短期访问令牌和轮换后取得的新续期令牌仅留在本机。云端导入的凭据会留下仅含摘要的本机来源标记。没有匹配本机会话的设备不能拿同步来的原始凭据抢先轮换。

偏好仓库和配置合并都保护同供应商、同端点、同名的 OAuth 换号。空密钥不能覆盖本机已有的登录。由地址和密钥派生的配置 ID 若发生身份冲突，偏好同步会停止覆盖并报告问题。单独删除和普通 API Key 的更新仍按原有规则处理。

## 复测

在项目根目录执行以下命令。发行包验证会使用临时用户目录、虚构凭据和模拟续期响应，依次运行源码、发行包和重新启动的源码进程。不会操作实际桌面或写入真实账号。

```sh
QT_QPA_PLATFORM=offscreen .venv/bin/python -m pytest -q tests/core/test_oauth_sync.py tests/plugins/test_oauth_renewal.py
QT_QPA_PLATFORM=offscreen .venv/bin/python -m tools.verify_oauth_renewal /Applications/Drifox.app
```

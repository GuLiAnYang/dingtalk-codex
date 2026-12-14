# 钉钉私聊接入 Codex

指定一个测试私聊，让 Codex 根据你选定的只读资料回答问题。支持图文消息、短时间内的多条消息合并和分会话上下文。当前版本不包含生产日志或数据库接入。

1. 用 macOS 和 Python 3.11 以上版本运行 `python3 -B -m unittest`，先离线检查。
2. 单独准备已授权的 DWS 和已登录的 Codex CLI。复制 `config.example.toml` 为 `config.local.toml`，填写命令路径、账号配置、发送者、会话和可用模型。保留单会话、触发词和空工作目录的默认设置。
3. 执行 `python3 bridge.py check` 核对配置，再用 `python3 bridge.py probe` 测试沙箱和模型。消息、图片和选中的资料可能送往模型服务，请只使用允许共享的示例数据。
4. 执行 `python3 bridge.py run --observe` 连接钉钉，在指定私聊发送「QA帮查 接入测试」。观察模式不会回复。核对匹配后用 Ctrl+C 停止。
5. 确认允许真实回复后才运行 `python3 bridge.py run`。在另一个终端运行 `python3 bridge.py pause` 暂停，或用 `python3 bridge.py resume` 恢复。

## 许可证

本项目的原创代码采用 [Apache-2.0 许可证](LICENSE)。第三方依赖、模型和素材遵循各自的许可条款。

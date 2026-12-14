# DingTalk Codex Bridge

[English](README.md) · 简体中文　·　macOS · Python 3.11+ · DWS · Codex CLI

**在钉钉私聊里查手册。** 桥接程序先核对发送人和会话，再把问题与可选截图交给受限的 Codex 进程。答复经过规则检查后，引用原消息回复。

![钉钉消息经过身份匹配、只读处理和回复检查](docs/workflow.svg)

[配置模板](config.example.toml) · [离线测试](#离线测试) · [首次接入](#首次接入) · [常见问题](#常见问题)

## 用一页手册试一下

新建一份只含「周五的演示在海棠会议室举行。」的示例文件 `handbook.md`，只授权读取这一份文件。保持默认触发词，用配置中的指定私聊对比以下输入。

| 私聊内容 | 预期行为 |
| --- | --- |
| `周五在哪里演示？` | 缺少触发词，忽略。 |
| `QA帮查周五在哪里演示？` | 触发词和问题之间少了空格，忽略。 |
| `QA帮查 周五在哪里演示？` | 匹配。开启真实回复后，检查回答能否指出海棠会议室。 |

这是用于验收的示例。观察模式只验证是否匹配，不会发送答复。

## 离线测试

```sh
git clone https://github.com/GuLiAnYang/dingtalk-codex.git
cd dingtalk-codex
python3 -B -m unittest
```

[测试集](test_bridge.py)覆盖消息匹配、会话隔离、附件、答复过滤和超时。运行这些测试无需连接真实钉钉账号。

## 首次接入

### 1. 只接入一个测试私聊

自行准备已授权的钉钉 DWS CLI 和已登录的 Codex CLI。仓库不附带这两个工具或登录状态。处理进程需要本机已有的 `~/.codex/auth.json`，请勿复制到仓库。

```sh
cp config.example.toml config.local.toml
```

| 配置项 | 填写方法 |
| --- | --- |
| `dws` / `codex` | 两个可执行文件的位置。DWS 默认使用 `bin/dws`。 |
| `profile` / `model` | 格式为 `corpId:userId` 的已授权 DWS 身份和 Codex 账号可用的模型。 |
| `sender` / `conversation` | 发送者的开放钉钉 ID 和开放会话 ID。首次保持 `trigger_mode = "legacy"`。 |
| `work_root` / `sources` | 工作根目录保持空字符串。在配置末尾追加下方示例，换成实际绝对路径。 |

```toml
[[sources]]
name = "Handbook"
path = "/absolute/path/to/handbook.md"
```

桥接进程将 DWS 的配置和凭据目录分别指向 `state/` 和 `state/credentials/`。请确认所选身份已在该环境授权。仅在默认目录登录，服务进程可能找不到对应身份。

### 2. 分步验证

| 命令 | 实际行为 |
| --- | --- |
| `python3 bridge.py check` | 检查配置项和命令路径。 |
| `python3 bridge.py probe` | 校验只读沙箱并调用 Codex，不连接钉钉。 |
| `python3 bridge.py run --observe` | 连接真实钉钉，只观察匹配。试发上方示例后按 Ctrl+C 停止。 |
| `python3 bridge.py run` | 开启真实自动回复。启动前确认接收人和资料范围。 |

在另一个终端执行 `python3 bridge.py pause` 暂停回复，执行 `python3 bridge.py resume` 恢复。按 Ctrl+C 停止前台服务。

**真实通知提醒**：单独发送「转人工」无需触发词，正式运行时可能向当前登录账号本人发送应用内 DING。测试匹配时请使用观察模式。

## 数据如何流转

- **输入**：默认合并窗口为 2.5 秒。带图提问需要附带文字，最多 4 张图，每张最多 8 MiB。
- **上下文**：每个对话对象在内存中最多保留 4 轮已送达的问答，30 分钟后过期。本机另有 SQLite 消息台账和运行日志。
- **输出**：[回复规则](reply_policy.py)区分直接回答、摘要和人工处理。扩大范围前先核对[接收人规则](trigger_audience.py)，`all` 会覆盖整个企业。
- **隐私**：消息、图片及选中的上下文可能发送给模型服务。资料必须允许全部获准接收人查看。本地配置、状态目录和凭据不要外传。

## 常见问题

| 现象 | 先检查 |
| --- | --- |
| 未匹配 | 核对身份、发送者、会话及触发词后的空格。 |
| 匹配但没有答复 | 确认观察模式、暂停状态，以及消息 ID 是否处理过。 |
| 探针失败 | 先查模型、本地登录和沙箱诊断，再接入私聊。 |

修改功能可从 [bridge.py](bridge.py) 入手，核对[处理指令](instructions.md)，并补充相应离线回归测试。

## 许可证

项目原创代码采用 [Apache-2.0](LICENSE)。第三方库、模型和素材仍遵循各自的许可条款。

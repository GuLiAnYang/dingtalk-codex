# DingTalk Codex Bridge

English · [简体中文](README.zh-CN.md)　·　macOS · Python 3.11+ · DWS · Codex CLI

**Ask about a handbook from a DingTalk direct message.** The bridge checks who sent the message, passes the question and optional screenshots to a restricted Codex process, then reviews the result before quoting the original message.

![A message goes through sender checks, a read-only worker and reply review](docs/workflow.svg)

[Configuration](config.example.toml) · [Offline tests](#offline-tests) · [First conversation](#first-conversation) · [Troubleshooting](#troubleshooting)

## A small experiment

Create a disposable `handbook.md` containing one sentence, `周五的演示在海棠会议室举行。` Grant the bridge read access to that file alone. With the default prefix, compare these inputs from the configured peer.

| Message | Expected behavior |
| --- | --- |
| `周五在哪里演示？` | Ignored while the prefix is required. |
| `QA帮查周五在哪里演示？` | Ignored because the separating space is missing. |
| `QA帮查 周五在哪里演示？` | Matches. In live mode a grounded reply should name 海棠会议室. |

This is an illustrative acceptance check. Observation mode never sends a reply.

## Offline tests

```sh
git clone https://github.com/GuLiAnYang/dingtalk-codex.git
cd dingtalk-codex
python3 -B -m unittest
```

The [test suite](test_bridge.py) exercises matching, conversation boundaries, attachments, reply filtering and timeouts. It runs without connecting a live DingTalk account.

## First conversation

### 1. Set up one peer

Bring an authorized DingTalk DWS CLI and a signed-in Codex CLI. Neither binary nor account state ships with this repository. The worker expects an existing local `~/.codex/auth.json`. Keep that file private.

```sh
cp config.example.toml config.local.toml
```

| Field | What to set |
| --- | --- |
| `dws` / `codex` | Executable paths. The DWS default is `bin/dws`. |
| `profile` / `model` | An authorized DWS profile in `corpId:userId` format and a model available to your Codex login. |
| `sender` / `conversation` | Sender open DingTalk ID and open conversation ID. Keep `trigger_mode = "legacy"` for the first trial. |
| `work_root` / `sources` | Leave the root empty. Append only the example source below, using its absolute path. |

```toml
[[sources]]
name = "Handbook"
path = "/absolute/path/to/handbook.md"
```

The service points DWS at `state/` and `state/credentials/`. Check that the chosen profile is authorized in that environment. A profile available only in the CLI’s normal directory may be invisible here.

### 2. Check each boundary

| Command | Effect |
| --- | --- |
| `python3 bridge.py check` | Validates configuration and executable paths. |
| `python3 bridge.py probe` | Tests the read-only sandbox and calls Codex without connecting to DingTalk. |
| `python3 bridge.py run --observe` | Connects to DingTalk. Try the sample messages above and stop with Ctrl+C. |
| `python3 bridge.py run` | Enables real replies. Start only after confirming the test audience and allowed material. |

Use `python3 bridge.py pause` or `python3 bridge.py resume` from another terminal. Ctrl+C stops the foreground service.

**Live notification:** the exact message `转人工` can trigger an in-app DING to the signed-in account owner without the usual prefix. Use observation mode while testing message matching.

## What crosses the boundary

- **Input** — The default merge window is 2.5 seconds. An image question requires text and supports up to four images, 8 MiB each.
- **Context** — Up to four delivered turns per peer are kept in memory for 30 minutes. Local state also includes a SQLite message ledger and logs.
- **Output** — [Reply checks](reply_policy.py) distinguish direct answers, summaries and human handoff. Check [audience selection](trigger_audience.py) before expanding access. The `all` mode covers the whole enterprise.
- **Privacy** — Messages, images and selected context can reach the model provider. Use only sources that may be shared with every permitted recipient. Keep local configuration, state and credentials private.

## Troubleshooting

| Symptom | Check |
| --- | --- |
| No event | Verify profile, sender, conversation and the space after the prefix. |
| Matched but silent | Check observe mode, pause status and whether the message ID has already been processed. |
| Probe fails | Check the model, local sign-in and sandbox diagnostics before connecting a conversation. |

For changes, start in [bridge.py](bridge.py), review the [worker instructions](instructions.md), and add a regression case to the offline suite.

## License

Original code is licensed under [Apache-2.0](LICENSE). Third-party libraries, models and assets retain their own terms.

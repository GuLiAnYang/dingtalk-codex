# DingTalk Codex Bridge

Ask a question in a DingTalk direct message and get a quoted answer grounded in a folder you choose. The bridge checks the sender and conversation, groups nearby messages, and starts a restricted Codex process. It also supports screenshots and short, conversation-specific context.

[中文使用说明](README.zh-CN.md)

## Start offline

On macOS with Python 3.11+, run `python3 -B -m unittest`. These tests exercise the local bridge with simulated inputs. They do not establish that a live account can send or receive messages.

## Connect one test conversation

Use a dedicated test account, an authorized DingTalk DWS CLI and a signed-in Codex CLI. Neither CLI nor login state is bundled. Messages, attached images and selected context may be sent to the model provider. Only use material everyone in the permitted audience may see.

1. Copy `config.example.toml` to `config.local.toml`. Set the CLI paths, DWS profile, sender, conversation and an available model. Keep the single-conversation default and the required prefix. Leave work_root empty. Add a disposable handbook under sources if needed.
2. Run `python3 bridge.py check` to validate the configuration. Then run `python3 bridge.py probe` to exercise the sandbox and model without DingTalk.
3. Run `python3 bridge.py run --observe` to connect to DingTalk without replying. Send **QA帮查 接入测试** from the selected test conversation. Check the matching event, then stop with Ctrl+C.
4. Only when ready for real replies, run `python3 bridge.py run`. Use `python3 bridge.py pause` and `python3 bridge.py resume` from another terminal to control replies. Stop the foreground process with Ctrl+C.

Keep bin, state, local configuration and credentials out of source control. This distribution has no production log or database connector.

## License

The original code in this project is licensed under the [Apache License, Version 2.0](LICENSE). Third-party dependencies, models and assets remain subject to their own licenses.

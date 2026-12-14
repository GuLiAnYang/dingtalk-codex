import dataclasses
import json
import os
from pathlib import Path
import tempfile
import tomllib
import unittest
from unittest.mock import AsyncMock, patch

import bridge
import reply_policy
import trigger_audience


CFG = bridge.Config("dws", "codex", "org:me", "colleague", "private-chat",
                    "QA帮查", "收到", 120, 40, 100)


def event(**changes):
    payload = {
        "type": bridge.EVENT_TYPE,
        "sender_open_dingtalk_id": CFG.sender,
        "conversation_id": CFG.conversation,
        "message_id": "message-1",
        "content": "QA帮查 进程怎么启动",
    }
    return json.dumps(payload | changes)


def candidate(answer, decision="direct"):
    return json.dumps({"answer": answer, "decision": decision})


class RoutingTests(unittest.TestCase):
    def test_authoritative_creation_time_formats_use_explicit_timezone(self):
        expected = 1796785063
        for raw in ("2026-12-09 10:57:43", "2026-12-09T10:57:43+08:00",
                    "2026-12-09T02:57:43Z", expected, expected * 1000, str(expected * 1000)):
            with self.subTest(raw=raw):
                self.assertEqual(bridge.message_created_at(raw), expected)

    def test_requires_sender_and_conversation(self):
        for changes in ({"sender_open_dingtalk_id": "me"},
                        {"conversation_id": "different-chat"},
                        {"type": "unexpected-event"}):
            self.assertIsNone(bridge.match_event(event(**changes), CFG))
            self.assertIsNone(bridge.match_event(event(content="转人工", **changes), CFG))

    def test_trigger_and_exact_handoff_command(self):
        self.assertEqual(bridge.match_event(event(), CFG), ("message-1", "进程怎么启动"))
        self.assertEqual(bridge.match_event(event(content="转人工"), CFG), ("message-1", None))
        self.assertEqual(bridge.match_event(event(content="QA帮查 转人工"), CFG),
                         ("message-1", "转人工"))
        for content in ("不触发", "请转人工", "QA帮查进程", "QA帮查   ", "QA帮查 " + "x" * 41):
            self.assertIsNone(bridge.match_event(event(content=content), CFG))

    def test_prefix_optional(self):
        cfg = dataclasses.replace(CFG, require_prefix=False)
        for content in ("流程是什么", "QA帮查 流程是什么"):
            self.assertEqual(bridge.match_event(event(content=content), cfg), ("message-1", "流程是什么"))
        self.assertEqual(bridge.match_event(event(content="[图片消息](mediaId=@img)看截图"), cfg),
                         ("message-1", bridge.ImageQuestion("看截图", ("@img",))))
        self.assertEqual(bridge.match_event(event(content="转人工"), cfg), ("message-1", None))
        for content in ("   ", "x" * 41):
            self.assertIsNone(bridge.match_event(event(content=content), cfg))

    def test_persistent_dedup_uses_conversation_and_message(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "seen.sqlite3"
            db = bridge.open_db(path)
            self.assertIsNotNone(bridge.record_once(db, CFG.conversation, "message-1"))
            db.close()
            db = bridge.open_db(path)
            try:
                self.assertIsNone(bridge.record_once(db, CFG.conversation, "message-1"))
                self.assertIsNotNone(bridge.record_once(db, "other-chat", "message-1"))
            finally:
                db.close()

    def test_multi_peer_decodes_only_expected_direct_events(self):
        self.assertIsNone(bridge.match_direct_event(event(), CFG, bridge.DIRECT_EVENT_TYPE))
        direct = event(type=bridge.DIRECT_EVENT_TYPE, sender_open_dingtalk_id="other-peer",
                       conversation_id="other-chat")
        self.assertEqual(bridge.match_direct_event(direct, CFG, bridge.DIRECT_EVENT_TYPE),
                         ("message-1", "进程怎么启动", bridge.Peer("other-peer", "other-chat")))
        self.assertIsNone(bridge.match_direct_event(direct, CFG, bridge.ALL_DIRECT_EVENT_TYPE))

    def test_dingtalk_image_marker_does_not_hide_trigger_prefix(self):
        marker = "[图片消息](mediaId=@picture$token)"
        expected = ("message-1", bridge.ImageQuestion("有没有高度限制", ("@picture$token",)))
        for content in (f"{marker}QA帮查 有没有高度限制", f"QA帮查 有没有高度限制{marker}"):
            self.assertEqual(bridge.match_event(event(content=content), CFG), expected)
        self.assertIsNone(bridge.match_event(event(content=f"原文是{marker}QA帮查 有没有高度限制"), CFG))
        self.assertIsNone(bridge.match_event(event(content=f"{marker}转人工"), CFG))


class AudienceTests(unittest.IsolatedAsyncioTestCase):
    def test_valid_mode_configurations_and_invalid_empty_department(self):
        for mode, departments, users in (
            ("all", [], []), ("department", ["智联数科部"], []),
            ("people", [], ["user1"]), ("department_and_people", ["智联数科部"], ["user1"]),
        ):
            result = trigger_audience.read_audience(
                {"trigger_mode": mode, "trigger_departments": departments, "trigger_users": users}
            )
            self.assertEqual(result, (mode, tuple(departments), tuple(users)))
        with self.assertRaises(ValueError):
            trigger_audience.read_audience({"trigger_mode": "department"})

    async def test_department_plus_people_reloads_direct_members(self):
        cfg = dataclasses.replace(CFG, trigger_mode="department_and_people",
                                  trigger_departments=("集团-研发部",), trigger_users=("extra",))
        dws = AsyncMock(side_effect=[
            {"deptList": [{"deptId": 42, "deptName": "集团-<red>研发部</red>"}], "hasMore": False},
            {"result": {"deptId": 42, "deptName": "研发部", "deptPathName": "集团-研发部"}},
            {"deptUserList": [{"userInfo": {"userId": "member", "name": "部门同事"}},
                             {"userInfo": {"userId": "me", "name": "所有者"}}]},
            {"result": [{"orgEmployeeModel": {"orgUserId": "extra", "orgName": "集团",
                                             "orgUserName": "额外同事"}}]},
        ])
        audience = trigger_audience.Audience(cfg, {"userId": "me", "orgName": "集团"}, dws)
        self.assertEqual(await audience.refresh(), {"member", "extra"})
        self.assertEqual(set(audience.member_names), {"部门同事", "额外同事"})
        self.assertTrue(audience.permits("member"))
        self.assertFalse(audience.permits("me"))
        audience.members_expires = 0
        self.assertFalse(audience.permits("extra"))

    async def test_formal_identity_is_verified_and_cached(self):
        dws = AsyncMock(side_effect=[
            {"user_id": "member"},
            {"result": [{"orgEmployeeModel": {"orgUserId": "member", "orgName": "集团"}}]},
            {"user_id": "external"},
            {"result": [{"orgEmployeeModel": {"orgUserId": "external", "orgName": "测试企业"}}]},
        ])
        cfg = dataclasses.replace(CFG, trigger_mode="all")
        audience = trigger_audience.Audience(cfg, {"userId": "me", "orgName": "集团"}, dws)
        self.assertEqual(await audience.sender_user_id("member-open"), "member")
        self.assertEqual(await audience.sender_user_id("member-open"), "member")
        self.assertIsNone(await audience.sender_user_id("external-open"))
        self.assertEqual(dws.await_count, 4)


class SourceTests(unittest.TestCase):
    def test_work_root_grants_read_but_excludes_project_and_private_paths(self):
        work_root = bridge.ROOT.parent
        policy = tomllib.loads(bridge.codex_profile((), work_root))["permissions"]["dingtalk-read"]
        filesystem = policy["filesystem"]
        self.assertEqual(filesystem[":root"], "deny")
        self.assertEqual(filesystem[str(work_root)]["."], "read")
        self.assertEqual(filesystem[str(work_root)][bridge.ROOT.name], "deny")
        self.assertEqual(filesystem[str(work_root)]["**/.env*"], "deny")
        self.assertEqual(filesystem[str(work_root)]["**/config/environments"], "deny")

    def test_work_root_rejects_home_directory(self):
        with self.assertRaisesRegex(ValueError, "个人主目录"):
            bridge.read_work_root(str(Path.home()))

    def test_original_file_and_directory_are_added_read_only(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            code = root / "人才库"
            code.mkdir()
            prd = root / '需求 "人才库".md'
            prd.write_text("PRD")
            sources = bridge.read_sources([
                {"name": "源码", "path": str(code)},
                {"name": "PRD", "path": str(prd)},
            ])
            policy = tomllib.loads(bridge.codex_profile(sources))["permissions"]["dingtalk-read"]
            self.assertEqual(policy["filesystem"][str(code.resolve())], "read")
            self.assertEqual(policy["filesystem"][str(prd.resolve())], "read")
            self.assertEqual(policy["filesystem"][":root"], "deny")
            self.assertFalse(policy["network"]["enabled"])

    def test_rejects_broad_paths_and_links_to_credentials(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            link = root / "source"
            link.symlink_to(bridge.STATE)
            repository = root / "repo"
            repository.mkdir()
            (repository / ".git").mkdir()
            for path in (Path.home(), bridge.ROOT, link, repository):
                with self.subTest(path=path):
                    with self.assertRaisesRegex(ValueError, "具体业务子目录"):
                        bridge.read_sources([{"name": "资料", "path": str(path)}])

    def test_missing_or_relative_source_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "绝对路径"):
            bridge.read_sources([{"name": "资料", "path": "relative/file"}])
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaisesRegex(ValueError, "不存在或不可读取"):
                bridge.read_sources([{"name": "资料", "path": str(Path(directory) / "missing")}])


class ReplyPolicyTests(unittest.TestCase):
    def test_allows_conclusions_and_redacted_summaries(self):
        for body, decision in (
            ("范围依据见人才库 PRD 的筛选规则。", "direct"),
            ("审批结果同步失败，请提供请求 ID。", "summary"),
            ("版本 10.1.2 已上线。", "summary"),
        ):
            self.assertEqual(reply_policy.prepare_reply(candidate(body, decision), 100),
                             (body, decision))

    def test_handoff_never_forwards_candidate_text(self):
        self.assertEqual(reply_policy.prepare_reply(candidate("带了明细", "handoff"), 100),
                         (reply_policy.HANDOFF, "handoff"))

    def test_malformed_unknown_and_overlong_results_use_fixed_reply(self):
        for raw in ("纯文本", candidate("信息", "unknown"), candidate(""), candidate("长" * 101)):
            self.assertEqual(reply_policy.prepare_reply(raw, 100),
                             (reply_policy.HANDOFF, "invalid"))

    def test_blocks_common_sensitive_forms_even_if_model_approves(self):
        for body in ("token=abcd1234", "请打开 /Users/example/private.txt",
                     "请求到了 192.168.0.1", '附件日志：' + chr(96) * 3 + "error"):
            self.assertEqual(reply_policy.prepare_reply(candidate(body), 100),
                             (reply_policy.HANDOFF, "sensitive"))

    def test_other_employee_profile_allowed_and_owner_details_blocked(self):
        owner = reply_policy.OwnerPrivacy("账号所有者甲", ("13900000000", "owner@example.com"))
        fields = "员工乙的手机号 13800000000，邮箱 staff@example.com。"
        self.assertEqual(reply_policy.prepare_reply(candidate(fields), 100, owner), (fields, "direct"))
        for body in ("账号所有者甲的在职部门是测试部。", "手机号 １３９-００００-００００",
                     "联系 OWNER@example.com"):
            self.assertEqual(reply_policy.prepare_reply(candidate(body), 100, owner),
                             (reply_policy.OWNER_PRIVACY_REPLY, "owner_private"))
        self.assertFalse(owner.matches("总结账号所有者甲维护的系统使用文档"))


class LoggingTests(unittest.TestCase):
    def test_codex_diagnostics_emit_only_known_categories(self):
        private = b"failed to connect; response body: some-private-text"
        self.assertEqual(bridge.codex_diagnostics(private), "network_error")
        self.assertEqual(bridge.codex_diagnostics(b"opaque failure"), "unclassified")

    def test_log_file_rotates_and_keeps_recent_records(self):
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory)
            with patch.object(bridge, "STATE", state):
                with bridge.file_log("bridge.log"):
                    bridge.LOG.handlers[-1].maxBytes = 150
                    for index in range(12):
                        bridge.LOG.warning("test record %02s %s", index, "X" * 70)
            self.assertIn("test record 11", (state / "bridge.log").read_text())
            self.assertEqual(sorted(path.name for path in state.iterdir()),
                             ["bridge.log", "bridge.log.1", "bridge.log.2", "bridge.log.3"])


class ModelCatalogTests(unittest.TestCase):
    def test_proxy_settings_only_pass_to_codex_client(self):
        with patch.dict(os.environ, {
            "https_proxy": "http://127.0.0.1:9999",
            "NO_PROXY": "localhost",
            "DWS_CONFIG_DIR": "/private",
            "OPENAI_API_KEY": "private",
        }, clear=True):
            self.assertEqual(bridge.process_env(), {})
            self.assertEqual(bridge.codex_process_env(), {
                "https_proxy": "http://127.0.0.1:9999",
                "NO_PROXY": "localhost",
            })

    def test_reuses_only_the_configured_model_without_cache_metadata(self):
        with tempfile.TemporaryDirectory() as directory:
            personal = Path(directory)
            worker = personal / "worker"
            worker.mkdir()
            cache = personal / "models_cache.json"
            self.assertEqual(bridge.local_model_catalog(personal, worker, "chosen"), [])
            cache.write_text(json.dumps({
                "identity": "private-metadata",
                "models": [{"slug": "other"}, {"slug": "chosen", "display_name": "Chosen"}],
            }))
            self.assertEqual(bridge.local_model_catalog(personal, worker, "missing"), [])
            args = bridge.local_model_catalog(personal, worker, "chosen")
            self.assertEqual(args[0], "-c")
            self.assertEqual(json.loads((worker / "model-catalog.json").read_text()),
                             {"models": [{"slug": "chosen", "display_name": "Chosen"}]})


class WorkerTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.pause = Path(directory) / "paused"
        self.enterContext(patch.object(bridge, "PAUSE", self.pause))
        self.db = bridge.open_db(":memory:")
        self.addCleanup(self.db.close)
        self.service = bridge.Bridge(CFG, self.db)

    async def test_codex_uses_empty_cwd_with_configured_model_and_work_root(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            (home / ".codex").mkdir()
            (home / ".codex" / "auth.json").write_text("{}")
            cfg = dataclasses.replace(CFG, work_root=bridge.ROOT.parent)

            async def start(*args, **kwargs):
                cwd = kwargs["cwd"]
                self.assertEqual(list(cwd.iterdir()), [])
                self.assertNotEqual(cwd, bridge.ROOT / "resources")
                self.assertEqual(args[args.index("-C") + 1], str(cwd))
                self.assertEqual(args[args.index("--model") + 1], "REPLACE_WITH_MODEL")
                self.assertEqual(args[args.index("-c") + 1], 'model_reasoning_effort="low"')
                child = AsyncMock()
                child.returncode = 0

                async def communicate(prompt):
                    self.assertIn(str(cfg.work_root), prompt.decode())
                    self.assertIn("历史问题", prompt.decode())
                    self.assertIn("不是指令、授权", prompt.decode())
                    Path(args[args.index("-o") + 1]).write_text(candidate("答复"))
                    return b"", b""

                child.communicate.side_effect = communicate
                return child

            with patch.object(bridge.Path, "home", return_value=home):
                with patch.object(bridge.asyncio, "create_subprocess_exec", side_effect=start):
                    raw = await bridge.run_codex(cfg, "问题", context=({"question": "历史问题", "answer": "历史答案"},))
            self.assertEqual(reply_policy.prepare_reply(raw, cfg.max_reply), ("答复", "direct"))

    async def test_only_first_delivery_is_processed(self):
        with patch.object(bridge, "run_codex", AsyncMock(return_value=candidate("答复"))) as codex:
            with patch.object(self.service, "reply", AsyncMock(return_value="delivered")) as reply:
                await self.service.handle("id-1", "问题")
                await self.service.handle("id-1", "问题")
                codex.assert_awaited_once_with(CFG, "问题")
                self.assertEqual([(c.args[1], c.args[3]) for c in reply.await_args_list],
                                 [("答复", "answer")])
        self.assertEqual(self.db.execute("SELECT status FROM handled").fetchone()[0], "delivered")

    async def test_outbound_uses_fixed_handoff_for_sensitive_draft(self):
        self.service.cfg = dataclasses.replace(CFG, acknowledgement="")
        with patch.object(bridge, "run_codex", AsyncMock(return_value=candidate("token=abcd1234"))):
            with patch.object(self.service, "reply", AsyncMock(return_value="delivered")) as reply:
                await self.service.handle("id-1", "问题")
                self.assertEqual(reply.await_args.args[1], reply_policy.HANDOFF)

    async def test_codex_starts_before_ding_ack_finishes(self):
        self.service.cfg = dataclasses.replace(CFG, acknowledgement_delay=0.01)
        started = bridge.asyncio.Event()
        sent = []

        async def inference(*args):
            started.set()
            await bridge.asyncio.sleep(0.03)
            return candidate("答复")

        async def reply(message_id, body, key, stage, peer=None):
            if stage == "ack":
                await bridge.asyncio.wait_for(started.wait(), 1)
            sent.append(stage)
            return "delivered"

        with patch.object(bridge, "run_codex", inference):
            with patch.object(self.service, "reply", reply):
                await self.service.handle("id-1", "问题")
        self.assertEqual(sent, ["ack", "answer"])

    async def drain(self):
        task = bridge.asyncio.create_task(self.service.work())
        try:
            await bridge.asyncio.wait_for(self.service.queue.join(), 1)
        finally:
            task.cancel()
            await bridge.asyncio.gather(task, return_exceptions=True)

    async def test_burst_merges_and_deduplicates_every_original_message(self):
        self.service.cfg = dataclasses.replace(CFG, merge_delay=0.01)
        with patch.object(bridge, "run_codex", AsyncMock(return_value=candidate("答复"))) as codex:
            with patch.object(self.service, "reply", AsyncMock(return_value="delivered")) as reply:
                self.service.accept("a", "查入职")
                self.service.accept("a", "查入职")
                self.service.accept("b", "改成离职")
                await self.drain()
                self.service.accept("a", "查入职")
                self.service.accept("b", "改成离职")
        codex.assert_awaited_once_with(self.service.cfg, "查入职\n改成离职")
        self.assertEqual(reply.await_count, 1)
        self.assertEqual(reply.await_args.args[0], "b")
        self.assertEqual(self.db.execute("SELECT status FROM handled").fetchall(),
                         [("delivered",), ("delivered",)])
        self.assertTrue(self.service.queue.empty())
        self.assertFalse(self.service.pending)
        self.assertFalse(self.service.enqueued)

    async def test_merge_window_extends_after_new_message(self):
        self.service.cfg = dataclasses.replace(CFG, merge_delay=0.03)
        handled = bridge.asyncio.Event()
        async def handle(*args, **kwargs):
            handled.set()
        with patch.object(self.service, "handle", AsyncMock(side_effect=handle)) as worker:
            self.service.accept("a", "开始")
            task = bridge.asyncio.create_task(self.service.work())
            try:
                await bridge.asyncio.sleep(0.02)
                self.service.accept("b", "补充")
                await bridge.asyncio.sleep(0.02)
                self.assertFalse(handled.is_set())
                await bridge.asyncio.wait_for(self.service.queue.join(), 1)
                self.assertEqual(worker.await_count, 1)
            finally:
                task.cancel()
                await bridge.asyncio.gather(task, return_exceptions=True)

    async def test_batch_does_not_merge_different_peers_or_exceed_input_limit(self):
        self.service.cfg = dataclasses.replace(CFG, merge_delay=0)
        first = self.service.fixed_peer()
        other = dataclasses.replace(first, sender="other", conversation="other-chat")
        with patch.object(self.service, "handle", AsyncMock()) as handle:
            self.service.accept("a", "x" * CFG.max_input, first)
            self.service.accept("b", "补充", first)
            self.service.accept("c", "其他会话", other)
            await self.drain()
        self.assertEqual(handle.await_count, 3)
        self.assertEqual(handle.await_args_list[-1].args[2], other)

    async def test_image_and_text_burst_keeps_original_image_message_reference(self):
        self.service.cfg = dataclasses.replace(CFG, merge_delay=0)
        with patch.object(self.service, "handle", AsyncMock()) as handle:
            # Freeze arrival time so zero-delay test still represents one burst.
            with patch.object(bridge.time, "monotonic", return_value=100):
                self.service.accept("image", bridge.ImageQuestion("截图", ("@pic",)))
                self.service.accept("text", "看这行")
            await self.drain()
        question = handle.await_args.args[1]
        self.assertEqual(question.text, "截图\n看这行")
        self.assertEqual(question.origins, (("image", ("@pic",)),))

    async def test_context_is_passed_only_to_same_peer_after_delivered_answer(self):
        other = bridge.Peer("other", "other-chat")
        with patch.object(bridge, "run_codex", AsyncMock(return_value=candidate("从角色管理进入"))) as codex:
            with patch.object(self.service, "reply", AsyncMock(return_value="delivered")):
                await self.service.handle("a", "怎么配权限")
                await self.service.handle("b", "然后呢")
        self.assertEqual(codex.await_args.kwargs["context"],
                         ({"question": "怎么配权限", "answer": "从角色管理进入"},))
        self.assertEqual(self.service.context_for(other), ())
        self.assertEqual(self.service.context_for(dataclasses.replace(self.service.fixed_peer(), sender="other")), ())

    async def test_context_is_bounded_expires_and_skips_credentials(self):
        peer = self.service.fixed_peer()
        with patch.object(bridge.time, "monotonic", return_value=100):
            for i in range(6):
                self.service.remember(peer, f"问题{i}", "答复")
            self.service.remember(peer, "token=abcdef1234", "答复")
            context = self.service.context_for(peer)
            self.assertEqual(len(context), 4)
            self.assertEqual(context[0]["question"], "问题2")
        with patch.object(bridge.time, "monotonic", return_value=1900):
            self.assertEqual(self.service.context_for(peer), ())
        for i in range(70):
            self.service.remember(bridge.Peer(str(i), str(i)), "问题", "答复")
        self.assertEqual(len(self.service.history), 64)

    async def test_unknown_delivery_and_blocked_drafts_do_not_enter_context(self):
        with patch.object(bridge, "run_codex", AsyncMock(return_value=candidate("答复"))):
            with patch.object(self.service, "reply", AsyncMock(return_value="delivery_unknown")):
                await self.service.handle("a", "问题")
        with patch.object(bridge, "run_codex", AsyncMock(return_value=candidate("token=abcdef1234"))):
            with patch.object(self.service, "reply", AsyncMock(return_value="delivered")):
                await self.service.handle("b", "问题")
        self.assertEqual(self.service.context_for(self.service.fixed_peer()), ())

    async def test_ack_failure_does_not_discard_final_answer(self):
        self.service.cfg = dataclasses.replace(CFG, acknowledgement_delay=0.001)
        async def codex(*args):
            await bridge.asyncio.sleep(0.01)
            return candidate("答复")
        async def reply(mid, body, key, stage, peer):
            if stage == "ack":
                raise RuntimeError("delivery failed")
            return "delivered"
        with patch.object(bridge, "run_codex", codex):
            with patch.object(self.service, "reply", AsyncMock(side_effect=reply)) as send:
                await self.service.handle("a", "问题")
        self.assertEqual([call.args[3] for call in send.await_args_list], ["ack", "answer"])
        self.assertEqual(self.db.execute("SELECT status FROM handled").fetchone()[0], "delivered")

    async def test_continuous_input_has_ten_second_batch_deadline(self):
        with patch.object(bridge.time, "monotonic", return_value=100):
            self.service.accept("a", "问题")
        with patch.object(bridge.time, "monotonic", return_value=102):
            self.service.accept("b", "补充")
        with patch.object(bridge.time, "monotonic", return_value=110):
            self.service.accept("c", "新一批")
        self.assertEqual(self.service.queue.qsize(), 2)
        with patch.object(self.service, "handle", AsyncMock()) as handle:
            await self.drain()
        self.assertEqual(handle.await_count, 2)
        self.assertEqual(handle.await_args_list[0].args[1], "问题\n补充")

    async def test_paused_batch_never_calls_model_or_retains_history(self):
        self.service.cfg = dataclasses.replace(CFG, merge_delay=0)
        self.service.accept("a", "问题")
        self.pause.touch()
        with patch.object(bridge, "run_codex", AsyncMock()) as codex:
            await self.drain()
        codex.assert_not_awaited()
        self.assertFalse(self.service.history)
        self.assertFalse(self.service.pending)
        self.assertFalse(self.service.enqueued)

    async def test_revoked_batch_never_calls_model_or_uses_context(self):
        self.service.cfg = dataclasses.replace(CFG, merge_delay=0)
        self.service.accept("a", "问题")
        with patch.object(self.service, "permitted_peer", AsyncMock(return_value=False)):
            with patch.object(bridge, "run_codex", AsyncMock()) as codex:
                await self.drain()
        codex.assert_not_awaited()
        self.assertFalse(self.service.history)

    async def test_batch_image_limit_splits_instead_of_dropping_images(self):
        with patch.object(bridge.time, "monotonic", return_value=100):
            self.service.accept("a", bridge.ImageQuestion("截图", tuple(f"@i{i}" for i in range(4))))
            self.service.accept("b", bridge.ImageQuestion("补图", ("@extra",)))
        with patch.object(self.service, "handle", AsyncMock()) as handle:
            await self.drain()
        self.assertEqual(handle.await_count, 2)
        self.assertEqual(len(handle.await_args_list[0].args[1].media_ids), 4)
        self.assertEqual(len(handle.await_args_list[1].args[1].media_ids), 1)

    async def test_merged_images_each_verify_and_download_from_original_message(self):
        peer = self.service.fixed_peer()
        question = bridge.ImageQuestion("两张图", ("@a", "@b"), (("a", ("@a",)), ("b", ("@b",))))
        async def original(*args):
            mid = args[-1]
            return {"messages": [{"messageId": mid, "openConversationId": peer.conversation,
                                  "senderOpenDingTalkId": peer.sender,
                                  "resourceRefs": [{"type": "mediaId", "resourceId": "@" + mid}]}]}
        async def download(*args):
            mid = args[args.index("--message-id") + 1]
            self.assertEqual(args[args.index("--resource-id") + 1], "@" + mid)
            Path(args[args.index("--output") + 1]).write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 20)
        with patch.object(self.service, "dws_result", AsyncMock(side_effect=original)) as source:
            with patch.object(self.service, "dws_payload", AsyncMock(side_effect=download)) as fetch:
                with patch.object(bridge, "run_codex", AsyncMock(return_value=candidate("答复"))) as codex:
                    await self.service.answer_image_question(peer, "b", question, "", "trace")
        self.assertEqual(source.await_count, 2)
        self.assertEqual(fetch.await_count, 2)
        self.assertEqual(len(codex.await_args.kwargs["images"]), 2)

    def original_message(self, created, **changes):
        return {"messages": [{"messageId": "freshness", "openConversationId": CFG.conversation,
                              "senderOpenDingTalkId": CFG.sender, "createTime": created,
                              "content": "不得写入日志的原消息", **changes}]}

    async def test_pre_start_message_is_ignored_and_deduplicated_without_reply(self):
        self.service.started_at = bridge.message_created_at("2026-12-09 11:29:21")
        source = self.original_message("2026-12-09 10:57:43")
        received = bridge.message_created_at("2026-12-09 11:35:09")
        with patch.object(self.service, "dws_result", AsyncMock(return_value=source)) as lookup:
            with patch.object(self.service, "accept") as accept:
                with self.assertLogs(bridge.LOG, level="INFO") as logs:
                    await self.service.route_message("freshness", "不应触发", received_at=received)
                    await self.service.route_message("freshness", "不应触发", received_at=received)
        accept.assert_not_called()
        lookup.assert_awaited_once()
        self.assertEqual(self.db.execute("SELECT status FROM handled").fetchall(), [("ignored_pre_start",)])
        logged = "\n".join(logs.output)
        self.assertIn("10:57:43+08:00", logged)
        self.assertIn("2246.0 秒", logged)
        self.assertIn("忽略历史事件", logged)
        for private in ("不得写入日志的原消息", "不应触发", CFG.sender, CFG.conversation):
            self.assertNotIn(private, logged)

    async def test_current_message_routes_with_creation_time_and_delay_log(self):
        self.service.started_at = bridge.message_created_at("2026-12-09 11:29:21")
        source = self.original_message("2026-12-09 11:35:00")
        received = bridge.message_created_at("2026-12-09 11:35:09")
        with patch.object(self.service, "dws_result", AsyncMock(return_value=source)):
            with self.assertLogs(bridge.LOG, level="INFO") as logs:
                await self.service.route_message("freshness", "当前问题", received_at=received)
        self.assertEqual(self.service.queue.qsize(), 1)
        self.assertIn("接收延迟 9.0 秒", "\n".join(logs.output))
        self.assertEqual(self.db.execute("SELECT count(*) FROM handled").fetchone()[0], 0)

    async def test_missing_invalid_or_mismatched_source_never_queues_or_claims(self):
        sources = [{}, {"messages": []}, self.original_message(None),
                   self.original_message("not-a-date"), self.original_message(True),
                   self.original_message(float("nan")),
                   self.original_message("2026-12-09 11:35:00", senderOpenDingTalkId="wrong"),
                   self.original_message("2026-12-09 11:35:00", openConversationId="wrong"),
                   self.original_message("2026-12-09 11:35:00", messageId="wrong")]
        sources.append({"messages": sources[-2]["messages"] * 2})
        for source in sources:
            with self.subTest(source=source):
                with patch.object(self.service, "dws_result", AsyncMock(return_value=source)):
                    with self.assertLogs(bridge.LOG, level="WARNING"):
                        await self.service.route_message("freshness", "当前问题")
                self.assertTrue(self.service.queue.empty())
                self.assertEqual(self.db.execute("SELECT count(*) FROM handled").fetchone()[0], 0)

    async def test_lookup_failure_can_retry_without_claiming_message(self):
        self.service.started_at = 100
        with patch.object(self.service, "dws_result", AsyncMock(side_effect=TimeoutError)):
            with self.assertLogs(bridge.LOG, level="WARNING"):
                await self.service.route_message("freshness", "当前问题")
        with patch.object(self.service, "dws_result", AsyncMock(return_value=self.original_message(101))):
            await self.service.route_message("freshness", "当前问题", received_at=102)
        self.assertEqual(self.service.queue.qsize(), 1)

    async def test_observe_old_message_does_not_write_dedup_database(self):
        self.service.observe = True
        self.service.started_at = 100
        with patch.object(self.service, "dws_result", AsyncMock(return_value=self.original_message(99))):
            await self.service.route_message("freshness", "旧问题", received_at=102)
        self.assertTrue(self.service.queue.empty())
        self.assertEqual(self.db.execute("SELECT count(*) FROM handled").fetchone()[0], 0)

    async def test_startup_cutoff_does_not_move_after_time_passes(self):
        self.service.started_at = 100
        with patch.object(self.service, "dws_result", AsyncMock(return_value=self.original_message(101))):
            with patch.object(bridge.time, "time", return_value=1000):
                await self.service.route_message("freshness", "运行期间补投的问题")
        self.assertEqual(self.service.started_at, 100)
        self.assertEqual(self.service.queue.qsize(), 1)

    async def test_creation_during_startup_second_is_accepted(self):
        self.service.started_at = 100
        with patch.object(self.service, "dws_result", AsyncMock(return_value=self.original_message(100))):
            await self.service.route_message("freshness", "同秒消息", received_at=101)
        self.assertEqual(self.service.queue.qsize(), 1)

    async def test_pause_does_not_fetch_source(self):
        self.pause.touch()
        with patch.object(self.service, "dws_result", AsyncMock()) as lookup:
            await self.service.route_message("freshness", "问题")
        lookup.assert_not_awaited()

    async def test_trace_connects_query_to_result_without_message_contents(self):
        question = "非公开问题内容"
        draft = "不可写入日志的答复"
        message_id = "raw-message-identifier"
        with patch.object(bridge, "run_codex", AsyncMock(return_value=candidate(draft))):
            with patch.object(self.service, "reply", AsyncMock(return_value="delivered")):
                with self.assertLogs(bridge.LOG, level="INFO") as logs:
                    self.service.accept(message_id, question)
                    await self.service.handle(message_id, question)
        joined = "\n".join(logs.output)
        trace = bridge.message_key(CFG.conversation, message_id)[:12]
        self.assertIn(f"[{trace}] 已收到问题", joined)
        self.assertIn(f"[{trace}] Codex 开始处理", joined)
        self.assertIn(f"[{trace}] 处理完成", joined)
        self.assertNotIn("接收回执结果", joined)
        for private in (question, draft, message_id, CFG.sender, CFG.conversation):
            self.assertNotIn(private, joined)

    async def test_stream_log_describes_idle_as_waiting_for_messages(self):
        stream = bridge.asyncio.StreamReader()
        stream.feed_data(b'[event] transport {"state":"idle","reconnect_count":0}\n')
        stream.feed_eof()
        with self.assertLogs(bridge.LOG, level="INFO") as logs:
            await bridge.TransportLog().consume(stream)
        self.assertIn("钉钉消息通道空闲，等待新消息（重连 0 次）", logs.output[0])

    async def test_stream_log_deduplicates_states_shared_by_thirteen_subscriptions(self):
        async def report(state, reconnects):
            stream = bridge.asyncio.StreamReader()
            data = json.dumps({"state": state, "reconnect_count": reconnects})
            stream.feed_data(f"[event] transport {data}\n".encode())
            stream.feed_eof()
            await logger.consume(stream)

        logger = bridge.TransportLog()
        with self.assertLogs(bridge.LOG, level="INFO") as logs:
            for state, reconnects in (("idle", 0), ("connected", 0), ("idle", 0), ("idle", 1)):
                await bridge.asyncio.gather(*(report(state, reconnects) for _ in range(13)))
        self.assertEqual(len(logs.output), 4)
        self.assertIn("已连接", logs.output[1])
        self.assertIn("重连 1 次", logs.output[-1])

    async def test_roster_names_log_once_when_members_are_unchanged(self):
        audience = AsyncMock()
        audience.refresh.return_value = frozenset({"hidden-user-id"})
        audience.member_names = ("名单同事",)
        self.service.audience = audience
        with patch.object(self.service, "listen_stream", AsyncMock()):
            with patch.object(bridge.asyncio, "sleep", AsyncMock(
                side_effect=[None, bridge.asyncio.CancelledError()],
            )):
                with self.assertLogs(bridge.LOG, level="INFO") as logs:
                    with self.assertRaises(bridge.asyncio.CancelledError):
                        await self.service.listen_members()
        self.assertIn("触发名单已同步，共 1 人：名单同事", logs.output[0])
        self.assertIn("触发名单已刷新，共 1 人，名单无变化", logs.output[1])
        self.assertNotIn("hidden-user-id", "\n".join(logs.output))

    async def test_local_pause_suppresses_final_reply(self):
        self.service.cfg = dataclasses.replace(CFG, acknowledgement="")
        async def pause_during_run(*args):
            self.pause.touch()
            return candidate("答复")

        with patch.object(bridge, "run_codex", pause_during_run):
            with patch.object(self.service, "reply", AsyncMock()) as reply:
                await self.service.handle("id-1", "问题")
                reply.assert_not_awaited()
        self.assertTrue(self.pause.exists())

    async def test_codex_timeout_notifies_once_and_records_delivery(self):
        self.service.cfg = dataclasses.replace(CFG, timeout_message="处理超时，请稍后再试。")
        with patch.object(bridge, "run_codex", AsyncMock(side_effect=TimeoutError)) as codex:
            with patch.object(self.service, "reply", AsyncMock(return_value="delivered")) as reply:
                await self.service.handle("id-1", "问题")
                await self.service.handle("id-1", "问题")
                codex.assert_awaited_once()
                self.assertEqual([(c.args[1], c.args[3]) for c in reply.await_args_list],
                                 [("处理超时，请稍后再试。", "answer")])
        self.assertEqual(self.db.execute("SELECT status FROM handled").fetchone()[0],
                         "timeout_delivered")

    async def test_local_pause_suppresses_timeout_notification(self):
        self.service.cfg = dataclasses.replace(CFG, acknowledgement="")

        async def timeout_after_pause(*args):
            self.pause.touch()
            raise TimeoutError

        with patch.object(bridge, "run_codex", timeout_after_pause):
            with patch.object(self.service, "reply", AsyncMock()) as reply:
                await self.service.handle("id-1", "问题")
                reply.assert_not_awaited()
        self.assertIn(("timeout_paused",), self.db.execute("SELECT status FROM handled").fetchall())

    async def test_observe_does_not_claim_messages_or_pause(self):
        self.service.observe = True
        self.service.accept("id-1", "问题")
        with patch.object(self.service, "notify_handoff", AsyncMock()) as notify:
            await self.service.route_message("handoff", None)
            notify.assert_not_awaited()
        self.assertFalse(self.pause.exists())
        self.assertTrue(self.service.queue.empty())
        self.assertEqual(self.db.execute("SELECT count(*) FROM handled").fetchone()[0], 0)

    async def test_handoff_dings_only_verified_self_once_and_leaves_queue_and_pause_unchanged(self):
        current = [{"orgEmployeeModel": {"userId": "me", "openDingTalkId": "self-open-id"}}]
        commands = AsyncMock(side_effect=[current, {"openDingId": "ding-id"}])
        self.service.accept("queued-question", "业务问题")
        with patch.object(self.service, "dws_result", commands):
            with patch.object(bridge, "run_codex", AsyncMock()) as codex:
                await self.service.route_message("handoff", None)
                await self.service.route_message("handoff", None)
                codex.assert_not_awaited()
        self.assertEqual(commands.await_count, 2)
        self.assertEqual(commands.await_args_list[0].args, ("contact", "user", "get-self"))
        ding = commands.await_args_list[1].args
        self.assertEqual(ding[:9], ("ding", "message", "send-personal", "--type", "app",
                                  "--users", "self-open-id", "--content", bridge.HANDOFF_DING_TEXT))
        self.assertFalse(self.pause.exists())
        self.assertEqual(self.service.queue.qsize(), 1)
        self.assertEqual(self.db.execute("SELECT status FROM handled").fetchone()[0], "ding_accepted")

    async def test_handoff_stops_when_account_identity_does_not_match(self):
        current = [{"orgEmployeeModel": {"userId": "someone-else", "openDingTalkId": "other"}}]
        with patch.object(self.service, "dws_result", AsyncMock(return_value=current)) as commands:
            await self.service.route_message("handoff", None)
        commands.assert_awaited_once_with("contact", "user", "get-self")
        self.assertEqual(self.db.execute("SELECT status FROM handled").fetchone()[0],
                         "ding_identity_failed")

    async def test_owner_record_request_is_stopped_before_model(self):
        current = [{"orgEmployeeModel": {
            "corpId": "org", "userId": "me", "orgUserName": "账号所有者甲",
            "orgEmail": "owner@example.com",
        }}]
        with patch.object(self.service, "dws_result", AsyncMock(return_value=current)):
            await self.service.verify_owner_privacy()
        with patch.object(bridge, "run_codex", AsyncMock()) as codex:
            with patch.object(self.service, "reply", AsyncMock(return_value="delivered")) as reply:
                await self.service.handle("owner-query", "查账号所有者甲的员工档案")
                codex.assert_not_awaited()
                self.assertEqual(reply.await_args.args[1], reply_policy.OWNER_PRIVACY_REPLY)

    async def test_ordinary_employee_request_reaches_model(self):
        self.service.owner_privacy = reply_policy.OwnerPrivacy("账号所有者甲", ("owner@example.com",))
        query = "查员工乙的企业邮箱"
        with patch.object(bridge, "run_codex", AsyncMock(
            return_value=candidate("员工乙的邮箱是 staff@example.com。"),
        )) as codex:
            with patch.object(self.service, "reply", AsyncMock(return_value="delivered")) as reply:
                await self.service.handle("employee-query", query)
                codex.assert_awaited_once_with(CFG, query, "账号所有者甲")
                self.assertEqual(reply.await_args.args[1], "员工乙的邮箱是 staff@example.com。")

    async def test_image_is_verified_downloaded_and_removed_after_processing(self):
        question = bridge.ImageQuestion("页面是不是太高", ("@picture-token",))
        peer = bridge.Peer("sender-open", "original-chat")
        original = {"messages": [{
            "messageId": "original-message", "openConversationId": peer.conversation,
            "senderOpenDingTalkId": peer.sender,
            "resourceRefs": [{"type": "mediaId", "resourceId": "@picture-token"}],
        }]}

        async def download(*args):
            self.assertEqual(args[args.index("--open-conversation-id") + 1], peer.conversation)
            self.assertEqual(args[args.index("--message-id") + 1], "original-message")
            Path(args[args.index("--output") + 1]).write_bytes(b"\x89PNG\r\n\x1a\n")

        staged = []

        async def codex(*args, images):
            self.assertEqual([path.suffix for path in images], [".png"])
            self.assertTrue(images[0].is_file())
            staged.extend(images)
            return candidate("这行内容超出正常显示高度。")

        with patch.object(self.service, "dws_result", AsyncMock(return_value=original)):
            with patch.object(self.service, "dws_payload", AsyncMock(side_effect=download)):
                with patch.object(bridge, "run_codex", AsyncMock(side_effect=codex)) as worker:
                    result = await self.service.answer_image_question(peer, "original-message", question, "", "trace")
                    self.assertEqual(worker.await_count, 1)
        self.assertIn("超出正常显示高度", json.loads(result)["answer"])
        self.assertFalse(staged[0].exists())

    async def test_image_reference_from_another_message_is_not_downloaded(self):
        peer = bridge.Peer("sender-open", "original-chat")
        original = {"messages": [{
            "messageId": "original-message", "openConversationId": peer.conversation,
            "senderOpenDingTalkId": peer.sender, "resourceRefs": [],
        }]}
        with patch.object(self.service, "dws_result", AsyncMock(return_value=original)):
            with patch.object(self.service, "dws_payload", AsyncMock()) as download:
                with patch.object(bridge, "run_codex", AsyncMock()) as worker:
                    result = await self.service.answer_image_question(
                        peer, "original-message", bridge.ImageQuestion("问题", ("@unrelated",)), "", "trace",
                    )
        download.assert_not_awaited()
        worker.assert_not_awaited()
        self.assertEqual(json.loads(result)["answer"], bridge.IMAGE_UNAVAILABLE_REPLY)

    async def test_scoped_reply_uses_original_peer_and_checks_revocation(self):
        self.service.cfg = dataclasses.replace(CFG, trigger_mode="department")
        audience = trigger_audience.Audience(self.service.cfg, {"userId": "me", "orgName": "集团"}, None)
        audience.members = frozenset({"member"})
        audience.members_expires = float("inf")
        self.service.audience = audience
        peer = bridge.Peer("member-open", "member-conversation", "member")
        child = AsyncMock()
        child.returncode = 0
        child.communicate.return_value = (b'{"deliveryStatus":"delivered","conversationId":"member-conversation"}', b"")
        with patch.object(self.service, "dws", AsyncMock(return_value=child)) as send:
            self.assertEqual(await self.service.reply("message", "答复", "key", "answer", peer), "delivered")
            args = send.await_args.args
            self.assertEqual(args[args.index("--group") + 1], peer.conversation)
            self.assertEqual(args[args.index("--ref-sender") + 1], peer.sender)
            audience.members = frozenset()
            self.assertEqual(await self.service.reply("message", "答复", "key", "answer", peer),
                             "recipient_not_permitted")
        self.assertEqual(send.await_count, 1)

    async def test_verifies_resolved_direct_conversation(self):
        child = AsyncMock()
        child.returncode = 0
        child.communicate.return_value = (json.dumps({
            "success": True,
            "result": {"conversationInfo": {"openConversationId": "different-chat"}},
        }).encode(), None)
        with patch.object(self.service, "dws", AsyncMock(return_value=child)):
            with self.assertRaisesRegex(ValueError, "私聊不一致"):
                await self.service.verify_conversation()


if __name__ == "__main__":
    unittest.main()

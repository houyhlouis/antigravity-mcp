"""AG-06. Real stdio, synthetic peer offers and a durable operation journal."""
import asyncio
import os
from contextlib import AsyncExitStack, closing
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

from antigravity_local_mcp.errors import BridgeError
from antigravity_local_mcp.service import Service
from antigravity_local_mcp.store import Store
from tests.helpers import Harness, key


PEER = Path(__file__).resolve().parent / "fixtures" / "audit_settings" / "fault_peer.py"
MODE = "session/set_mode"
MODEL = "session/set_model"
CONFIG = "session/set_config_option"


class SettingsReceipts(Harness):
    async def asyncSetUp(self):
        self.files(agy_binary=str(PEER))
        self.resources = AsyncExitStack()
        self.addAsyncCleanup(self.resources.aclose)
        await self.restart()

    async def restart(self):
        await self.resources.aclose()
        self.store = Store(self.config.state_dir)
        self.resources.callback(self.store.close)
        self.service = Service(self.config, self.store)
        self.resources.push_async_callback(self.service.close)

    async def completed(self, profile=""):
        with patch.dict(os.environ, FAKE_SETTINGS_PROFILE=profile):
            tid = (await self.start("first"))["task_id"]
        async with asyncio.timeout(10), self.service.condition:
            await self.service.condition.wait_for(lambda: self.service.task(tid)["status"] == "completed")
        return tid

    def methods(self, offset):
        return [r["method"] for r in self.native()[offset:] if "method" in r]

    async def refusal(self, tool, tid, args, code):
        with self.assertRaises(BridgeError) as caught:
            await self.control(tool, tid, **args)
        error = caught.exception.to_dict()
        self.assertEqual(error["code"], code)
        self.assertEqual(error["ids"]["task_id"], tid)
        self.assertEqual(error["ids"]["operation_id"], args["request_id"])
        return error

    async def test_preflight_validates_all_current_offers_and_preserves_pending_authority(self):
        task, request = await self.pending("#fake:permission")
        tid = task["task_id"]
        before = self.native()
        for values in (dict(mode="accept-edits", model="missing"), dict(mode="plan", effort="max"),
                       dict(mode="plan", model="gemini-3.8-flash", effort="max")):
            args = dict(request_id=key(), **values)
            first = await self.refusal("settings", tid, args, "invalid_arguments")
            self.assertEqual(first, await self.refusal("settings", tid, args, "invalid_arguments"))
        args = dict(request_id=key(), prompt="guarded", steer=True, expected_turn_id="turn-1",
                    mode="accept-edits", model="missing")
        await self.refusal("send", tid, args, "invalid_arguments")
        await self.refusal("send", tid, {**args, "expected_turn_id": "turn-0", "request_id": key()}, "stale_turn")
        self.assertEqual(self.service.pending_request(request["request_id"]), request)
        self.assertFalse(self.config.approval_relay)
        self.assertEqual((await self.call("get", task_id=tid))["mode"], "default")
        self.assertEqual(self.native(), before)

    async def test_legacy_and_config_only_routes_follow_offers(self):
        for profile, changes, unavailable, methods in (
                ("mode_only", {"mode": "plan"}, {"mode": "plan", "model": "other"}, [MODE]),
                ("model_only", {"model": "gemini-3.8-flash-low"},
                 {"model": "gemini-3.8-flash-low", "effort": "low"}, [MODEL]),
                ("config_only", {"mode": "plan", "model": "other", "effort": "medium"},
                 {"mode": "plan", "model": "missing"}, [CONFIG] * 3)):
            with self.subTest(profile=profile):
                tid = await self.completed(profile)
                start = len(self.native())
                with self.assert_code("invalid_arguments"):
                    await self.control("settings", tid, **unavailable)
                self.assertEqual(self.methods(start), [])
                op = key()
                result = await self.control("settings", tid, request_id=op, **changes)
                self.assertEqual({k: result[k] for k in changes}, changes)
                self.assertEqual(result, await self.control("settings", tid, request_id=op, **changes))
                self.assertEqual(self.methods(start), methods)
                if profile == "config_only":
                    self.assertEqual([r["params"]["configId"] for r in self.native()[start:]],
                                     ["select-mode", "select-model", "select-thought_level"])
                await self.control("close", tid)

    async def test_model_dependent_effort_checked_against_new_offer(self):
        tid = await self.completed("dynamic")
        start = len(self.native())
        # High is available on the current model. The new offer removes it.
        args = dict(request_id=key(), mode="plan", model="other", effort="high", expected_turn_id="turn-1",
                    prompt="must not run")
        error = await self.refusal("send", tid, args, "invalid_arguments")
        self.assertFalse(error["uncertain"])
        self.assertEqual(error["settings_receipt"], {"acknowledged": ["mode", "model"], "failed_field": "effort",
                         "observed": {"mode": "plan", "model": "other", "effort": "low"}, "unknown": []})
        self.assertEqual(error["available_efforts"], ["low", "max"])
        self.assertEqual(self.methods(start), [MODE, CONFIG])
        after = await self.call("get", task_id=tid)
        self.assertEqual((after["turn_id"], after["mode"], after["model"], after["effort"]),
                         ("turn-1", "plan", "other", "low"))
        await self.control("close", tid)
        tid = await self.completed("dynamic")
        # Max only becomes available on the newly selected model.
        result = await self.control("settings", tid, model="other", effort="max")
        self.assertEqual((result["model"], result["effort"]), ("other", "max"))

    async def test_reopened_model_change_without_effort_keeps_new_models_own_default(self):
        for saved in (False, True):
            with self.subTest(saved=saved), patch.dict(os.environ, FAKE_SETTINGS_PROFILE="dynamic"):
                tid = await self.completed("dynamic")
                await self.control("close", tid)
                if saved:
                    await self.control("settings", tid, model="other")
                start = len(self.native())
                await self.control("send", tid, prompt="next", **({} if saved else {"model": "other"}))
                await self.control("close", tid)
                state = self.store.task(tid)
                self.assertEqual((state["model"], state["effort"]), ("other", "low"))
                self.assertEqual(self.methods(start), ["initialize", "session/resume", CONFIG,
                                                       "session/prompt", "session/close"])

    async def test_partial_rejection_survives_key_replay_and_restart_on_settings_and_send(self):
        for tool in ("settings", "send"):
            with self.subTest(tool=tool):
                tid = await self.completed("reject")
                turn = self.store.turn(tid, "turn-1")
                args = dict(request_id=key(), mode="accept-edits", model="other", effort="low")
                if tool == "send":
                    args.update(prompt="withheld", expected_turn_id="turn-1")
                start = len(self.native())
                error = await self.refusal(tool, tid, args, "native_rejected")
                self.assertFalse(error["uncertain"])
                self.assertEqual(error["settings_receipt"], {"acknowledged": ["mode"], "unknown": [],
                    "failed_field": "model", "observed": {"mode": "accept-edits",
                    "model": "gemini-3.8-flash-high", "effort": "high"}})
                self.assertEqual(error, await self.refusal(tool, tid, args, "native_rejected"))
                self.assertEqual(self.methods(start), [MODE, CONFIG])
                self.assertEqual(self.store.task(tid)["mode"], "accept-edits")
                await self.restart()
                trace = self.native()
                self.assertEqual(error, await self.refusal(tool, tid, args, "native_rejected"))
                with self.assert_code("operation_conflict"):
                    await self.control(tool, tid, **{**args, "mode": "plan"})
                self.assertEqual(self.store.turn(tid, "turn-1"), turn)
                self.assertEqual(self.native(), trace)

    async def test_implicit_and_explicit_resume_do_not_restore_stale_values_after_partial_failure(self):
        for tool in ("resume", "send"):
            with self.subTest(tool=tool):
                tid = await self.completed()
                turn = self.store.turn(tid, "turn-1")
                await self.control("close", tid)
                await self.control("settings", tid, mode="plan", model="other")
                start = len(self.native())
                args = dict(request_id=key())
                if tool == "send":
                    args.update(expected_turn_id="turn-1", prompt="withheld")
                with patch.dict(os.environ, FAKE_SETTINGS_PROFILE="reject"):
                    error = await self.refusal(tool, tid, args, "native_rejected")
                self.assertEqual(error["settings_receipt"]["acknowledged"], ["mode"])
                self.assertEqual(self.methods(start), ["initialize", "session/resume", MODE, CONFIG, "session/close"])
                after = await self.call("get", task_id=tid)
                self.assertEqual((after["status"], after["mode"], after["model"]),
                                 ("closed", "plan", "gemini-3.8-flash-high"))
                self.assertEqual(turn, self.store.turn(tid, "turn-1"))
                self.assertNotIn(tid, self.service.sessions)
                self.assertEqual(error, await self.refusal(tool, tid, args, "native_rejected"))

    async def test_narrower_offer_after_reopen_check_precedes_restoring_saved_mode(self):
        tid = await self.completed()
        await self.control("close", tid)
        await self.control("settings", tid, mode="plan")
        start = len(self.native())
        with patch.dict(os.environ, FAKE_SETTINGS_PROFILE="mode_only"), self.assert_code("invalid_arguments"):
            await self.control("send", tid, model="other", expected_turn_id="turn-1", prompt="withheld")
        self.assertEqual(self.methods(start), ["initialize", "session/resume", "session/close"])

    async def test_ambiguous_model_outcomes_record_unknown_fields_without_retry_or_rollback(self):
        for profile, code in (("disconnect", "transport_unavailable"), ("silent", "native_timeout"),
                              ("malformed", "native_rejected"), ("missing_ack", "invalid_response")):
            with self.subTest(profile=profile):
                tid = await self.completed(profile)
                turn = self.store.turn(tid, "turn-1")
                start = len(self.native())
                args = dict(request_id=key(), mode="plan", model="other", effort="low",
                            expected_turn_id="turn-1", prompt="withheld")
                with patch("antigravity_local_mcp.acp.REQUEST_TIMEOUT", 1):
                    error = await self.refusal("send", tid, args, code)
                receipt = {"acknowledged": ["mode"], "unknown": ["model", "effort"], "failed_field": "model",
                           "observed": {"mode": "plan", "model": None, "effort": None}}
                self.assertTrue(error["uncertain"])
                self.assertEqual(error["settings_receipt"], receipt)
                self.assertEqual(self.methods(start), [MODE, CONFIG])
                self.assertEqual(self.store.task(tid)["status"], "uncertain")
                await self.control("close", tid)
                await self.restart()
                replay = await self.refusal("send", tid, args, "operation_uncertain")
                self.assertEqual(replay["settings_receipt"], receipt)
                self.assertEqual(self.store.turn(tid, "turn-1"), turn)
                self.assertEqual(self.methods(start), [MODE, CONFIG])
                await self.control("resume", tid)
                self.assertEqual(self.methods(start), [MODE, CONFIG, "initialize", "session/resume", MODE])
                await self.control("close", tid)

    async def test_contradictory_reply_or_neighbouring_update_withholds_prompt_and_reports_mode(self):
        for tool, phase, explicit in (("send", "reply", True), ("settings", "reply", True),
                                      ("send", "before", True), ("send", "after", True),
                                      ("settings", "after", False), ("send", "reply", False),
                                      ("send", "dispatch", False)):
            with self.subTest(tool=tool, phase=phase, explicit=explicit):
                tid = await self.completed()
                session = self.service.sessions[tid]
                request, apply = session.peer.request, session.settings
                start = len(self.native())

                def changed(options):
                    next(o for o in options if o["id"] == "mode")["currentValue"] = "accept-edits"
                    return options

                def notify(options):
                    # Deliver synchronously in the same read batch as the reply.
                    update = {"sessionUpdate": "config_option_update", "configOptions": changed(deepcopy(options))}
                    session.message({"method": "session/update", "params": {
                                     "sessionId": session.task["session_id"], "update": update}})

                async def intercept(method, params, *, on_result):
                    def frame(reply):
                        options = reply["configOptions"]
                        if phase == "before":
                            notify(options)
                        if phase == "reply":
                            changed(options)
                        on_result(reply)
                        if phase == "after":
                            notify(options)
                    return await request(method, params, on_result=frame if method == CONFIG else on_result)

                async def late(args):
                    receipt = await apply(args)
                    if phase == "dispatch":
                        notify(session.task["config_options"])
                    return receipt

                args = dict(request_id=key(), model="other")
                if explicit:
                    args["mode"] = "plan"
                if tool == "send":
                    args.update(prompt="guarded", expected_turn_id="turn-1")
                with patch.object(session.peer, "request", intercept), patch.object(session, "settings", late):
                    error = await self.refusal(tool, tid, args, "invalid_response")
                receipt = error["settings_receipt"]
                self.assertEqual(receipt["acknowledged"], ["mode", "model"] if explicit else ["model"])
                self.assertEqual(receipt["failed_field"], "mode")
                self.assertEqual(receipt["observed"]["model"], "other")
                state = await self.call("get", task_id=tid)
                self.assertEqual(state["turn_id"], "turn-1")
                self.assertEqual(state["mode"], receipt["observed"]["mode"])
                if phase == "before":
                    self.assertEqual(receipt["conflicting_observation"], {"mode": "accept-edits"})
                    self.assertEqual(state["mode"], "plan")
                else:
                    self.assertEqual(state["mode"], "accept-edits")
                self.assertEqual(error, await self.refusal(tool, tid, args, "invalid_response"))
                self.assertEqual(self.methods(start), [MODE, CONFIG] if explicit else [CONFIG])
                self.assertTrue(state["mode_confirmation_required"])
                with self.assert_code("state_conflict"):
                    await self.control("send", tid, prompt="no implicit permission")
                self.assertEqual(self.methods(start), [MODE, CONFIG] if explicit else [CONFIG])
                if phase == "dispatch":
                    await self.control("settings", tid, mode="plan")
                    await self.control("send", tid, prompt="explicit settings")
                else:
                    await self.control("close", tid)
                    resume_start = len(self.native())
                    resumed = await self.control("resume", tid)
                    self.assertIn("mode", " ".join(resumed["reconciliation"]["next_steps"]))
                    self.assertNotIn(MODE, self.methods(resume_start))
                    with self.assert_code("state_conflict"):
                        await self.control("send", tid, prompt="no implicit permission")
                    await self.control("send", tid, mode="plan", prompt="explicit send")
                self.assertFalse(self.store.task(tid).get("mode_confirmation_required"))
                self.assertEqual(self.store.task(tid)["mode"], "plan")
                await self.control("close", tid)

    async def test_lost_mode_ack_is_not_restored_until_explicitly_confirmed(self):
        tid = (await self.start("#fake:uncertain"))["task_id"]
        async with asyncio.timeout(10), self.service.condition:
            await self.service.condition.wait_for(lambda: self.service.task(tid)["status"] == "completed")
        with patch("antigravity_local_mcp.acp.REQUEST_TIMEOUT", 0.5):
            error = await self.refusal("settings", tid, dict(request_id=key(), mode="accept-edits"), "native_timeout")
        self.assertEqual(error["settings_receipt"]["unknown"], ["mode"])
        await self.control("close", tid)
        await self.restart()
        start = len(self.native())
        with self.assert_code("state_conflict"):
            await self.control("send", tid, prompt="blocked")
        await self.control("resume", tid)
        with self.assert_code("state_conflict"):
            await self.control("send", tid, prompt="blocked")
        self.assertEqual(self.methods(start), ["initialize", "session/resume"])
        await self.control("send", tid, prompt="confirmed", mode="default")
        self.assertFalse(self.store.task(tid).get("mode_confirmation_required"))
        await self.control("close", tid)
        self.assertEqual(self.methods(start), ["initialize", "session/resume", MODE, "session/prompt", "session/close"])

    async def test_later_mode_notification_requires_confirmation_across_restart(self):
        for kind in ("current_mode_update", "config_option_update"):
            with self.subTest(kind=kind):
                tid = await self.completed()
                session = self.service.sessions[tid]

                def notify(mode):
                    update = {"sessionUpdate": kind}
                    if kind == "current_mode_update":
                        update["currentModeId"] = mode
                    else:
                        options = deepcopy(session.task["config_options"])
                        next(o for o in options if o["id"] == "mode")["currentValue"] = mode
                        update["configOptions"] = options
                    session.message({"method": "session/update", "params": {
                                    "sessionId": session.task["session_id"], "update": update}})

                notify("default")
                self.assertFalse(self.store.task(tid).get("mode_confirmation_required"))
                await self.control("settings", tid, mode="plan")
                notify("plan")
                self.assertFalse(self.store.task(tid).get("mode_confirmation_required"))
                before = len(self.native())
                with closing(Store(self.config.state_dir)) as reader:
                    observations = []
                    save = self.store.save_task

                    def observe(task):
                        save(task)
                        old = reader.task(tid)
                        observations.append((old["mode"], old.get("mode_confirmation_required")))

                    with patch.object(self.store, "save_task", observe):
                        notify("accept-edits")
                    self.assertTrue(observations)
                    self.assertEqual(set(observations), {("plan", None)})
                    changed = reader.task(tid)
                    self.assertEqual((changed["mode"], changed["mode_confirmation_required"]), ("accept-edits", True))
                args = dict(request_id=key(), expected_turn_id="turn-1", prompt="blocked")
                error = await self.refusal("send", tid, args, "state_conflict")
                self.assertEqual(self.methods(before), [])
                await self.restart()
                self.assertTrue(self.store.task(tid)["mode_confirmation_required"])
                self.assertEqual(error, await self.refusal("send", tid, args, "state_conflict"))
                await self.control("resume", tid)
                with self.assert_code("state_conflict"):
                    await self.control("send", tid, prompt="still blocked")
                self.assertNotIn(MODE, self.methods(before))
                await self.control("send", tid, prompt="confirmed", mode="plan")
                await self.control("close", tid)
                self.assertEqual(self.methods(before).count("session/prompt"), 1)
                self.assertEqual(self.methods(before).count(MODE), 1)
                self.assertFalse(self.store.task(tid).get("mode_confirmation_required"))

    async def test_restart_during_second_field_keeps_prior_ack_and_marks_pending_unknown(self):
        tid = await self.completed("silent")
        peer = self.service.sessions[tid].peer
        sent = asyncio.Event()
        begin = peer.begin
        args = dict(request_id=key(), mode="plan", model="other", effort="low")

        def mark_written(method, params, callback):
            rid = begin(method, params, callback)
            if method == CONFIG:
                sent.set()
            return rid

        with patch.object(peer, "begin", mark_written), closing(Store(self.root / "snapshot")) as copy:
            pending = asyncio.create_task(self.control("settings", tid, **args))
            try:
                await asyncio.wait_for(sent.wait(), 5)
                self.store.db.backup(copy.db)
                recovered = Service(self.config, copy)
                try:
                    state = copy.task(tid)
                    self.assertEqual((state["status"], state["mode"], state["model"], state["effort"]),
                                     ("uncertain", "plan", None, None))
                    with self.assertRaises(BridgeError) as caught:
                        await recovered.call("agy_settings", {"task_id": tid, **args})
                    self.assertEqual(caught.exception.code, "operation_uncertain")
                    receipt = caught.exception.extra["settings_receipt"]
                    self.assertEqual(receipt["acknowledged"], ["mode"])
                    self.assertEqual(receipt["unknown"], ["model", "effort"])
                finally:
                    await recovered.close()
            finally:
                pending.cancel()
                await asyncio.gather(pending, return_exceptions=True)
        await self.control("close", tid)
        self.assertEqual([m for m in self.methods(0) if m.startswith("session/set_")], [MODE, CONFIG])

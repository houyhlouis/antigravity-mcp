"""AG-02. Synthetic load streams exercise attribution, not live CLI behavior."""
import json
import os
from contextlib import AsyncExitStack
from unittest.mock import patch

from antigravity_local_mcp import lifecycle as life
from antigravity_local_mcp.events import Journal
from antigravity_local_mcp.service import Service
from antigravity_local_mcp.store import Store
from tests.audit_lifecycle_helpers import LifecycleHarness
from tests.helpers import key

USER = "user_message_chunk"
AGENT = "agent_message_chunk"


def chunk(kind, text, **fields):
    return {"sessionUpdate": kind, "content": {"type": "text", "text": text}, **fields}


class ReplayTests(LifecycleHarness):
    async def asyncSetUp(self):
        self.files()
        self.resources = AsyncExitStack()
        self.addAsyncCleanup(self.resources.aclose)
        await self.restart()

    async def restart(self):
        await self.resources.aclose()
        self.store = Store(self.config.state_dir)
        self.resources.callback(self.store.close)
        self.service = Service(self.config, self.store)
        self.resources.push_async_callback(self.service.close)

    def fixture(self, sid, *entries):
        rows = [("cwd", str(self.work)), *entries]
        (self.history / sid).write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")

    async def settled(self, tid, status):
        await self.wait_until(lambda: self.store.task(tid)["status"] == status)
        return await self.call("get", task_id=tid, view="result")

    async def load(self, tid, expected, *, status, operation=None):
        offset = len(self.native())
        op = operation or key()
        receipt = await self.control("resume", tid, replay_history=True, request_id=op)
        self.assertEqual(receipt, await self.call("resume", task_id=tid, replay_history=True, operation_id=op))
        trace = self.trace(offset)
        self.assertEqual(trace.count("session/load"), 1)
        self.assertFalse(any(isinstance(call, tuple) for call in trace), trace)
        history = receipt["reconciliation"]["history"]
        self.assertEqual(history["status"], status)
        self.assertEqual(history["source"], "session/load")
        self.assertEqual(history["completeness"], "unverified")
        self.assertTrue(history["reason"])
        result = await self.call("get", task_id=tid, view="result")
        self.assertEqual((result["turn_id"], result["final_message"]), (history["turn_id"], expected))
        self.assertEqual(receipt["summary"], expected)
        if status != "preserved":
            self.assertEqual((receipt["turn_status"], receipt["stop_reason"]), ("unknown", None))
            self.assertTrue(receipt["reconciliation"]["unknown"])
            self.assertEqual((result["status"], result["stop_reason"]), ("unknown", None))
            self.assertFalse(result["evidence_complete"])
            self.assertTrue(result["evidence_lost"])
        await self.control("close", tid)
        return receipt

    @patch.dict(os.environ, FAKE_AGY_VERSION="1.5.21")
    async def test_middle_of_replay_after_restart_and_repeated_keys(self):
        for engine in ("acp", "headless"):
            with self.subTest(engine=engine):
                offset = len(self.native())
                first = await self.start("first", engine=engine)
                tid, sid = first["task_id"], first["session_id"]
                original = await self.settled(tid, "completed")
                send, resume = key(), key()
                sent = await self.control("send", tid, prompt="λ #fake:crash", request_id=send)
                lost = await self.settled(tid, "needs_resume")
                self.assertEqual(lost["turn_id"], "turn-2")
                await self.restart()
                self.fixture(sid, (USER, "first"), (AGENT, "Unrelated first"),
                             (USER, "native only"), (AGENT, "Earlier native answer"),
                             (USER, "λ "), (USER, "#fake:"), (USER, "crash"),
                             ("agent_thought_chunk", "Not an answer"), (AGENT, "Right "), (AGENT, "reply."),
                             (USER, "later"), (AGENT, "Wrong reply"), (USER, "last"), (AGENT, "Wrong again"))
                receipt = await self.load(tid, "Right reply.", status="restored", operation=resume)
                self.assertEqual(receipt["reconciliation"]["history"]["native_ordinal"], 3)
                self.assertEqual(receipt["turn_id"], "turn-2")
                self.assertNotIn("Wrong", receipt["summary"])
                self.assertEqual(await self.call("get", task_id=tid, view="result", turn_id="turn-1"), original)
                await self.restart()
                self.assertEqual(await self.call("send", task_id=tid, prompt="λ #fake:crash", operation_id=send), sent)
                self.assertEqual(await self.control("resume", tid, replay_history=True, request_id=resume), receipt)
                trace = self.trace(offset)
                self.assertEqual([x[1] for x in trace if isinstance(x, tuple)], ["first", "λ #fake:crash"])
                self.assertEqual(trace.count("session/load"), 1)
                final = await self.call("get", task_id=tid, view="result", turn_id="turn-2")
                self.assertEqual(final["final_message"], "Right reply.")
                self.assertEqual(final["ended_at"], lost["ended_at"])
                self.assertIsNone(final["stop_reason"])

    @patch.dict(os.environ, FAKE_AGY_VERSION="1.5.21", FAKE_AGY_AUDIT_FAULT="lose_second")
    async def test_repeated_prompts_require_the_correct_occurrence_and_its_own_answer(self):
        prefix = "λ" * 250
        for engine in ("acp", "headless"):
            for earlier, target in (("continue", "continue"), (prefix + "A", prefix + "B")):
                with self.subTest(engine=engine, repeated=earlier == target):
                    first = await self.start(earlier, engine=engine)
                    tid, sid = first["task_id"], first["session_id"]
                    before = await self.settled(tid, "completed")
                    await self.control("send", tid, prompt=target)
                    lost = await self.settled(tid, "needs_resume")
                    self.assertEqual(lost["prompt_preview"], before["prompt_preview"])
                    rows = [(USER, earlier), (AGENT, "Wrong answer"), (USER, target)]
                    self.fixture(sid, *rows)
                    await self.load(tid, "", status="unattributed")
                    self.fixture(sid, *rows, (AGENT, "Second"), (USER, target), (AGENT, "Duplicate"))
                    await self.load(tid, "", status="unattributed")
                    self.fixture(sid, *rows, (AGENT, "Second"))
                    await self.load(tid, "Second", status="restored")
                    self.assertEqual(await self.call("get", task_id=tid, view="result", turn_id="turn-1"), before)

    @patch.dict(os.environ, FAKE_AGY_VERSION="1.5.13")
    async def test_early_load_reply_does_not_prove_completeness_or_replace_longer_text(self):
        for engine in ("acp", "headless"):
            with self.subTest(engine=engine):
                start = await self.start("#fake:crash", engine=engine)
                tid, sid = start["task_id"], start["session_id"]
                await self.settled(tid, "needs_resume")
                self.fixture(sid, (USER, "#fake:crash"), (AGENT, "Partial"), (USER, "later"), (AGENT, "Wrong"))
                receipt = await self.load(tid, "Partial", status="restored")
                history = receipt["reconciliation"]["history"]
                self.assertEqual(history["agent_version"], "1.5.13")
                self.assertIn("1.5.15", history["version_warning"])
                self.assertEqual(history["native_ordinal"], 1)
                for reply in ("Par", "Conflicting"):
                    self.fixture(sid, (USER, "#fake:crash"), (AGENT, reply))
                    await self.load(tid, "Partial", status="unattributed")
                self.fixture(sid, (USER, "#fake:crash"), (AGENT, "Partial"), (AGENT, " extended"))
                await self.load(tid, "Partial extended", status="restored")
                await self.load(tid, "Partial extended", status="restored")

    async def test_authoritative_result_survives_a_conflicting_replay(self):
        for engine in ("acp", "headless"):
            with self.subTest(engine=engine):
                start = await self.start("authoritative", engine=engine)
                tid, sid = start["task_id"], start["session_id"]
                result = await self.settled(tid, "completed")
                await self.control("close", tid)
                self.fixture(sid, (USER, "authoritative"), (AGENT, "Contradictory answer"))
                receipt = await self.load(tid, result["final_message"], status="preserved")
                self.assertEqual(receipt["reconciliation"]["unknown"], [])
                self.assertEqual(await self.call("get", task_id=tid, view="result"), result)
                self.assertNotIn("Contradictory", receipt["summary"])

    async def test_context_images_and_secrets_match_in_full_without_public_provenance(self):
        (self.work / "note").write_text("private-file-content", encoding="utf-8")
        (self.work / "pic").write_bytes(b"\x89PNG\r\n\x1a\nprivate-image")
        prompt = "#fake:crash token=private-token"
        for engine in ("acp", "headless"):
            with self.subTest(engine=engine):
                offset = len(self.native())
                start = await self.start(prompt, engine=engine, context_files=["note"],
                                         **({"images": ["pic"]} if engine == "acp" else {}))
                tid, sid = start["task_id"], start["session_id"]
                lost = await self.settled(tid, "needs_resume")
                self.assertIn("[REDACTED]", lost["prompt_preview"])
                native = self.native()[offset:]
                hidden = ["private-file-content", "private-token", "_input"]
                if engine == "acp":
                    blocks = next(m["params"]["prompt"] for m in native if m.get("method") == "session/prompt")
                    extra = [("update", {"sessionUpdate": USER, "content": block}) for block in blocks[1:]]
                    hidden.append(blocks[-1]["data"])
                else:
                    inline = next(m["message"]["content"] for m in native if m.get("event") == "user")
                    self.assertIn("private-file-content", inline)
                    extra = [(USER, inline[len(prompt):])]
                user = [(USER, "#fake:crash token="), (USER, "private-token")]
                self.fixture(sid, *user, (AGENT, "Wrong without context"))
                await self.load(tid, "", status="unattributed")
                self.fixture(sid, *user, *extra, (AGENT, "Right with context"))
                receipt = await self.load(tid, "Right with context", status="restored")
                private = self.store.turn(tid, "turn-1")["_input"]
                self.assertEqual(private["session_id"], sid)
                hidden.append(private["digest"])
                events = await self.call("events", task_id=tid)
                replies = [row["data"]["text"] for row in events["events"] if row["kind"] == "history"
                           and row["data"]["session_update"] == AGENT]
                self.assertEqual(replies, ["Wrong without context", "Right with context"])
                public = [start, lost, receipt, events, await self.call("history", task_id=tid),
                          await self.call("get", task_id=tid), await self.call("get", task_id=tid, view="result")]
                saved = [row[0] for row in self.store.db.execute("SELECT result FROM operations")]
                for value in hidden:
                    self.assertNotIn(value, json.dumps(public + saved))
                self.assertNotIn("private-file-content", json.dumps(private))

    async def test_import_preserves_chunk_boundaries_and_allows_a_later_local_turn(self):
        sid = "synthetic-import"
        self.fixture(sid, (USER, "im"), (USER, "port"), (AGENT, "First"), (AGENT, " answer"),
                     ("update", chunk(USER, "no answer", messageId="second")),
                     ("update", chunk(USER, "third", messageId="third")), (AGENT, "Third answer"))
        imported = await self.call("sessions", action="import", workdir=str(self.work), session_id=sid,
                                   confirm_not_open=True, request_id=key())
        tid = imported["task_id"]
        turns = (await self.call("history", task_id=tid))["turns"]
        self.assertEqual([(t["prompt_preview"], t["final_message_preview"]) for t in reversed(turns)],
                         [("import", "First answer"), ("no answer", ""), ("third", "Third answer")])
        for item in turns:
            self.assertEqual((item["started_at"], item["ended_at"], item["status"], item["stop_reason"]),
                             (None, None, "unknown", None))
        await self.control("send", tid, prompt="#fake:crash")
        await self.settled(tid, "needs_resume")
        with (self.history / sid).open("a", encoding="utf-8") as stream:
            stream.write(json.dumps([AGENT, "Local answer"]) + "\n")
        receipt = await self.load(tid, "Local answer", status="restored")
        self.assertEqual(receipt["turn_id"], "turn-4")
        self.assertEqual((await self.call("history", task_id=tid))["turns"][1:], turns)

    async def test_legacy_record_never_matches_a_display_preview(self):
        start = await self.start("#fake:crash token=original")
        tid, sid = start["task_id"], start["session_id"]
        await self.settled(tid, "needs_resume")
        turn = self.store.turn(tid, "turn-1")
        turn.pop("_input")
        self.store.save_turn(tid, turn)
        await self.restart()
        self.fixture(sid, (USER, "#fake:crash token=different"), (AGENT, "Unrelated"))
        receipt = await self.load(tid, "", status="unattributed")
        self.assertIn("verified input", receipt["reconciliation"]["history"]["reason"])
        self.assertEqual(self.store.turn(tid, "turn-1"), turn)
        self.assertIn("Unrelated", json.dumps(await self.call("events", task_id=tid)))

    def journal(self, *prompts):
        task = life.new_task(self.store.project(self.work), {}, [])
        task["session_id"] = key()
        journal = Journal(task, self.store, self.service.wake)
        for prompt in prompts:
            journal.turn = life.start_turn(task, prompt)
            journal.save()
        return journal

    def replay(self, journal, *updates):
        life.lost(journal.task, journal.turn)
        journal.history_mode = True
        for update in updates:
            journal.update(update)
        journal.history_mode = False
        return journal.reconcile()

    async def test_optional_live_id_disambiguates_the_same_text_and_rejects_conflicts(self):
        # Synthetic optional IDs. The recorded 1.5.13 fixtures provide none.
        journal = self.journal("same", "same")
        user = chunk(USER, "same", messageId="expected")
        journal.update(user)
        other = chunk(USER, "same", messageId="unrelated")
        answer = chunk(AGENT, "Right")
        evidence = self.replay(journal, other, chunk(AGENT, "Wrong"), user, answer, other, chunk(AGENT, "Later"))
        self.assertEqual(evidence.text, "Right")
        self.assertIn("message ID", evidence.reason)
        for entries in ((other, answer), (user, answer, user, answer),
                        (chunk(USER, "different", messageId="expected"), answer)):
            with self.subTest(entries=entries):
                self.assertEqual(self.replay(journal, *entries).text, "")
        conflicting = self.replay(journal, {**user, "turnId": "first"}, {**answer, "turnId": "second"})
        self.assertEqual(conflicting.text, "")
        self.assertIn("conflict", conflicting.reason)

    async def test_assistant_turn_ids_must_agree_even_without_a_user_turn_id(self):
        journal = self.journal("target")
        user = chunk(USER, "target")
        right = chunk(AGENT, "Right", turnId="A")
        wrong = chunk(AGENT, "Wrong", turnId="B")
        for entries in ((right, wrong), (right, chunk(AGENT, " middle"), wrong)):
            with self.subTest(entries=entries):
                rejected = self.replay(journal, user, *entries)
                self.assertEqual(rejected.text, "")
                self.assertIn("conflict", rejected.reason)
        accepted = self.replay(journal, user, right, chunk(AGENT, " middle"), chunk(AGENT, " end", turnId="A"))
        self.assertEqual(accepted.text, "Right middle end")

    async def test_import_does_not_combine_contradictory_assistant_turns(self):
        sid = "conflicting-assistant-ids"
        self.fixture(sid, (USER, "target"), ("update", chunk(AGENT, "One", turnId="A")),
                     ("update", chunk(AGENT, "Two", turnId="B")))
        imported = await self.call("sessions", action="import", workdir=str(self.work), session_id=sid,
                                   confirm_not_open=True, request_id=key())
        tid = imported["task_id"]
        result = await self.call("get", task_id=tid, view="result")
        self.assertEqual((imported["summary"], result["final_message"], result["status"]), ("", "", "unknown"))
        events = (await self.call("events", task_id=tid))["events"]
        self.assertEqual([e["data"]["text"] for e in events if e["kind"] == "history"
                          and e["data"]["session_update"] == AGENT], ["One", "Two"])

    async def test_an_earlier_known_message_cannot_belong_to_the_next_identical_prompt(self):
        journal = self.journal("continue")
        first = chunk(USER, "continue", messageId="first")
        journal.update(first)
        journal.turn = life.start_turn(journal.task, "continue")
        journal.save()
        native = chunk(USER, "continue", messageId="older-native-only")
        second = chunk(USER, "continue", messageId="second")
        earlier = chunk(AGENT, "Earlier")
        for before, after in ((native, first), (first, first), (chunk(USER, "continue"), first),
                              (native, second)):
            with self.subTest(before=before, after=after):
                rejected = self.replay(journal, before, chunk(AGENT, "Native"), after, earlier)
                self.assertEqual(rejected.text, "")
        for after in (second, chunk(USER, "continue")):
            with self.subTest(after=after):
                accepted = self.replay(journal, first, earlier, after, chunk(AGENT, "Right"))
                self.assertEqual((accepted.text, accepted.native_ordinal), ("Right", 2))

    async def test_split_native_ids_can_identify_a_target_without_its_prefix(self):
        journal = self.journal("continue")
        first = chunk(USER, "continue", messageId="first")
        journal.update({**first, "turnId": "one"})
        journal.turn = life.start_turn(journal.task, "continue")
        journal.save()
        second = chunk(USER, "continue", messageId="second")
        journal.update({**second, "turnId": "two"})
        earlier, right = chunk(AGENT, "Earlier", turnId="one"), chunk(AGENT, "Right", turnId="two")
        for prefix in ((), (first, earlier), (first, chunk(AGENT, "Earlier"))):
            with self.subTest(prefix=prefix):
                accepted = self.replay(journal, *prefix, second, right)
                self.assertEqual(accepted.text, "Right")
                self.assertIn("message ID", accepted.reason)
        for entries in ((second, earlier), (second, chunk(AGENT, "No turn ID")),
                        (first, earlier, first, right), (second, right, first, earlier),
                        (first, right, second, right), (second, right, chunk(USER, "other", turnId="three"), right)):
            with self.subTest(entries=entries):
                self.assertEqual(self.replay(journal, *entries).text, "")
        tid = journal.task["task_id"]
        legacy = self.store.turn(tid, "turn-1")
        legacy.pop("_input")
        self.store.save_turn(tid, legacy)
        self.assertEqual(self.replay(journal, second, right).text, "Right")

    async def test_prior_assistant_turn_id_rejects_a_shifted_repeated_answer(self):
        journal = self.journal("continue")
        journal.update(chunk(AGENT, "Earlier", turnId="one"))
        journal.flush()
        journal.turn = life.start_turn(journal.task, "continue")
        journal.save()
        user = chunk(USER, "continue")
        earlier = chunk(AGENT, "Earlier", turnId="one")
        second = chunk(AGENT, "Right", turnId="two")
        self.assertEqual(self.replay(journal, user, second, user, earlier).text, "")
        self.assertEqual(self.replay(journal, user, earlier, user, second).text, "Right")

    async def test_missing_local_or_native_prefix_steering_and_adjacent_inputs(self):
        user, wrong = chunk(USER, "target"), chunk(AGENT, "Wrong")
        journal = self.journal("missing", "target")
        self.assertEqual(self.replay(journal, user, wrong).text, "")
        first = chunk(USER, "missing")
        self.store.db.execute("DELETE FROM turns WHERE task=? AND number=1", (journal.task["task_id"],))
        self.assertEqual(self.replay(journal, first, wrong, user, wrong).text, "")
        journal = self.journal("target")
        self.assertEqual(self.replay(journal, user, chunk(USER, "another"), wrong).text, "")
        self.assertEqual(self.replay(journal, user, {"sessionUpdate": "tool_call", "toolCallId": "t"},
                                     chunk(USER, "another"), wrong).text, "")
        journal.turn["steers"].append({"prompt_preview": "steer"})
        self.assertEqual(self.replay(journal, user, wrong).text, "")
        journal.turn["steers"].clear()
        journal.turn["_input"]["session_id"] = "unrelated"
        self.assertEqual(self.replay(journal, user, wrong).text, "")
        journal = self.journal("target", "target")
        self.assertEqual(self.replay(journal, user, wrong, chunk(USER, "another"), wrong, user, wrong).text, "")

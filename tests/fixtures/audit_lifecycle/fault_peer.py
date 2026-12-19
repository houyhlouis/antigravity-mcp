"""Synthetic fault injection around the recorded offline CLI fixtures.

These faults exercise bridge recovery. They make no claim about a live CLI.
"""
import os
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
import fake_agy
import fake_agy_headless

FAULT = os.environ.get("FAKE_AGY_AUDIT_FAULT")


def hold_until_released(path):
    # The test owns the lock. Its exit releases us even on assertion failure.
    with open(path, "r+b") as guard:
        if sys.platform == "win32":
            import msvcrt
            msvcrt.locking(guard.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl
            fcntl.flock(guard, fcntl.LOCK_EX)


class FaultPeer(fake_agy.Fake):
    prompts = 0

    def handle(self, msg):
        if msg.get("method") == "session/close":
            close = os.environ.get("FAKE_AGY_AUDIT_CLOSE")
            if close == "timeout":
                return  # Discard the request but continue draining stdin until EOF.
            if close == "refuse":
                return self.error(msg["id"], -32602, "Synthetic close rejection")
            if close == "disconnect":
                os._exit(17)
        super().handle(msg)

    def session(self):
        value = super().session()
        if FAULT == "independent_stdio":
            # Spawn after initialize so any Windows job has already been assigned.
            guard = Path(os.environ["FAKE_AGY_AUDIT_GUARD"])
            child = subprocess.Popen([sys.executable, "-B", __file__, "hold", str(guard)],
                                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            guard.with_suffix(".pid").write_text(str(child.pid), encoding="ascii")
        elif FAULT in ("modes", "models", "configOptions"):
            value[FAULT] = None
        elif FAULT == "bad_session":
            value.update(modes={"availableModes": [None, {}, {"id": "plan"}], "currentModeId": []},
                         models={"availableModels": None, "currentModelId": {}}, _meta=None)
        return value

    def options(self):
        if FAULT == "bad_session":
            return [None, {}, {"id": []}, {"id": "model", "options": [None, {"options": None}]}]
        return super().options()

    def update(self, update_type, **data):
        if FAULT == "mixed_usage" and update_type == "usage_update":
            data["used"] = float("inf")
        super().update(update_type, **data)

    def run_turn(self, turn, prompt):
        self.prompts += 1
        if FAULT == "lose_second" and self.prompts == 2:
            # The stock peer has recorded the user input. Drop contact before any answer.
            os._exit(17)
        super().run_turn(turn, prompt)

    def reply(self, rid, value):
        if FAULT == "bad_session" and "agentInfo" in value:
            value["agentInfo"] = None
            value["agentCapabilities"].update(promptCapabilities=None, sessionCapabilities=None,
                                              session_capabilities={"close": "invalid"})
        if self.prompts == 1 and "stopReason" in value:
            if FAULT == "null_usage":
                value["usage"] = None
            elif FAULT == "bad_usage":
                value["usage"] = "invalid"
            elif FAULT == "mixed_usage":
                value["usage"] = {"inputTokens": 2, "outputTokens": -1, "bad": [1], "bool": True,
                                  "overflow": float("inf")}
            elif FAULT == "bad_result":
                value = []
            elif FAULT == "missing_reason":
                del value["stopReason"]
            elif FAULT == "bad_reason":
                value["stopReason"] = {}
            elif FAULT == "unknown_reason":
                value["stopReason"] = "future_stop"
            elif FAULT == "local_reason":
                value["stopReason"] = "broker_stopped"
            elif FAULT == "duplicate":
                super().reply(rid, value)
                value = {"stopReason": "refusal"}
        if FAULT == "lose_second" and "agentInfo" in value:
            value["agentInfo"]["version"] = os.environ["FAKE_AGY_VERSION"]
        super().reply(rid, value)


if __name__ == "__main__":
    if sys.argv[1:2] == ["hold"]:
        hold_until_released(sys.argv[2])
        raise SystemExit(0)
    fake_agy.Fake = FaultPeer
    if FAULT in ("bad_usage", "lose_second"):
        emit = fake_agy_headless._emit

        def inject(record):
            if FAULT == "bad_usage" and record.get("event") == "result":
                record["result"]["usage"] = "invalid"
            emit(record)
            if FAULT == "lose_second" and record.get("event") == "init" and "--conversation" in sys.argv:
                os._exit(17)

        fake_agy_headless._emit = inject
    raise SystemExit(fake_agy.main())

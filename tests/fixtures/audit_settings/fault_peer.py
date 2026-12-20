"""Synthetic ACP offers and faults. These are not captured Google CLI profiles."""
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
import fake_agy


PROFILE = os.getenv("FAKE_SETTINGS_PROFILE")


class SettingsPeer(fake_agy.Fake):
    def session(self):
        result = super().session()
        if PROFILE in ("mode_only", "config_only"):
            result.pop("models")
        if PROFILE in ("model_only", "config_only"):
            result.pop("modes")
        return result

    def options(self):
        if PROFILE in ("mode_only", "model_only"):
            return []
        options = super().options()
        for option in options:
            if PROFILE == "dynamic" and option["id"] == "thought_level" and self.model == "other":
                option["options"] = [{"value": k, "name": k} for k in ("low", "max")]
            if PROFILE == "config_only":
                option["id"] = "select-" + option["category"]
                option["options"] = [{"group": "group", "name": "Group", "options": option["options"]}]
        return options

    def handle(self, msg):
        method = msg.get("method")
        params = msg.get("params", {})
        if method == "session/set_config_option":
            rid = msg["id"]
            key, value = params["configId"], params["value"]
            if PROFILE == "config_only":
                field = next(o["category"] for o in self.options() if o["id"] == key)
                setattr(self, "effort" if field == "thought_level" else field, value)
                return self.reply(rid, {"configOptions": self.options()})
            if key == "model":
                if PROFILE == "reject":
                    return self.error(rid, -32602, "Synthetic model rejection")
                if PROFILE == "dynamic":
                    self.effort = "low"
                if PROFILE in ("disconnect", "silent", "malformed", "missing_ack", "different"):
                    self.model = value
                    if PROFILE == "disconnect":
                        os._exit(17)
                    if PROFILE == "silent":
                        return
                    if PROFILE == "different":
                        self.model = "gemini-3.8-flash"
                        return self.reply(rid, {"configOptions": self.options()})
                    return self.reply(rid, [] if PROFILE == "malformed" else {})
        super().handle(msg)


if __name__ == "__main__":
    fake_agy.Fake = SettingsPeer
    raise SystemExit(fake_agy.main())

"""Check one ACP settings sequence and checkpoint its per-field outcome."""
import asyncio
from functools import partial

from . import lifecycle as life
from .errors import BridgeError
from .events import options
from .prompts import check_stored_settings, current_setting, option_field, option_values, setting_request
from .security import redact

FIELDS = ("mode", "model", "effort")


def affected(field):
    # A different model can select a different effort without another request.
    return ("model", "effort") if field == "model" else (field,)


def forget_values(task, fields):
    if "mode" in fields:
        task["mode_confirmation_required"] = True
    for field in fields:
        task[field] = None
    for option in task["config_options"]:
        if option_field(option) in fields:
            option.pop("currentValue", None)


def check_dispatch(task, args, receipt):
    if not receipt:
        return
    for field in FIELDS:
        if field in args or field == "mode":
            expected = args.get(field, receipt["observed"][field])
            if not current_setting(task, field, expected):
                if field == "mode":
                    task["mode_confirmation_required"] = True
                latest = SettingsChange.observation(task, receipt["acknowledged"], field)
                raise BridgeError("invalid_response", "Settings changed before prompt dispatch.",
                                  settings_receipt=latest, next_steps=["Inspect agy_capabilities before continuing."])


class SettingsChange:
    def __init__(self, session, key):
        self.session = session
        self.task = session.task
        self.key = key
        self.original_mode = self.task["mode"]
        self.acknowledged = []
        self.expected = {}
        self.conflict = None

    @staticmethod
    def observation(task, acknowledged, field=None, *, pending=False):
        missing = affected(field) if pending else ()
        observed = {k: None if k in missing else task[k] for k in FIELDS}
        return redact({"acknowledged": list(acknowledged), "observed": observed,
                       "unknown": [k for k in FIELDS if observed[k] is None], "failed_field": field})

    def receipt(self, field=None, *, pending=False):
        result = self.observation(self.task, self.acknowledged, field, pending=pending)
        if self.conflict:
            result["conflicting_observation"] = redact(self.conflict)
        return result

    def observe(self):
        # A later reply or notification can contradict an earlier successful
        # request. Remember even a transient mismatch until this call ends.
        for field, expected in self.expected.items():
            if not current_setting(self.task, field, expected):
                self.conflict = self.conflict or {field: self.task[field]}
                if field == "mode":
                    self.task["mode_confirmation_required"] = True
                break

    def checkpoint(self, pending=None):
        """Preserve completed changes even if the broker exits awaiting the next reply."""
        t, store = self.task, self.session.store
        if pending:
            t["_pending_setting"] = pending
        else:
            t.pop("_pending_setting", None)
        with store.atomic():
            self.session.journal.save()
            if self.key:
                ids = {"task_id": t["task_id"]}
                if not t["turn_id"]:
                    ids["project_id"] = t["project_id"]
                receipt = self.receipt(pending, pending=bool(pending))
                store.finish(self.key, "uncertain", {"ids": ids, "settings_receipt": receipt})

    def accept(self, field, value, params, reply):
        """Project at the response frame, before later config_option_update frames."""
        t, journal = self.task, self.session.journal
        changed_model = field == "model" and not current_setting(t, field, value)
        if changed_model:
            forget_values(t, ("effort",))
        has_options = isinstance(reply.get("configOptions"), list)
        if has_options:
            options(t, reply["configOptions"])
        if "configId" in params:
            # Unlike the empty legacy acknowledgements, a select response
            # carries the updated selection and dependent options.
            selected = next((o for o in t["config_options"] if o["id"] == params["configId"]
                             and option_field(o) == field), {})
            if not has_options or not isinstance(selected.get("currentValue"), str):
                raise BridgeError("invalid_response", "The peer did not confirm the selected setting.", uncertain=True)
            if selected["currentValue"] != value:
                raise BridgeError("invalid_response", "The peer reported a different selection.")
        else:
            for option in t["config_options"]:
                if (has_options and option_field(option) == field and "currentValue" in option
                        and not current_setting(t, field, value)):
                    raise BridgeError("invalid_response", "The peer reported a different selection.")
                if option_field(option) == field and value in option_values(option):
                    option["currentValue"] = value
        t[field] = value
        if field == "mode":
            t.pop("mode_confirmation_required", None)
        self.acknowledged.append(field)
        self.expected[field] = value
        self.observe()
        journal.touch()
        journal.emit("mode" if field == "mode" else "config", {field: value}, "system")
        self.checkpoint()

    async def apply(self, args, *, restore):
        t = self.task
        wanted = {k: args[k] for k in FIELDS if args.get(k) is not None}
        changes = {k: v for k, v in wanted.items() if not restore or not current_setting(t, k, v)}
        check_stored_settings(t, changes)
        if "mode" not in changes:
            self.expected["mode"] = t["mode"]
        for field, value in wanted.items():
            if restore and current_setting(t, field, value):
                self.expected[field] = value
                continue
            try:
                # Resolve again because a previous reply may replace the options.
                method, params = setting_request(t, field, value)
                self.checkpoint(field)
                await self.session.peer.request(method, params, on_result=partial(self.accept, field, value, params))
                self.observe()
                if self.conflict:
                    raise BridgeError("invalid_response", "Antigravity reported conflicting settings.")
            except (BridgeError, asyncio.CancelledError) as exc:
                cancelled = isinstance(exc, asyncio.CancelledError)
                if not cancelled and exc.extra.get("invalid_result"):
                    exc.uncertain = True
                if (cancelled or exc.uncertain) and field not in self.acknowledged:
                    forget_values(t, affected(field))
                    if cancelled or t["task_id"] not in self.session.service.sessions:
                        life.lost(t, self.session.journal.turn, uncertain=True)
                if "mode" not in self.acknowledged and t["mode"] != self.original_mode:
                    t["mode_confirmation_required"] = True
                self.observe()
                t.pop("_pending_setting", None)
                self.session.journal.save()
                if not cancelled:
                    failed_field = next(iter(self.conflict)) if self.conflict else field
                    exc.extra["settings_receipt"] = self.receipt(failed_field)
                    exc.next_steps.append("Inspect agy_get and agy_capabilities before issuing another change.")
                raise
        return self.receipt() if self.acknowledged else None

"""Attribute ACP load chunks without keeping a second copy of the user's input."""
import hashlib
import json
from dataclasses import dataclass


class Input:
    """Hash continuous UTF-8 text and the ordered, typed attachments separately."""

    def __init__(self):
        self.text = hashlib.sha256()
        self.attachments = hashlib.sha256()
        self.attached = False
        self.valid = True
        self.ids = {}
        self.conflict = False

    def add(self, block):
        kind = block.get("type") if isinstance(block, dict) else None
        if kind == "text" and isinstance(block.get("text"), str) and not self.attached:
            self.text.update(block["text"].encode())
        elif kind in ("image", "resource"):
            self.attached = True
            data = json.dumps(block, sort_keys=True, separators=(",", ":")).encode()
            self.attachments.update(hashlib.sha256(data).digest())
        else:
            self.valid = False

    def digest(self):
        if self.valid:
            return hashlib.sha256(self.text.digest() + self.attachments.digest()).hexdigest()

    def conflicts(self, ids):
        return any(key in self.ids and self.ids[key] != value for key, value in ids.items())


def provenance(session_id, content):
    message = Input()
    if isinstance(content, str):
        message.add({"type": "text", "text": content})
    else:
        for block in content:
            message.add(block)
    return {"session_id": session_id, "digest": message.digest()}


def identifiers(update):
    """Retain only fingerprints of optional native IDs, never their payloads."""
    return {key: hashlib.sha256(value.encode()).hexdigest() for key in ("messageId", "turnId")
            if isinstance(value := update.get(key), str) and value}


def remember_ids(saved, ids):
    if ids:
        known = saved.setdefault("ids", {})
        if any(known.setdefault(k, v) != v for k, v in ids.items()):
            saved["conflict"] = True


@dataclass(frozen=True)
class Message:
    digest: str | None
    ids: dict
    conflict: bool

    def matches(self, expected):
        return self.digest and self.digest == expected.get("digest") and all(
            self.ids.get(key) == value for key, value in expected.get("ids", {}).items())


@dataclass(frozen=True)
class Evidence:
    reason: str
    text: str = ""
    native_ordinal: int | None = None


class Replay:
    """Keep user fingerprints and the candidate answer, never the whole transcript."""

    def __init__(self):
        self.users = []
        self.positions = {}
        self.current = None
        self.reading_input = False
        self.answer = []
        self.pending = []
        self.candidate = None

    def note_ids(self, ids):
        # Repeated chunks of one message share its position. Zero records
        # identities also seen at another position, even on conflicting chunks.
        position = len(self.users) + 1
        for pair in ids.items():
            if self.positions.setdefault(pair, position) != position:
                self.positions[pair] = 0

    def end_message(self, target):
        # A turn ID can first appear on an assistant chunk. Wait for the next
        # user boundary (or the end of the load) before deciding ownership.
        if self.current is None:
            return
        observed = Message(self.current.digest(), self.current.ids, self.current.conflict)
        self.users.append(observed)
        if target and observed.matches(target):
            self.candidate = len(self.users)
            self.answer = self.pending
        self.pending = []
        self.current = None

    def update(self, update, target):
        kind = update.get("sessionUpdate")
        if kind == "user_message_chunk":
            ids = identifiers(update)
            new = not self.reading_input or self.current.conflicts(ids)
            if new:
                self.end_message(target)
                self.current = Input()
                self.reading_input = True
            self.note_ids(ids)
            self.current.ids.update(ids)
            self.current.add(update.get("content"))
            return new
        if self.current and kind in ("agent_message_chunk", "agent_thought_chunk", "tool_call", "tool_call_update", "plan"):
            self.reading_input = False
            # Assistant messages have separate message IDs, but a turn ID
            # must be consistent across every chunk that supplies one.
            turn_id = identifiers(update).get("turnId")
            if turn_id:
                self.note_ids({"turnId": turn_id})
                if self.current.ids.setdefault("turnId", turn_id) != turn_id:
                    self.current.conflict = True
            if kind == "agent_message_chunk" and target and self.current.digest() == target.get("digest"):
                self.pending.append(chunk_text(update))
        return False

    def earlier_ids_agree(self, previous):
        # A trusted target ID can survive a truncated prefix. Any predecessor
        # IDs that *are* present must still be distinct, ordered and earlier.
        last = 0
        for saved in previous:
            ids = saved.get("ids", {})
            locations = {self.positions[pair] for pair in ids.items() if pair in self.positions}
            if not locations:
                continue
            if len(locations) != 1:
                return False
            position = locations.pop()
            if not last < position < self.candidate:
                return False
            seen = self.users[position - 1]
            if (seen.conflict or (saved.get("digest") and seen.digest != saved["digest"])
                    or any(seen.ids.get(k, v) != v for k, v in ids.items())):
                return False
            last = position
        return True

    def evidence(self, session_id, turn, earlier):
        if not turn or turn["status"] != "unknown":
            return Evidence("No interrupted turn needs recovery.")
        target = turn.get("_input", {})
        if not session_id or not target.get("digest") or target.get("session_id") != session_id:
            return Evidence("No verified input for this turn and conversation.")
        if turn["steers"]:
            return Evidence("Steering inputs cannot be separated reliably in this replay.")
        self.end_message(target)
        if self.candidate is None:
            return Evidence("The replay does not contain this input with its recorded identity.")
        candidate = self.users[self.candidate - 1]
        if candidate.conflict or target.get("conflict"):
            return Evidence("The replay contains conflicting turn IDs.")
        previous = list(earlier)
        if any(self.positions[pair] != self.candidate for pair in candidate.ids.items()):
            return Evidence("The native message or turn ID appears more than once in the replay.")
        if not self.earlier_ids_agree(previous):
            return Evidence("Earlier native IDs conflict with the replay order or this input.")
        if target.get("ids"):
            reason = "Matched the native message ID or turn ID and the full input in this conversation."
        else:
            if len(previous) + 1 != int(turn["turn_id"][5:]):
                return Evidence("Earlier local inputs are missing or cannot be verified.")
            # A digest alone cannot stand in for an earlier known message ID.
            remaining = iter(self.users[:self.candidate - 1])
            for saved in previous:
                if not any(not item.conflict and item.matches(saved) for item in remaining):
                    return Evidence("Earlier inputs and their native IDs could not be verified in order.")
            count = 1 + sum(item["digest"] == target["digest"] for item in previous)
            if sum(item.digest == target["digest"] for item in self.users) != count:
                return Evidence("The replay is incomplete or does not uniquely identify this input in turn order.")
            if count > 1 and self.candidate != len(previous) + 1:
                return Evidence("Additional native turns obscure the ordinal of this repeated input.")
            reason = "Matched the full input and its occurrence in conversation order."
        text = "".join(self.answer)
        if not text:
            return Evidence("No assistant text followed the matched input.")
        if not text.startswith(turn["final_message"]):
            return Evidence("The replay would shorten or replace previously observed text.")
        return Evidence(reason, text, self.candidate)


def chunk_text(update):
    content = update.get("content")
    if isinstance(content, dict) and content.get("type") == "text" and isinstance(content.get("text"), str):
        return content["text"]
    return ""

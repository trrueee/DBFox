"""Durable direct-message and scheduled-run dispatch into existing DBFox sessions."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from dataclasses import asdict, dataclass
from pathlib import Path
import re
import secrets
import time
from typing import Callable, Protocol

from .cards import ACTIONS, WorkResult, card


_ID = re.compile(r"[A-Za-z0-9_-]{1,160}")


def safe_id(value: object) -> bool:
    return isinstance(value, str) and _ID.fullmatch(value) is not None


@dataclass(frozen=True)
class Binding:
    tenant: str
    sender: str
    chat: str
    session: str

    def __post_init__(self) -> None:
        if not all(safe_id(v) for v in asdict(self).values()):
            raise ValueError("invalid office binding")

    @property
    def address(self) -> tuple[str, str, str]:
        return self.tenant, self.sender, self.chat


class Agent(Protocol):
    def submit(self, session: str, text: str, key: str) -> str: ...
    def outcome(self, session: str, run: str) -> tuple[str, str]: ...
    def result(self, session: str, run: str) -> WorkResult: ...
    def submit_followup(self, session: str, text: str, key: str, result: WorkResult) -> str: ...


class Delivery(Protocol):
    def send(self, chat: str, reply_to: str | None, text: str, key: str) -> None: ...
    def send_card(self, chat: str, reply_to: str | None, body: dict, key: str) -> str: ...


def key_for(*parts: object) -> str:
    return hashlib.sha256(json.dumps(parts, separators=(",", ":")).encode()).hexdigest()


class Bridge:
    def __init__(
        self, path: Path, bindings: list[Binding], agent: Agent, delivery: Delivery,
        *, clock: Callable[[], float] = time.time, result_cards: bool = False,
    ) -> None:
        self.bindings = {b.address: b for b in bindings}
        if len(self.bindings) != len(bindings) or len({b.session for b in bindings}) != len(bindings):
            raise ValueError("each office binding needs a dedicated DBFox session")
        self.agent, self.delivery, self.clock = agent, delivery, clock
        self.result_cards = result_cards
        # SQLite contains inbound user text until dispatched. Never resolve this path from an event.
        path.touch(mode=0o600, exist_ok=True)
        self.db = sqlite3.connect(path, timeout=10)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS inbox(
                key TEXT PRIMARY KEY, binding TEXT NOT NULL, reply TEXT, body TEXT NOT NULL,
                run TEXT, state TEXT NOT NULL DEFAULT 'pending',
                due REAL NOT NULL, sent_after REAL, failures INT NOT NULL DEFAULT 0, schedule_key TEXT
            );
            CREATE INDEX IF NOT EXISTS inbox_pending ON inbox(state,due);
            CREATE TABLE IF NOT EXISTS result_card(
                source_key TEXT PRIMARY KEY, ticket TEXT UNIQUE NOT NULL, card_message TEXT,
                revision TEXT NOT NULL, expires REAL NOT NULL, consumed INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS card_followup(
                key TEXT PRIMARY KEY, source_key TEXT NOT NULL, operation TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS schedule(
                key TEXT PRIMARY KEY, binding TEXT NOT NULL, body TEXT NOT NULL,
                next REAL NOT NULL, period INT NOT NULL
            );
        """)

    @staticmethod
    def snapshot(binding: Binding) -> str:
        return json.dumps(asdict(binding), sort_keys=True)

    def ingest(self, event: dict) -> bool:
        """Only pass events from the authenticated SDK dispatcher here."""
        try:
            h, e = event["header"], event["event"]
            m, s = e["message"], e["sender"]
            if (h["event_type"] != "im.message.receive_v1" or m["chat_type"] != "p2p"
                or m["message_type"] != "text" or s["sender_type"] != "user"):
                return False
            address = h["tenant_key"], s["sender_id"]["open_id"], m["chat_id"]
            if not all(safe_id(v) for v in (*address, m["message_id"])):
                return False
            binding = self.bindings.get(address)
            body = json.loads(m["content"])["text"]
            if not binding or not isinstance(body, str) or not 0 < len(body.strip()) <= 20_000:
                return False
        except (KeyError, ValueError, TypeError):
            return False
        if body.startswith("/dbfox "):
            parent = m.get("parent_id")
            op = body.strip().removeprefix("/dbfox ")
            if not self.result_cards or not safe_id(parent) or op not in ACTIONS:
                return False
            return self._accept_card_action(scope=binding, message=parent, op=op, ticket=None)
        with self.db:
            row = self.db.execute(
                "INSERT OR IGNORE INTO inbox(key,binding,reply,body,due) VALUES(?,?,?,?,?)",
                (key_for("feishu", address[0], m["message_id"]), self.snapshot(binding),
                 m["message_id"], body.strip(), self.clock()),
            )
            return row.rowcount == 1

    def ingest_card_action(self, event: dict) -> bool:
        """Accept a one-time, fixed action only from the recipient of our current card."""
        if not self.result_cards:
            return False
        try:
            h, e = event["header"], event["event"]
            ctx, user, action = e["context"], e["operator"], e["action"]
            address = h["tenant_key"], user["open_id"], ctx["open_chat_id"]
            value, message = action["value"], ctx["open_message_id"]
            ticket, op = value["dbfox_ticket"], value["operation"]
            if (h["event_type"] != "card.action.trigger" or action["tag"] != "button"
                    or user["tenant_key"] != address[0]
                    or not all(safe_id(v) for v in (*address, message, ticket, op))
                    or op not in ACTIONS):
                return False
            scope = self.bindings.get(address)
            if not scope:
                return False
        except (KeyError, TypeError):
            return False

        return self._accept_card_action(scope=scope, message=message, op=op, ticket=ticket)

    def _accept_card_action(self, *, scope: Binding, message: str, op: str, ticket: str | None) -> bool:
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            match = self.db.execute(
                "SELECT c.source_key FROM result_card c JOIN inbox i ON i.key=c.source_key "
                "WHERE (? IS NULL OR c.ticket=?) AND c.card_message=? AND c.expires>? AND c.consumed=0 "
                "AND i.binding=? AND i.state='sent'",
                (ticket, ticket, message, self.clock(), self.snapshot(scope)),
            ).fetchone()
            if not match:
                return False
            source_key = match["source_key"]
            key = key_for("card-followup", source_key)
            self.db.execute("UPDATE result_card SET consumed=1 WHERE source_key=?", (source_key,))
            self.db.execute("INSERT INTO inbox(key,binding,reply,body,due) VALUES(?,?,?,?,?)",
                            (key, self.snapshot(scope), message, ACTIONS[op][1], self.clock()))
            self.db.execute("INSERT INTO card_followup VALUES(?,?,?)", (key, source_key, op))
            return True

    def _submit(self, row: sqlite3.Row, binding: Binding) -> str | None:
        followup = self.db.execute(
            "SELECT i.run,c.revision,c.expires FROM card_followup f "
            "JOIN result_card c ON c.source_key=f.source_key JOIN inbox i ON i.key=f.source_key "
            "WHERE f.key=?", (row["key"],),
        ).fetchone()
        key = "feishu:" + row["key"]
        if not followup:
            return self.agent.submit(binding.session, row["body"], key)
        if not self.result_cards or followup["expires"] <= self.clock():
            return None
        result = self.agent.result(binding.session, followup["run"])
        if result.state != "completed" or result.revision != followup["revision"]:
            return None
        return self.agent.submit_followup(binding.session, row["body"], key, result)

    def _send_card(self, row: sqlite3.Row, binding: Binding, result: WorkResult, now: float) -> None:
        with self.db:
            self.db.execute(
                "INSERT OR IGNORE INTO result_card(source_key,ticket,revision,expires) VALUES(?,?,?,?)",
                (row["key"], secrets.token_hex(24), result.revision, now + 1800),
            )
        ticket = self.db.execute("SELECT * FROM result_card WHERE source_key=?", (row["key"],)).fetchone()
        if ticket["revision"] != result.revision:
            self._finish(row, "uncertain")
            return
        message = self.delivery.send_card(
            binding.chat, row["reply"], card(result, ticket["ticket"], True), row["key"][:32])
        if not safe_id(message):
            raise RuntimeError("missing confirmation for result card")
        with self.db:
            self.db.execute("UPDATE result_card SET card_message=? WHERE source_key=?",
                            (message, row["key"]))
            self.db.execute("UPDATE inbox SET state='sent',body='' WHERE key=?", (row["key"],))

    def schedule(self, name: str, binding: Binding, text: str, first: float, period: int) -> None:
        # This is a local operator configuration operation, never an Agent or Feishu tool.
        if (not safe_id(name) or self.bindings.get(binding.address) != binding or
            not 0 < len(text.strip()) <= 20_000 or type(period) is not int or period < 60):
            raise ValueError("invalid office schedule")
        with self.db:
            self.db.execute("INSERT INTO schedule VALUES(?,?,?,?,?)",
                            (name, self.snapshot(binding), text.strip(), first, period))

    def remove_schedule(self, name: str) -> None:
        with self.db:
            self.db.execute("DELETE FROM schedule WHERE key=?", (name,))
            self.db.execute("UPDATE inbox SET state='revoked',body='' WHERE schedule_key=? "
                            "AND state IN ('pending','running','sending')", (name,))

    def _enqueue_schedules(self, now: float) -> None:
        for row in self.db.execute("SELECT * FROM schedule WHERE next<=? LIMIT 20", (now,)).fetchall():
            slot = row["next"] + int((now - row["next"]) // row["period"]) * row["period"]
            self.db.execute("INSERT OR IGNORE INTO inbox(key,binding,body,due,schedule_key) VALUES(?,?,?,?,?)",
                            (key_for("schedule", row["key"], slot), row["binding"], row["body"], now, row["key"]))
            self.db.execute("UPDATE schedule SET next=? WHERE key=?", (slot + row["period"], row["key"]))

    def tick(self) -> int:
        """Single worker per database. Retry admission with the original DBFox idempotency key."""
        now = self.clock()
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            self._enqueue_schedules(now)
        ready = self.db.execute("SELECT * FROM inbox WHERE state IN ('pending','running','sending') "
                                "AND due<=? ORDER BY due,key LIMIT 20", (now,)).fetchall()
        for row in ready:
            self._step(row, now)
        return len(ready)

    def _finish(self, row: sqlite3.Row, state: str) -> None:
        with self.db:
            self.db.execute("UPDATE inbox SET state=?,body='' WHERE key=?", (state, row["key"]))

    def _step(self, row: sqlite3.Row, now: float) -> None:
        binding = Binding(**json.loads(row["binding"]))
        key = row["key"]
        if self.bindings.get(binding.address) != binding:
            self._finish(row, "revoked")
            return
        try:
            run = row["run"]
            if not run:
                run = self._submit(row, binding)
                if not run:
                    self._finish(row, "stale")
                    return
                with self.db:
                    self.db.execute("UPDATE inbox SET run=?,state='running',body='',due=?,failures=0 WHERE key=?",
                                    (run, now + 2, key))
                return
            result = self.agent.result(binding.session, run) if self.result_cards else None
            status, answer = ((result.state, result.answer) if result is not None
                              else self.agent.outcome(binding.session, run))
            if status == "completed" and answer:
                # Feishu deduplication is time-limited. Never retry ambiguous sends past our short window.
                if row["sent_after"] is not None and now - row["sent_after"] > 600:
                    self._finish(row, "uncertain")
                    return
                with self.db:
                    self.db.execute("UPDATE inbox SET state='sending',sent_after=COALESCE(sent_after,?) WHERE key=?",
                                    (now, key))
                if result is not None:
                    self._send_card(row, binding, result, now)
                else:
                    self.delivery.send(binding.chat, row["reply"], answer[:3600], key[:32])
                    self._finish(row, "sent")
            elif status in {"cancelled", "failed", "completed", "missing"}:
                self._finish(row, status)
            else:
                # Approvals and questions stay in the desktop conversation, never in Feishu.
                with self.db:
                    self.db.execute("UPDATE inbox SET due=? WHERE key=?", (now + 10, key))
        except Exception:
            # Don't persist remote error bodies, model output or credentials.
            failures = row["failures"] + 1
            if failures >= 8:
                self._finish(row, "uncertain" if row["run"] else "needs_review")
            else:
                with self.db:
                    self.db.execute("UPDATE inbox SET failures=?,due=? WHERE key=?",
                                    (failures, now + min(60, 2 ** failures), key))

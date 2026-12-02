"""Read the local Antigravity conversation SQLite format in one snapshot per file."""
from collections import defaultdict
from contextlib import closing
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
from urllib.parse import unquote, urlsplit
from uuid import UUID


USER = 14
ASSISTANT = 15
COMPLETE = 3
TOP_LEVEL = 4
OTHER_STEP_TYPES = {17, 23, 101, 132}


def varint(data, offset):
    value = 0
    for shift in range(0, 70, 7):
        if offset >= len(data):
            raise ValueError("Truncated protobuf integer")
        byte = data[offset]
        offset += 1
        if shift == 63 and byte > 1:
            break
        value |= (byte & 127) << shift
        if byte < 128:
            return value, offset
    raise ValueError("Invalid protobuf integer")


def fields(data):
    if not isinstance(data, bytes):
        raise ValueError("Missing Antigravity protobuf payload")
    result = defaultdict(list)
    offset = 0
    while offset < len(data):
        key, offset = varint(data, offset)
        number, wire = divmod(key, 8)
        if not number:
            raise ValueError("Invalid protobuf field")
        if wire == 0:
            value, offset = varint(data, offset)
        elif wire in (1, 2, 5):
            size, offset = varint(data, offset) if wire == 2 else (8 if wire == 1 else 4, offset)
            end = offset + size
            if end > len(data):
                raise ValueError("Truncated protobuf field")
            value, offset = data[offset:end], end
        else:
            raise ValueError("Unsupported protobuf wire type")
        result[number].append(value)
    return result


def first(values, field, default=None):
    return values.get(field, (default,))[0]


def utf8(value):
    if not isinstance(value, bytes):
        raise ValueError("Expected Antigravity text field")
    return value.decode("utf-8")


def location(blob):
    metadata = fields(blob)
    workspace = fields(first(metadata, 1, b""))
    uri = utf8(first(metadata, 7) or first(workspace, 1, b""))
    parts = urlsplit(uri)
    if parts.scheme != "file":
        return ""
    path = unquote(parts.path)
    if parts.netloc and parts.netloc != "localhost":
        return "//" + parts.netloc + path
    return path[1:] if len(path) > 2 and path[0] == "/" and path[2] == ":" else path


def timestamp(metadata, number):
    value = fields(first(metadata, number))
    seconds, nanos = first(value, 1), first(value, 2, 0)
    if not isinstance(seconds, int) or not isinstance(nanos, int) or not 0 <= nanos < 10**9:
        raise ValueError("Invalid Antigravity timestamp")
    return datetime.fromtimestamp(seconds, timezone.utc) + timedelta(microseconds=nanos // 1000)


def read_thread(path, collector):
    """Return metadata, redacted visible messages and a fingerprint for evidence replay."""
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as conn:
        conn.execute("PRAGMA query_only=ON")
        conn.execute("BEGIN")
        identities = conn.execute(
            "SELECT trajectory_id, cascade_id, trajectory_type FROM trajectory_meta").fetchall()
        if len(identities) != 1:
            raise ValueError("Expected exactly one Antigravity trajectory")
        _, cascade_id, trajectory_type = identities[0]
        if trajectory_type != TOP_LEVEL or conn.execute("SELECT 1 FROM parent_references LIMIT 1").fetchone():
            return None
        conversation_id = str(UUID(cascade_id))
        thread_id = "agy:" + conversation_id
        metadata = conn.execute("SELECT data FROM trajectory_metadata_blob WHERE id='main'").fetchone()
        if metadata is None:
            raise ValueError("Missing Antigravity trajectory metadata")
        cwd = location(metadata[0])
        fingerprint = sha256(json.dumps(identities).encode())
        fingerprint.update(metadata[0])
        events = []
        turn_id = None
        title = ""
        for idx, kind, status, step_format, raw_meta, raw_payload in conn.execute(
                "SELECT idx, step_type, status, step_format, metadata, "
                "CASE WHEN step_type IN (14, 15) THEN step_payload END FROM steps ORDER BY idx"):
            if kind not in (USER, ASSISTANT):
                if kind not in OTHER_STEP_TYPES:
                    raise ValueError(f"Unsupported Antigravity step type {kind}")
                continue
            if kind == USER:
                turn_id = f"{thread_id}:{idx}"
            if status != COMPLETE:
                continue
            if step_format != 0:
                raise ValueError(f"Unsupported Antigravity message format {step_format}")
            fingerprint.update(json.dumps([idx, kind, status, step_format]).encode())
            fingerprint.update(sha256(raw_meta or b"").digest())
            fingerprint.update(sha256(raw_payload or b"").digest())
            payload = fields(raw_payload)
            if first(payload, 1) != kind:
                raise ValueError("Antigravity message type disagrees with its step")
            if kind == USER:
                user = fields(first(payload, 19))
                user_text = first(user, 2)
                if user_text is None:
                    user_text = b"\n".join(first(fields(chunk), 1, b"") for chunk in user.get(3, []))
                role, phase, text = "user", "user", collector.real_user_text(utf8(user_text))
                time_field = 1
            else:
                answer = fields(first(payload, 20))
                if answer.get(7):
                    continue  # A model step that issues tool calls can contain commentary or reasoning.
                role, phase, text = "assistant", "final", utf8(first(answer, 1, b""))
                time_field = 8
            if not text.strip():
                continue
            text = collector.redact(text.strip())
            meta = fields(raw_meta)
            stamp = timestamp(meta, time_field)
            if role == "user" and not title:
                title = " ".join(text.split())[:90]
            source_item_id = f"{thread_id}:{idx}"
            event = collector.event(thread_id, {"timestamp": collector.iso(stamp)},
                                    {"id": source_item_id}, role, phase,
                                    text, turn_id, idx)
            event.pop("_native_id")
            event.update(source_kind="antigravity_sqlite", source_item_id=source_item_id,
                         source_ordinal=idx, time_basis="step_completed" if time_field == 8 else "step_created")
            events.append(event)
    title = f"Antigravity · {title or conversation_id}"
    return {"id": thread_id, "cwd": cwd, "title": title}, events, fingerprint.hexdigest()

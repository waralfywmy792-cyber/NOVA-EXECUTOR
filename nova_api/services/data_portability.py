"""Export and import a user's own workspace data as JSON.

Exports never include passwords, tokens, or vault secret values. Import is
bounded and only restores memories and preferences, skipping duplicates.
"""
import hashlib
import json
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from nova_api.models import ChatMessage, Conversation, MemoryEntry, Notification, Task, User
from nova_api.services import preferences as prefs
from nova_api.services.notifications import KINDS as NOTIFICATION_KINDS

EXPORT_VERSION = 1
MAX_IMPORT_MEMORIES = 200
MAX_IMPORT_CONVERSATIONS = 100
MAX_IMPORT_MESSAGES = 500
MAX_IMPORT_NOTIFICATIONS = 200
EXPORT_SECTIONS = ("memories", "tasks", "conversations", "notifications",
                   "preferences")

def export_checksum(data: dict) -> str:
    """SHA-256 over the export content (not its timestamp/checksum), so
    a hand-edited or truncated file is detectable before import."""
    payload = {key: value for key, value in data.items()
               if key not in ("exported_at", "checksum", "import_options")}
    canonical = json.dumps(payload, sort_keys=True, ensure_ascii=False,
                           separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

def export_workspace(db: Session, user: User,
                     sections: list[str] | None = None,
                     task_limit: int = 200,
                     conversation_limit: int = 100,
                     notification_limit: int = 200,
                     message_limit: int = 500) -> dict:
    """Export the caller's workspace; sections/limits are bounded and
    truncation is reported instead of silently dropping data."""
    wanted = list(EXPORT_SECTIONS) if sections is None else sections
    unknown = [name for name in wanted if name not in EXPORT_SECTIONS]
    if unknown:
        raise ImportError_(
            f"unknown export section(s): {', '.join(unknown)}")
    task_limit = max(1, min(task_limit, 1000))
    conversation_limit = max(1, min(conversation_limit, 500))
    notification_limit = max(1, min(notification_limit, 1000))
    message_limit = max(1, min(message_limit, 2000))
    data: dict = {
        "export_version": EXPORT_VERSION,
        "exported_at": datetime.now(timezone.utc).isoformat(),
        "account": {"email": user.email,
                    "email_verified": bool(user.email_verified)},
        "sections": wanted,
    }
    truncated: dict[str, bool] = {}
    if "preferences" in wanted:
        data["preferences"] = prefs.get_preferences(db, user)
    if "memories" in wanted:
        memories = db.scalars(select(MemoryEntry).where(
            MemoryEntry.user_id == user.id
        ).order_by(MemoryEntry.created_at)).all()
        data["memories"] = [{
            "title": m.title, "content": m.content, "tags": m.tags or [],
            "importance": m.importance, "pinned": bool(m.pinned),
            "created_at": m.created_at.isoformat() if m.created_at else None,
        } for m in memories]
        truncated["memories"] = False
    if "tasks" in wanted:
        tasks = db.scalars(select(Task).where(
            Task.user_id == user.id
        ).order_by(Task.created_at.desc()).limit(task_limit + 1)).all()
        truncated["tasks"] = len(tasks) > task_limit
        data["tasks"] = [{
            "instruction": t.instruction, "status": t.status,
            "priority": t.priority, "progress": t.progress,
            "risk": t.risk_level, "attempts": int(t.attempts or 0),
            "created_at": t.created_at.isoformat() if t.created_at else None,
        } for t in tasks[:task_limit]]
    if "conversations" in wanted:
        conversations = db.scalars(select(Conversation).where(
            Conversation.user_id == user.id
        ).order_by(Conversation.updated_at.desc())
            .limit(conversation_limit + 1)).all()
        truncated["conversations"] = len(conversations) > conversation_limit
        exported_conversations = []
        messages_truncated = False
        for conversation in conversations[:conversation_limit]:
            messages = list(conversation.messages)
            messages_truncated = messages_truncated or \
                len(messages) > message_limit
            exported_conversations.append({
                "title": conversation.title,
                "created_at": conversation.created_at.isoformat()
                if conversation.created_at else None,
                "messages": [{
                    "role": msg.role, "content": msg.content,
                    "created_at": msg.created_at.isoformat()
                    if msg.created_at else None,
                } for msg in messages[:message_limit]],
            })
        data["conversations"] = exported_conversations
        truncated["conversation_messages"] = messages_truncated
    if "notifications" in wanted:
        notes = db.scalars(select(Notification).where(
            Notification.user_id == user.id
        ).order_by(Notification.created_at.desc())
            .limit(notification_limit + 1)).all()
        truncated["notifications"] = len(notes) > notification_limit
        data["notifications"] = [{
            "kind": n.kind, "title": n.title, "body": n.body,
            "is_read": n.read_at is not None,
            "created_at": n.created_at.isoformat() if n.created_at else None,
        } for n in notes[:notification_limit]]
    data["counts"] = {
        name: len(data[name]) for name in
        ("memories", "tasks", "conversations", "notifications")
        if name in data}
    data["truncated"] = truncated
    data["checksum"] = export_checksum(data)
    return data

class ImportError_(ValueError):
    pass

def _import_conversations(db: Session, user: User,
                          items) -> tuple[int, int]:
    """Restore exported conversations, skipping exact duplicates."""
    if not isinstance(items, list) or len(items) > MAX_IMPORT_CONVERSATIONS:
        raise ImportError_(
            f"conversations must be a list of at most "
            f"{MAX_IMPORT_CONVERSATIONS}")
    existing = set()
    for conversation in db.scalars(select(Conversation).where(
            Conversation.user_id == user.id)).all():
        first = conversation.messages[0].content \
            if conversation.messages else ""
        existing.add((conversation.title.strip().lower(), first.strip()))
    added = skipped = 0
    now = datetime.now(timezone.utc)
    for item in items:
        if not isinstance(item, dict):
            skipped += 1
            continue
        title = str(item.get("title") or "").strip()[:120] \
            or "Imported conversation"
        raw_messages = item.get("messages") or []
        if not isinstance(raw_messages, list):
            skipped += 1
            continue
        messages = []
        for message in raw_messages[:MAX_IMPORT_MESSAGES]:
            if not isinstance(message, dict):
                continue
            role = message.get("role")
            content = str(message.get("content") or "").strip()[:8000]
            if role in ("user", "assistant") and content:
                messages.append((role, content))
        key = (title.lower(), messages[0][1] if messages else "")
        if key in existing:
            skipped += 1
            continue
        conversation = Conversation(user_id=user.id, title=title,
                                    created_at=now, updated_at=now)
        db.add(conversation)
        db.flush()
        for offset, (role, content) in enumerate(messages):
            db.add(ChatMessage(
                conversation_id=conversation.id, role=role,
                content=content,
                created_at=now.replace(microsecond=offset % 1_000_000)))
        existing.add(key)
        added += 1
    return added, skipped

def _import_notifications(db: Session, user: User, items) -> int:
    if not isinstance(items, list) \
            or len(items) > MAX_IMPORT_NOTIFICATIONS:
        raise ImportError_(
            f"notifications must be a list of at most "
            f"{MAX_IMPORT_NOTIFICATIONS}")
    added = 0
    now = datetime.now(timezone.utc)
    for item in items:
        if not isinstance(item, dict):
            continue
        title = str(item.get("title") or "").strip()[:160]
        if not title:
            continue
        kind = item.get("kind")
        db.add(Notification(
            user_id=user.id,
            kind=kind if kind in NOTIFICATION_KINDS else "info",
            title=title, body=str(item.get("body") or "")[:2000],
            read_at=now if item.get("is_read") else None))
        added += 1
    return added

def import_workspace(db: Session, user: User, payload: dict) -> dict:
    """Restore memories (and, only when explicitly opted in via
    ``import_options``, conversations/notifications) plus preferences.

    Credential-looking fields anywhere in the payload refuse the whole
    import, and a present checksum must match the content.
    """
    if not isinstance(payload, dict):
        raise ImportError_("import payload must be a JSON object")
    if payload.get("export_version") not in (None, EXPORT_VERSION):
        raise ImportError_("unsupported export_version")
    if _contains_secret_keys(payload):
        raise ImportError_(
            "import payload contains credential-like fields; "
            "remove them and export again")
    checksum = payload.get("checksum")
    if checksum is not None and checksum != export_checksum(payload):
        raise ImportError_(
            "checksum mismatch; the export file was modified or truncated")
    options = payload.get("import_options") or {}
    if not isinstance(options, dict):
        raise ImportError_("import_options must be an object")
    memories = payload.get("memories") or []
    if not isinstance(memories, list) or len(memories) > MAX_IMPORT_MEMORIES:
        raise ImportError_(f"memories must be a list of at most {MAX_IMPORT_MEMORIES}")
    existing = {
        (m.title.strip().lower(), m.content.strip())
        for m in db.scalars(select(MemoryEntry).where(
            MemoryEntry.user_id == user.id)).all()
    }
    added = skipped = 0
    for item in memories:
        if not isinstance(item, dict):
            skipped += 1
            continue
        title = str(item.get("title") or "").strip()[:160]
        content = str(item.get("content") or "").strip()[:8000]
        if not title or not content:
            skipped += 1
            continue
        key = (title.lower(), content)
        if key in existing:
            skipped += 1
            continue
        tags = item.get("tags") or []
        db.add(MemoryEntry(
            user_id=user.id, title=title, content=content,
            tags=[str(tag)[:40] for tag in tags[:10]] if isinstance(tags, list) else [],
            importance=_importance(item.get("importance")),
            pinned=bool(item.get("pinned")),
        ))
        existing.add(key)
        added += 1
    conversations_added = conversations_skipped = 0
    if options.get("conversations"):
        conversations_added, conversations_skipped = _import_conversations(
            db, user, payload.get("conversations") or [])
    notifications_added = 0
    if options.get("notifications"):
        notifications_added = _import_notifications(
            db, user, payload.get("notifications") or [])
    preferences_applied = False
    if isinstance(payload.get("preferences"), dict) and payload["preferences"]:
        try:
            prefs.update_preferences(db, user, payload["preferences"])
            preferences_applied = True
        except prefs.PreferenceError as exc:
            db.rollback()
            raise ImportError_(f"invalid preferences: {exc}") from exc
    db.commit()
    return {"memories_added": added, "memories_skipped": skipped,
            "conversations_added": conversations_added,
            "conversations_skipped": conversations_skipped,
            "notifications_added": notifications_added,
            "preferences_applied": preferences_applied}

def _importance(value) -> int:
    try:
        return max(1, min(5, int(value)))
    except (TypeError, ValueError):
        return 3

def validate_import_payload(payload) -> dict:
    """Dry-run an import payload: report what would happen, change nothing."""
    if not isinstance(payload, dict):
        raise ImportError_("import payload must be a JSON object")
    if payload.get("export_version") not in (None, EXPORT_VERSION):
        raise ImportError_("unsupported export_version")
    memories = payload.get("memories") or []
    if not isinstance(memories, list) or len(memories) > MAX_IMPORT_MEMORIES:
        raise ImportError_(
            f"memories must be a list of at most {MAX_IMPORT_MEMORIES}")
    usable = skipped = 0
    seen: set[tuple[str, str]] = set()
    for item in memories:
        if not isinstance(item, dict):
            skipped += 1
            continue
        title = str(item.get("title") or "").strip()
        content = str(item.get("content") or "").strip()
        if not title or not content or (title.lower(), content) in seen:
            skipped += 1
            continue
        seen.add((title.lower(), content))
        usable += 1
    preferences = payload.get("preferences")
    preferences_ok = True
    if isinstance(preferences, dict) and preferences:
        try:
            prefs.validate(preferences)
        except prefs.PreferenceError:
            preferences_ok = False
    checksum = payload.get("checksum")
    return {
        "export_version": payload.get("export_version"),
        "memories_total": len(memories),
        "memories_usable": usable,
        "memories_skipped": skipped,
        "conversations_total": len(payload.get("conversations") or [])
        if isinstance(payload.get("conversations"), list) else 0,
        "notifications_total": len(payload.get("notifications") or [])
        if isinstance(payload.get("notifications"), list) else 0,
        "tasks_total": len(payload.get("tasks") or [])
        if isinstance(payload.get("tasks"), list) else 0,
        "preferences_present": bool(preferences),
        "preferences_valid": preferences_ok,
        "contains_secrets": _contains_secret_keys(payload),
        "checksum_present": checksum is not None,
        "checksum_valid": (checksum == export_checksum(payload))
        if checksum is not None else None,
    }

_SECRET_KEY_MARKERS = ("password", "token", "secret", "encrypted_value",
                       "api_key", "access_token")

def _contains_secret_keys(value, depth: int = 0) -> bool:
    """True if any nested key looks like a credential field name."""
    if depth > 6:
        return False
    if isinstance(value, dict):
        return any(
            any(marker in str(key).lower() for marker in _SECRET_KEY_MARKERS)
            or _contains_secret_keys(item, depth + 1)
            for key, item in value.items()
        )
    if isinstance(value, list):
        return any(_contains_secret_keys(item, depth + 1) for item in value[:200])
    return False

def export_summary(db: Session, user: User) -> dict:
    """Counts for an export without returning the exported content itself."""
    data = export_workspace(db, user)
    return {
        "export_version": data["export_version"],
        "exported_at": data["exported_at"],
        "memories": len(data["memories"]),
        "tasks": len(data["tasks"]),
        "conversations": len(data["conversations"]),
        "notifications": len(data["notifications"]),
        "counts": data["counts"],
        "truncated": data["truncated"],
        "checksum": data["checksum"],
        "contains_secrets": _contains_secret_keys(data),
    }

def export_csv(db: Session, user: User, section: str = "tasks") -> str:
    """One workspace section as CSV (spreadsheet-friendly, bounded)."""
    import csv as _csv
    import io as _io

    if section not in ("tasks", "memories", "notifications",
                       "conversations"):
        raise ImportError_(
            "section must be tasks, memories, notifications or "
            "conversations")
    data = export_workspace(db, user, sections=[section],
                            task_limit=1000, conversation_limit=500,
                            notification_limit=1000)
    columns = {
        "tasks": ["instruction", "status", "risk", "priority",
                  "progress", "attempts", "created_at"],
        "memories": ["title", "content", "tags", "importance",
                     "pinned", "created_at"],
        "notifications": ["kind", "title", "body", "is_read",
                          "created_at"],
        "conversations": ["title", "messages", "created_at"],
    }[section]
    buffer = _io.StringIO()
    writer = _csv.writer(buffer, lineterminator="\n")
    writer.writerow(columns)
    for item in data[section]:
        row = []
        for column in columns:
            if column == "tags":
                row.append(";".join(item["tags"]))
            elif column == "messages":
                row.append(len(item["messages"]))
            else:
                value = item.get(column)
                row.append("" if value is None else value)
        writer.writerow(row)
    return buffer.getvalue()

def export_markdown(db: Session, user: User) -> str:
    """Human-readable workspace summary document (titles/counts only
    for conversations, so it stays short enough to read)."""
    data = export_workspace(db, user)
    lines = ["# NOVA workspace export", "",
             f"Exported: {data['exported_at']}",
             f"Account: {data['account']['email']}", "",
             "## Counts", ""]
    for name, count in data["counts"].items():
        lines.append(f"- {name}: {count}")
    lines += ["", "## Memories", ""]
    lines += [f"- **{m['title']}** — {m['content'][:200]}"
              for m in data["memories"]] or ["- (none)"]
    lines += ["", "## Tasks", ""]
    lines += [f"- [{t['status']}] {t['instruction'][:200]}"
              for t in data["tasks"]] or ["- (none)"]
    lines += ["", "## Conversations", ""]
    lines += [f"- {c['title']} ({len(c['messages'])} messages)"
              for c in data["conversations"]] or ["- (none)"]
    lines += ["", f"Checksum: `{data['checksum']}`", ""]
    return "\n".join(lines)

import csv
import io
import math
import re
import statistics
from collections import Counter

from nova_api.services.approval import _read_csv
from nova_api.services.llm import _TO_WESTERN
from nova_api.services.policy import (
    MAX_JSON_CHARS,
    ToolError,
    _boolean,
    _check_json_value,
    _choice,
    _clean,
    _json_value,
    _list,
    _text,
)

# Data tools: JSON, CSV and markdown transforms (pure, bounded).

def _json_flatten(args: dict) -> dict:
    value = _json_value(args)
    separator = _text(args, "separator", max_chars=3, allow_empty=True) \
        if "separator" in args else "."
    flatten_lists = _boolean(args, "flatten_lists", True)
    flat: dict = {}
    stack = [("", value)]
    while stack:
        path, item = stack.pop()
        if isinstance(item, dict) and item:
            for key in reversed(list(item)):
                child = f"{path}{separator}{key}" if path else key
                stack.append((child, item[key]))
        elif isinstance(item, list) and item and flatten_lists:
            for index in range(len(item) - 1, -1, -1):
                child = f"{path}{separator}{index}" if path else str(index)
                stack.append((child, item[index]))
        else:
            flat[path or "$"] = item
        if len(flat) > 5_000:
            raise ToolError("flattened JSON has too many entries")
    # Stack traversal visits siblings in order; rebuild to keep that order.
    return {"flat": flat, "count": len(flat)}

def _json_keys(args: dict) -> dict:
    value = _json_value(args)
    paths: list[str] = []
    leaf_paths: list[str] = []
    types: Counter = Counter()
    max_depth = 0
    stack = [("$", value, 0)]
    while stack:
        path, item, depth = stack.pop()
        max_depth = max(max_depth, depth)
        types[type(item).__name__] += 1
        if isinstance(item, dict) and item:
            if path != "$":
                paths.append(path)
            for key in reversed(list(item)):
                stack.append((f"{path}.{key}", item[key], depth + 1))
        elif isinstance(item, list) and item:
            if path != "$":
                paths.append(path)
            for index in range(len(item) - 1, -1, -1):
                stack.append((f"{path}[{index}]", item[index], depth + 1))
        else:
            leaf_paths.append(path)
        if len(paths) + len(leaf_paths) > 5_000:
            raise ToolError("JSON has too many paths")
    return {"paths": paths, "leaf_paths": leaf_paths,
            "types": dict(types), "max_depth": max_depth}

def _json_pick(args: dict) -> dict:
    value = _json_value(args)
    wanted = _list(args, "paths", max_items=100)
    picked: dict = {}
    missing: list[str] = []
    for raw_path in wanted:
        if not isinstance(raw_path, str) or not raw_path.strip() \
                or len(raw_path) > 200:
            raise ToolError("paths must be non-empty strings")
        path = raw_path.strip().removeprefix("$.").removeprefix("$")
        parts = [part for part in re.split(r"\.|\[(\d+)\]", path)
                 if part not in (None, "")]
        current = value
        try:
            for part in parts:
                if isinstance(current, list):
                    current = current[int(part)]
                elif isinstance(current, dict):
                    current = current[part]
                else:
                    raise KeyError(part)
            picked[raw_path] = current
        except (KeyError, IndexError, ValueError, TypeError):
            missing.append(raw_path)
    return {"values": picked, "missing": missing}

def _csv_stats(args: dict) -> dict:
    raw = _text(args, "csv", max_chars=MAX_JSON_CHARS)
    delimiter = args.get("delimiter")
    if delimiter is not None and not isinstance(delimiter, str):
        raise ToolError("delimiter must be a string")
    fields, rows, used = _read_csv(raw, delimiter)
    columns = {}
    for field_name in fields:
        values = [row[field_name].strip() for row in rows]
        present = [value for value in values if value != ""]
        numeric = []
        for value in present:
            try:
                number = float(value.translate(_TO_WESTERN).replace(",", ""))
            except ValueError:
                continue
            if math.isfinite(number):
                numeric.append(number)
        column = {"count": len(present), "missing": len(values) - len(present),
                  "unique": len(set(present)),
                  "top_values": [{"value": v, "count": c} for v, c in
                                 Counter(present).most_common(5)]}
        if numeric:
            column["numeric"] = {
                "count": len(numeric), "min": min(numeric), "max": max(numeric),
                "mean": _clean(statistics.fmean(numeric)),
                "median": _clean(statistics.median(numeric)),
                "sum": _clean(sum(numeric)),
            }
        columns[field_name] = column
    return {"rows": len(rows), "columns": columns, "delimiter": used}

def _markdown_cell(value) -> str:
    if value is None:
        text = ""
    elif isinstance(value, bool):
        text = "true" if value else "false"
    elif isinstance(value, (dict, list)):
        text = json.dumps(value, ensure_ascii=False)
    else:
        text = str(value)
    if len(text) > 1_000:
        raise ToolError("table cell is too large")
    return text.replace("\\", "\\\\").replace("|", "\\|") \
        .replace("\r\n", "<br>").replace("\n", "<br>")

def _markdown_table_from(headers, rows, alignments=None) -> str:
    if not headers or len(headers) > 50:
        raise ToolError("table needs between 1 and 50 columns")
    if len(rows) > 500:
        raise ToolError("table has too many rows (max 500)")
    marks = {"left": ":---", "center": ":---:", "right": "---:"}
    if alignments is None:
        alignments = ["left"] * len(headers)
    if len(alignments) != len(headers) or \
            any(item not in marks for item in alignments):
        raise ToolError("alignments must match the columns (left/center/right)")
    lines = ["| " + " | ".join(_markdown_cell(h) for h in headers) + " |",
             "| " + " | ".join(marks[a] for a in alignments) + " |"]
    for row in rows:
        if len(row) != len(headers):
            raise ToolError("every row must match the number of columns")
        lines.append("| " + " | ".join(_markdown_cell(c) for c in row) + " |")
    return "\n".join(lines)

def _markdown_table(args: dict) -> dict:
    rows = _list(args, "rows", max_items=500, allow_empty=True)
    alignments = args.get("alignments")
    if alignments is not None:
        if not isinstance(alignments, list) or \
                not all(isinstance(a, str) for a in alignments):
            raise ToolError("alignments must be a list of strings")
        alignments = [a.lower() for a in alignments]
    if rows and all(isinstance(row, dict) for row in rows):
        headers = args.get("headers")
        if headers is None:
            headers = list(dict.fromkeys(
                key for row in rows for key in row))
        if not isinstance(headers, list) or \
                not all(isinstance(h, str) for h in headers):
            raise ToolError("headers must be a list of strings")
        table_rows = [[row.get(header) for header in headers] for row in rows]
    else:
        headers = args.get("headers")
        if not isinstance(headers, list) or \
                not all(isinstance(h, str) for h in headers):
            raise ToolError("headers (list of strings) is required for list rows")
        if not all(isinstance(row, list) for row in rows):
            raise ToolError("rows must be objects or lists")
        table_rows = rows
    _check_json_value({"headers": headers, "rows": table_rows})
    table = _markdown_table_from(headers, table_rows, alignments)
    return {"markdown": table, "rows": len(table_rows), "columns": len(headers)}

def _csv_to_markdown(args: dict) -> dict:
    raw = _text(args, "csv", max_chars=MAX_JSON_CHARS)
    delimiter = args.get("delimiter")
    if delimiter is not None and not isinstance(delimiter, str):
        raise ToolError("delimiter must be a string")
    fields, rows, _ = _read_csv(raw, delimiter)
    table = _markdown_table_from(
        fields, [[row[field_name] for field_name in fields] for row in rows])
    return {"markdown": table, "rows": len(rows), "columns": len(fields)}

def _json_to_csv(args: dict) -> dict:
    rows = _list(args, "rows", max_items=500)
    if not all(isinstance(row, dict) for row in rows):
        raise ToolError("rows must be a list of objects")
    _check_json_value(rows)
    headers = list(dict.fromkeys(key for row in rows for key in row))
    if not headers or len(headers) > 100:
        raise ToolError("rows need between 1 and 100 columns")
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=headers, lineterminator="\n")
    writer.writeheader()
    for row in rows:
        writer.writerow({
            header: ("" if row.get(header) is None else
                     json.dumps(row[header], ensure_ascii=False)
                     if isinstance(row.get(header), (dict, list))
                     else row.get(header))
            for header in headers})
    return {"csv": buffer.getvalue(), "rows": len(rows), "columns": headers}

def _key_value_parse(args: dict) -> dict:
    text = _text(args)
    on_duplicate = _choice(args, "on_duplicate",
                           {"last", "first", "list", "error"}, default="last")
    values: dict = {}
    duplicates: list[str] = []
    for line_number, line in enumerate(text.splitlines(), start=1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        match = re.match(r"^([^=:]{1,100})\s*[=:]\s*(.*)$", line)
        if not match:
            raise ToolError(f"line {line_number} is not key=value")
        key, value = match.group(1).strip(), match.group(2).strip()
        if key in values:
            duplicates.append(key)
            if on_duplicate == "error":
                raise ToolError(f"duplicate key: {key}")
            if on_duplicate == "first":
                continue
            if on_duplicate == "list":
                existing = values[key]
                values[key] = existing + [value] if isinstance(existing, list) \
                    else [existing, value]
                continue
        values[key] = value
        if len(values) > 500:
            raise ToolError("too many keys (max 500)")
    return {"values": values, "count": len(values), "duplicates": duplicates}

def _list_dedupe(args: dict) -> dict:
    values = _list(args, "values", allow_empty=True)
    _check_json_value(values)
    seen: set[str] = set()
    kept = []
    for value in values:
        marker = json.dumps(value, ensure_ascii=False, sort_keys=True)
        if marker not in seen:
            seen.add(marker)
            kept.append(value)
    return {"values": kept, "count": len(kept),
            "removed": len(values) - len(kept)}

def _frequency_table(args: dict) -> dict:
    values = _list(args, "values")
    _check_json_value(values)
    counter: Counter = Counter()
    originals: dict[str, object] = {}
    for value in values:
        marker = json.dumps(value, ensure_ascii=False, sort_keys=True)
        counter[marker] += 1
        originals.setdefault(marker, value)
    table = [{"value": originals[marker], "count": count,
              "percent": _clean(count / len(values) * 100)}
             for marker, count in counter.most_common(100)]
    return {"total": len(values), "unique": len(counter), "table": table}

def _pivot_table(args: dict) -> dict:
    """Pivot rows by two keys, aggregating a numeric value key."""
    rows = _list(args, "rows")
    row_key = _text(args, "row_key", max_chars=60, strip=True)
    column_key = _text(args, "column_key", max_chars=60, strip=True)
    value_key = (_text(args, "value_key", max_chars=60, strip=True)
                 if "value_key" in args else None)
    aggregate = _choice(args, "aggregate", {"sum", "count", "average",
                        "min", "max"}, default="sum" if value_key else "count")
    if aggregate != "count" and not value_key:
        raise ToolError("value_key is required unless aggregate is count")
    cells: dict[tuple[str, str], list[float]] = {}
    row_labels: dict[str, object] = {}
    column_labels: dict[str, object] = {}
    for row in rows:
        if not isinstance(row, dict):
            raise ToolError("rows must be objects")
        for key in (row_key, column_key):
            if key not in row:
                raise ToolError(f"row is missing key: {key}")
        markers = []
        for value, labels in ((row[row_key], row_labels), (row[column_key], column_labels)):
            marker = json.dumps(value, ensure_ascii=False, sort_keys=True)
            labels.setdefault(marker, value)
            markers.append(marker)
        if aggregate == "count":
            amount = 1.0
        else:
            if value_key not in row:
                raise ToolError(f"row is missing key: {value_key}")
            raw = row[value_key]
            if isinstance(raw, bool) or not isinstance(raw, (int, float)) \
                    or not math.isfinite(float(raw)):
                raise ToolError(f"{value_key} must be a finite number")
            amount = float(raw)
        cells.setdefault((markers[0], markers[1]), []).append(amount)
    if len(row_labels) > 100 or len(column_labels) > 100:
        raise ToolError("pivot would exceed 100 rows or columns")
    combiners = {"sum": sum, "count": sum, "min": min, "max": max,
                 "average": lambda amounts: sum(amounts) / len(amounts)}
    combine = combiners[aggregate]
    ordered_rows = sorted(row_labels, key=lambda m: str(row_labels[m]))
    ordered_cols = sorted(column_labels, key=lambda m: str(column_labels[m]))
    table = [{"row": row_labels[row_marker], "cells": { str(column_labels[column_marker]): (
            _clean(combine(cells[(row_marker, column_marker)]))
            if (row_marker, column_marker) in cells else None)
        for column_marker in ordered_cols}} for row_marker in ordered_rows]
    return {"row_key": row_key, "column_key": column_key,
            "value_key": value_key, "aggregate": aggregate,
            "columns": [column_labels[m] for m in ordered_cols],
            "table": table, "row_count": len(table),
            "source_rows": len(rows)}

def _schema_of(value, depth: int = 0) -> dict:
    if depth > 8:
        return {"type": "any"}
    scalars = ((type(None), "null"), (bool, "boolean"), (int, "integer"), (float, "number"))
    for kind, name in scalars:
        if isinstance(value, kind):
            return {"type": name}
    if isinstance(value, str):
        return {"type": "string", "max_length": len(value)}
    if isinstance(value, list):
        return {"type": "array", "max_items": len(value), "items": sorted(
            {_schema_of(item, depth + 1)["type"] for item in value[:50]})}
    if isinstance(value, dict):
        return {"type": "object", "properties": { key: _schema_of(child, depth + 1)
            for key, child in list(value.items())[:100]}}
    return {"type": "any"}

def _json_schema(args: dict) -> dict:
    """Infer a JSON-schema-like shape; for object lists also keys."""
    value = _json_value(args)
    schema = _schema_of(value)
    result = {"schema": schema, "root_type": schema["type"]}
    if isinstance(value, list) and value and all( isinstance(item, dict) for item in value):
        keys: Counter = Counter()
        types: dict[str, set] = {}
        for item in value:
            for key, child in item.items():
                keys[key] += 1
                types.setdefault(key, set()).add(_schema_of(child)["type"])
        result["rows"] = len(value)
        result["required_keys"] = sorted( k for k, c in keys.items() if c == len(value))
        result["optional_keys"] = sorted( k for k, c in keys.items() if c < len(value))
        result["key_types"] = {key: sorted(types[key]) for key in sorted(types)}
        result["key_presence_percent"] = {
            key: _clean(keys[key] * 100 / len(value)) for key in sorted(keys)}
    return result

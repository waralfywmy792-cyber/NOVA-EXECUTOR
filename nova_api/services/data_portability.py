"""Export and import a user's own workspace data as JSON.

Exports never include passwords, tokens, or vault secret values. Import is
bounded and only restores memories and preferences, skipping duplicates.
"""
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from nova_api.models import Conversation, MemoryEntry, Notification, Task, User
from nova_api.services import preferences as prefs

EXPORT_VERSION = 1
MAX_IMPORT_MEMORIES = 200


def export_workspace(db: Session, user: User) -> dict:
    memories = db.scalars(select(MemoryEntry).where(
        MemoryEntry.user_id == user.id
    ).order_by(MemoryEntry.created_at)).all()
    tasks = db.scalars(select(Task).where(
        Task.user_id == user.id
    ).order_by(Task.created_at.desc()).limit(200)).all()
    conversations = db.scalars(select(Conversation).where(
        Conversation.user_id == user.id
    ).order_by(Conversation.updated_at.desc()).limit(100)).all()
    notes = db.scalars(select(Notification).where(
        Notification.user_id == user.id
    ).order_by(Notification.created_at.desc()).limit(200)).all()
    return {
        "export_version": EXPORT_VERSION,
        "exported_at": datetime.now(timezone.utc).isoformat(),
        "account": {"email": user.email,
                    "email_verified": bool(user.email_verified)},
        "preferences": prefs.get_preferences(db, user),
        "memories": [{
            "title": m.title, "content": m.content, "tags": m.tags or [],
            "importance": m.importance, "pinned": bool(m.pinned),
        } for m in memories],
        "tasks": [{
            "instruction": t.instruction, "status": t.status,
            "priority": t.priority, "progress": t.progress,
        } for t in tasks],
        "conversations": [{
            "title": c.title,
            "messages": [{"role": msg.role, "content": msg.content}
                         for msg in c.messages],
        } for c in conversations],
        "notifications": [{
            "kind": n.kind, "title": n.title, "body": n.body,
            "is_read": n.read_at is not None,
        } for n in notes],
    }


class ImportError_(ValueError):
    pass


def import_workspace(db: Session, user: User, payload: dict) -> dict:
    if not isinstance(payload, dict):
        raise ImportError_("import payload must be a JSON object")
    if payload.get("export_version") not in (None, EXPORT_VERSION):
        raise ImportError_("unsupported export_version")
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
    return {
        "export_version": payload.get("export_version"),
        "memories_total": len(memories),
        "memories_usable": usable,
        "memories_skipped": skipped,
        "preferences_present": bool(preferences),
        "preferences_valid": preferences_ok,
        "contains_secrets": _contains_secret_keys(payload),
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
        "contains_secrets": _contains_secret_keys(data),
    }

import csv
import io
import json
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

# --------------------------------------------------------------------------
# Data tools: JSON, CSV and markdown transforms.
# Handlers are pure functions over bounded, validated input; the
# registry in nova_api.services.tools wires them to permissions.
# --------------------------------------------------------------------------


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

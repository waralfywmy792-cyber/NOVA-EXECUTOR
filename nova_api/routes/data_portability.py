"""Download or restore the signed-in user's workspace data."""
import json
from collections import Counter

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from nova_api.db import get_db
from nova_api.models import AuditEvent, User
from nova_api.services import data_portability as svc
from nova_api.services.dependencies import current_user
from nova_api.services.notifications import notify

router = APIRouter()


@router.get("/data/export")
def export_data(sections: str | None = Query(default=None, max_length=200),
                task_limit: int = Query(default=200, ge=1, le=1000),
                conversation_limit: int = Query(default=100, ge=1, le=500),
                notification_limit: int = Query(default=200, ge=1, le=1000),
                user: User = Depends(current_user),
                db: Session = Depends(get_db)):
    """Full export, or only the comma-separated ``sections`` named."""
    wanted = None
    if sections:
        wanted = [name.strip() for name in sections.split(",")
                  if name.strip()]
    try:
        data = svc.export_workspace(
            db, user, sections=wanted, task_limit=task_limit,
            conversation_limit=conversation_limit,
            notification_limit=notification_limit)
    except svc.ImportError_ as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    db.add(AuditEvent(user_id=user.id, event_type="data.exported",
                      details={"counts": data["counts"],
                               "sections": data["sections"],
                               "checksum": data["checksum"][:16]}))
    db.commit()
    return data


@router.get("/data/export.csv")
def export_data_csv(section: str = Query(default="tasks", max_length=40),
                    user: User = Depends(current_user),
                    db: Session = Depends(get_db)):
    try:
        text = svc.export_csv(db, user, section=section)
    except svc.ImportError_ as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    db.add(AuditEvent(user_id=user.id, event_type="data.exported",
                      details={"format": "csv", "section": section}))
    db.commit()
    return Response(
        content=text, media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition":
                 f'attachment; filename="nova-{section}.csv"'})


@router.get("/data/export.md")
def export_data_markdown(user: User = Depends(current_user),
                         db: Session = Depends(get_db)):
    text = svc.export_markdown(db, user)
    db.add(AuditEvent(user_id=user.id, event_type="data.exported",
                      details={"format": "markdown"}))
    db.commit()
    return Response(
        content=text, media_type="text/markdown; charset=utf-8",
        headers={"Content-Disposition":
                 'attachment; filename="nova-workspace.md"'})


@router.post("/data/import")
def import_data(payload: dict, user: User = Depends(current_user),
                db: Session = Depends(get_db)):
    try:
        result = svc.import_workspace(db, user, payload)
    except svc.ImportError_ as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    db.add(AuditEvent(user_id=user.id, event_type="data.imported",
                      details=result))
    notify(db, user.id, "Data import finished",
           f"Added {result['memories_added']} memories and "
           f"{result['conversations_added']} conversations.",
           kind="system")
    db.commit()
    return result


@router.get("/data/export/summary")
def export_summary(user: User = Depends(current_user),
                   db: Session = Depends(get_db)):
    return svc.export_summary(db, user)


@router.post("/data/import/validate")
def validate_import(payload: dict, user: User = Depends(current_user)):
    try:
        return svc.validate_import_payload(payload)
    except svc.ImportError_ as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


def _section_items(payload: dict, name: str) -> list:
    items = payload.get(name)
    return items if isinstance(items, list) else []

def _distribution(items: list, key: str) -> dict:
    counts: Counter = Counter()
    for item in items:
        if isinstance(item, dict) and item.get(key) is not None:
            counts[str(item[key])] += 1
    return dict(sorted(counts.items()))

def _analyze_payload(payload) -> dict:
    """Profile an export/import payload without changing anything:
    distributions, duplicates, date span, size and warnings.  Content
    itself is never echoed back, only counts and tag names."""
    if not isinstance(payload, dict):
        raise svc.ImportError_("payload must be a JSON object")
    memories, tasks = (_section_items(payload, "memories"),
                       _section_items(payload, "tasks"))
    conversations = _section_items(payload, "conversations")
    notifications = _section_items(payload, "notifications")
    tags: Counter = Counter()
    memory_keys: Counter = Counter()
    for item in memories:
        if not isinstance(item, dict):
            continue
        tags.update(str(tag) for tag in (item.get("tags") or [])
                    if isinstance(item.get("tags"), list))
        memory_keys[(str(item.get("title") or "").strip().lower(),
                     str(item.get("content") or "").strip())] += 1
    roles: Counter = Counter()
    message_counts = []
    for conversation in conversations:
        if not isinstance(conversation, dict):
            continue
        messages = conversation.get("messages")
        messages = messages if isinstance(messages, list) else []
        message_counts.append(len(messages))
        roles.update(str(message.get("role")) for message in messages
                     if isinstance(message, dict))
    stamps = [str(item["created_at"]) for section in
              (memories, tasks, conversations, notifications)
              for item in section if isinstance(item, dict)
              and item.get("created_at")]
    warnings = []
    if svc._contains_secret_keys(payload):
        warnings.append("contains credential-like fields")
    checksum = payload.get("checksum")
    if checksum is not None and checksum != svc.export_checksum(payload):
        warnings.append("checksum mismatch")
    duplicates = sum(c - 1 for c in memory_keys.values() if c > 1)
    if duplicates:
        warnings.append(f"{duplicates} duplicate memories")
    known = set(svc.EXPORT_SECTIONS) | {"export_version", "exported_at",
        "account", "sections", "counts", "truncated", "checksum",
        "import_options"}
    unknown = sorted(key for key in payload if key not in known)
    if unknown:
        warnings.append(f"unknown top-level keys: {', '.join(unknown)}")
    encoded = json.dumps(payload, ensure_ascii=False, default=str)
    encoded = encoded.encode("utf-8")
    return {
        "export_version": payload.get("export_version"),
        "sections_present": [n for n in svc.EXPORT_SECTIONS if n in payload],
        "counts": {"memories": len(memories), "tasks": len(tasks),
                   "conversations": len(conversations),
                   "notifications": len(notifications),
                   "messages": sum(message_counts)},
        "tasks_by_status": _distribution(tasks, "status"),
        "tasks_by_risk": _distribution(tasks, "risk"),
        "memories_by_importance": _distribution(memories, "importance"),
        "pinned_memories": sum(1 for item in memories
                               if isinstance(item, dict) and item.get("pinned")),
        "top_tags": [{"tag": tag, "count": count}
                     for tag, count in tags.most_common(10)],
        "duplicate_memories": duplicates, "messages_by_role": dict(sorted(roles.items())),
        "average_messages_per_conversation": (
            round(sum(message_counts) / len(message_counts), 2)
            if message_counts else 0.0),
        "notifications_by_kind": _distribution(notifications, "kind"),
        "unread_notifications": sum(1 for item in notifications
            if isinstance(item, dict) and not item.get("is_read")),
        "date_range": {"earliest": min(stamps) if stamps else None,
                       "latest": max(stamps) if stamps else None},
        "size_bytes": len(encoded), "warnings": warnings,
        "contains_secrets": svc._contains_secret_keys(payload),
        "checksum_present": checksum is not None,
        "checksum_valid": (checksum == svc.export_checksum(payload)
                           if checksum is not None else None)}

def _import_plan(db: Session, user: User, payload: dict) -> dict:
    """Combine validation + profile + current counts into a plan."""
    validation = svc.validate_import_payload(payload)
    profile = _analyze_payload(payload)
    current = svc.export_summary(db, user)
    options = payload.get("import_options") or {}
    blockers = []
    if profile["contains_secrets"]:
        blockers.append("payload contains credential-like fields")
    if profile["checksum_present"] and not profile["checksum_valid"]:
        blockers.append("checksum mismatch")
    if not validation["preferences_valid"]:
        blockers.append("preferences are invalid")
    return {
        "ready": not blockers, "blockers": blockers,
        "validation": validation, "profile": profile,
        "current_counts": current["counts"],
        "estimated_additions": {
            "memories": validation["memories_usable"],
            "conversations": (validation["conversations_total"]
                              if options.get("conversations") else 0),
            "notifications": (validation["notifications_total"]
                              if options.get("notifications") else 0),
            "preferences_applied": validation["preferences_present"],
        },
        "options": {"conversations": bool(options.get("conversations")),
                    "notifications": bool(options.get("notifications"))},
        "note": ("conversations and notifications are only restored "
                 "when opted in via import_options"),
    }


@router.get("/data/export/analytics")
def export_analytics(user: User = Depends(current_user),
                     db: Session = Depends(get_db)):
    """Profile of the caller's live export, without its content."""
    data = svc.export_workspace(db, user)
    profile = _analyze_payload(data)
    profile["truncated"] = data["truncated"]
    profile["exported_at"] = data["exported_at"]
    return profile


@router.post("/data/import/analyze")
def analyze_import(payload: dict, user: User = Depends(current_user)):
    """Profile an import file before deciding to restore it."""
    try:
        return _analyze_payload(payload)
    except svc.ImportError_ as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/data/import/plan")
def plan_import(payload: dict, user: User = Depends(current_user),
                db: Session = Depends(get_db)):
    """Dry-run plan: blockers, validation and estimated additions."""
    try:
        return _import_plan(db, user, payload)
    except svc.ImportError_ as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get("/data/sections")
def data_sections(user: User = Depends(current_user),
                  db: Session = Depends(get_db)):
    """Exportable sections, current counts, caps and formats."""
    summary = svc.export_summary(db, user)
    return {
        "sections": list(svc.EXPORT_SECTIONS),
        "counts": summary["counts"],
        "export_version": svc.EXPORT_VERSION,
        "import_caps": {
            "memories": svc.MAX_IMPORT_MEMORIES,
            "conversations": svc.MAX_IMPORT_CONVERSATIONS,
            "messages_per_conversation": svc.MAX_IMPORT_MESSAGES,
            "notifications": svc.MAX_IMPORT_NOTIFICATIONS,
        },
        "formats": [
            {"format": "json", "path": "/v1/data/export"},
            {"format": "json_download", "path": "/v1/data/export/download"},
            {"format": "csv", "path": "/v1/data/export.csv"},
            {"format": "markdown", "path": "/v1/data/export.md"},
        ],
        "contains_secrets": summary["contains_secrets"],
        "checksum": summary["checksum"],
    }


@router.post("/data/checksum")
def verify_checksum(payload: dict, user: User = Depends(current_user)):
    """Compute a payload checksum and compare with any embedded one."""
    computed = svc.export_checksum(payload)
    embedded = payload.get("checksum")
    return {"computed_checksum": computed,
            "embedded_checksum": embedded,
            "checksum_present": embedded is not None,
            "valid": (embedded == computed
                      if embedded is not None else None),
            "contains_secrets": svc._contains_secret_keys(payload)}


@router.get("/data/export/download")
def download_export(user: User = Depends(current_user),
                    db: Session = Depends(get_db)):
    """Full export as a downloadable JSON file, audited."""
    data = svc.export_workspace(db, user)
    db.add(AuditEvent(user_id=user.id, event_type="data.exported",
                      details={"format": "json_download",
                               "counts": data["counts"],
                               "checksum": data["checksum"][:16]}))
    db.commit()
    return Response(
        content=json.dumps(data, ensure_ascii=False, indent=2),
        media_type="application/json; charset=utf-8",
        headers={"Content-Disposition":
                 'attachment; filename="nova-workspace.json"'})


class ExportPreviewRequest(BaseModel):
    sections: list[str] | None = None
    task_limit: int = Field(default=200, ge=1, le=1000)
    conversation_limit: int = Field(default=100, ge=1, le=500)
    notification_limit: int = Field(default=200, ge=1, le=1000)


@router.post("/data/export/preview")
def preview_export(payload: ExportPreviewRequest,
                   user: User = Depends(current_user),
                   db: Session = Depends(get_db)):
    """Counts, size and truncation for an export, without content."""
    try:
        data = svc.export_workspace(
            db, user, sections=payload.sections,
            task_limit=payload.task_limit,
            conversation_limit=payload.conversation_limit,
            notification_limit=payload.notification_limit)
    except svc.ImportError_ as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    profile = _analyze_payload(data)
    return {"sections": data["sections"], "counts": data["counts"],
            "truncated": data["truncated"], "profile": profile,
            "checksum": data["checksum"]}

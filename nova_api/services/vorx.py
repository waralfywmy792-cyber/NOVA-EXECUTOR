"""VORX core: composite, tracked, approval-gated execution.

A VORX request runs a short pipeline across the specialised systems
(stealth, quick reply, encryption, radar).  The raw command text is
never stored: only its SHA-256 fingerprint, the step list, per-step
summaries and the final status.  High-risk steps (decryption) stop the
pipeline and create a human approval; the owner approves through the
existing approvals system, then VORX executes exactly once.
"""
from __future__ import annotations

import hashlib
import time
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from nova_api.models import Approval, AuditEvent, User, VorxRequest
from nova_api.services import codeview as codeview_svc
from nova_api.services import crypto as crypto_svc
from nova_api.services import quickreply as quickreply_svc
from nova_api.services import radar as radar_svc
from nova_api.services import stealth as stealth_svc
from nova_api.services import trial as trial_svc
from nova_api.services.approval import new_approval_expiry
from nova_api.services.vorx_registry import (
    STEP_INDEX, pipeline_risk, registry, route_command, validate_steps,
)

MAX_TEXT = 20000


class VorxError(ValueError):
    """A VORX request that cannot run as asked."""


def _fingerprint(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _audit(db: Session, user: User, event: str, details: dict) -> None:
    db.add(AuditEvent(user_id=user.id, event_type=event, details=details))
    db.commit()


def _public(row: VorxRequest) -> dict:
    return {
        "id": row.id,
        "status": row.status,
        "risk": row.risk,
        "systems": row.systems,
        "steps": row.steps,
        "step_results": row.step_results,
        "approval_id": row.approval_id,
        "command_fingerprint": row.command_fingerprint,
        "summary_ar": row.summary_ar,
        "duration_ms": row.duration_ms,
        "created_at": row.created_at.isoformat(),
        "finished_at": row.finished_at.isoformat() if row.finished_at else None,
    }


def systems_status(db: Session, user: User) -> dict:
    """Registry plus a live radar health read for the whole board."""
    board = registry()
    try:
        snap = radar_svc.snapshot(db, user)
        alerts = radar_svc.evaluate(snap, radar_svc.get_thresholds(db, user))
        health = radar_svc.health(snap, alerts)
    except Exception:  # radar must never take the board down
        health = {"score": None, "summary_ar": "الرادار مش متاح دلوقتي."}
    active = sum(1 for item in board if item["status"] == "active")
    return {
        "systems": board,
        "active_systems": active,
        "planned_systems": len(board) - active,
        "health": health,
        "summary_ar": f"VORX بيربط {active} أنظمة شغالة، "
                      f"و{len(board) - active} في الخطة.",
    }


def _run_step(db: Session, user: User, step: str, state: dict) -> dict:
    """Run one step against the shared pipeline state."""
    text = state["text"]
    if step == "stealth.redact":
        result = stealth_svc.redact(text)
        state["text"] = result.text
        public = result.public()
        return {"step": step, "ok": True,
                "summary_ar": f"اتخفى {public['total']} عنصر حساس.",
                "counts": public["counts"], "text": result.text}
    if step == "stealth.scan":
        report = stealth_svc.stealth_report(text)
        return {"step": step, "ok": True,
                "summary_ar": report.get("summary_ar", "اتفحص النص."),
                "counts": report.get("counts", {}),
                "total": report.get("total", 0)}
    if step == "quickreply.reply":
        reply = quickreply_svc.quick_reply(db, user, text)
        return {"step": step, "ok": True,
                "summary_ar": "الرد السريع جاوب." if reply["reply"]
                              else "الرد السريع معندوش رد جاهز، "
                                   "ده محتاج الذكاء الاصطناعي.",
                "intent": reply["intent"], "reply": reply["reply"],
                "needs_ai": reply["needs_ai"]}
    if step == "crypto.encrypt":
        envelope = crypto_svc.encrypt_text(db, user, text)
        state["envelope"] = envelope
        return {"step": step, "ok": True,
                "summary_ar": envelope["summary_ar"],
                "envelope": envelope}
    if step == "crypto.decrypt":
        envelope = state.get("envelope")
        if not envelope:
            raise VorxError("crypto.decrypt needs an envelope from an "
                            "earlier crypto.encrypt step or the request")
        result = crypto_svc.decrypt_text(db, user, envelope)
        state["text"] = result["text"]
        return {"step": step, "ok": True,
                "summary_ar": result["summary_ar"], "text": result["text"]}
    if step == "radar.scan":
        scan = radar_svc.scan(db, user, record=True)
        return {"step": step, "ok": True,
                "summary_ar": scan["health"]["summary_ar"],
                "health_score": scan["health"]["score"],
                "alerts": len(scan["alerts"])}
    if step == "trial.status":
        view = trial_svc.status(db, user)
        return {"step": step, "ok": True,
                "summary_ar": view["summary_ar"],
                "trial_status": view["status"],
                "remaining_seconds": view["remaining_seconds"]}
    if step == "codeview.search":
        found = codeview_svc.search(text)
        return {"step": step, "ok": True,
                "summary_ar": found["summary_ar"],
                "total": found["total"],
                "hits": found["hits"][:10]}
    if step == "codeview.list":
        listing = codeview_svc.list_files()
        return {"step": step, "ok": True,
                "summary_ar": listing["summary_ar"],
                "total": listing["total"]}
    raise VorxError(f"unknown VORX step: {step}")


def _execute(db: Session, user: User, row: VorxRequest,
             text: str, envelope: dict | None) -> dict:
    started = time.perf_counter()
    state = {"text": text, "envelope": envelope}
    results: list[dict] = []
    status = "completed"
    for step in row.steps:
        try:
            results.append(_run_step(db, user, step, state))
        except Exception as exc:  # one failed step stops the pipeline
            results.append({"step": step, "ok": False,
                            "summary_ar": "الخطوة دي وقفت.",
                            "error": str(exc)[:300]})
            status = "failed"
            break
    row.status = status
    row.step_results = [
        {key: value for key, value in item.items() if key != "envelope"}
        | ({"envelope_fingerprint":
            item["envelope"].get("ciphertext_fingerprint", "")[:16]}
           if "envelope" in item else {})
        for item in results
    ]
    row.duration_ms = round((time.perf_counter() - started) * 1000, 3)
    row.finished_at = datetime.now(timezone.utc)
    done = sum(1 for item in results if item["ok"])
    row.summary_ar = (
        f"VORX نفذ {done} من {len(row.steps)} خطوات"
        + (" بنجاح." if status == "completed" else " وبعدين وقف."))
    db.commit()
    db.refresh(row)
    _audit(db, user, "vorx.request." + status,
           {"request_id": row.id, "steps": row.steps,
            "risk": row.risk, "duration_ms": row.duration_ms})
    public = _public(row)
    public["results"] = results
    return public


def run(db: Session, user: User, *, command: str = "",
        text: str = "", steps: list | None = None,
        envelope: dict | None = None) -> dict:
    """Route or take explicit steps, gate high risk, then execute."""
    if len(text or "") > MAX_TEXT:
        raise VorxError(f"text is limited to {MAX_TEXT} characters")
    if steps:
        chosen = validate_steps(steps)
        routed = {"systems": sorted({STEP_INDEX[s]["system"]
                                      for s in chosen})}
    else:
        routed = route_command(command)
        chosen = routed["steps"]
        if not chosen:
            raise VorxError(routed["summary_ar"])
    risk = pipeline_risk(chosen)
    row = VorxRequest(
        user_id=user.id,
        command_fingerprint=_fingerprint(command or text or ""),
        systems=routed["systems"], steps=chosen, risk=risk,
        status="running",
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    if risk == "high":
        approval = Approval(
            user_id=user.id, kind="vorx", tool_name="vorx.pipeline",
            tool_args={"request_id": row.id, "steps": chosen},
            reason="VORX pipeline contains a high-risk step: "
                   + ", ".join(s for s in chosen
                               if STEP_INDEX[s]["risk"] == "high"),
            decision="pending", expires_at=new_approval_expiry(),
        )
        db.add(approval)
        db.commit()
        db.refresh(approval)
        row.status = "awaiting_approval"
        row.approval_id = approval.id
        row.summary_ar = ("الخطوات فيها خطوة خطيرة، مستني موافقتك "
                          "قبل التنفيذ.")
        db.commit()
        db.refresh(row)
        _audit(db, user, "vorx.approval_required",
               {"request_id": row.id, "approval_id": approval.id,
                "steps": chosen})
        return _public(row)
    return _execute(db, user, row, text, envelope)


def approve_and_execute(db: Session, user: User, request_id: str,
                        text: str = "",
                        envelope: dict | None = None) -> dict:
    """Execute an awaiting pipeline once its approval is approved."""
    row = db.scalar(select(VorxRequest).where(
        VorxRequest.id == request_id, VorxRequest.user_id == user.id))
    if row is None:
        raise VorxError("VORX request not found")
    if row.status != "awaiting_approval":
        raise VorxError(f"request is {row.status}, not awaiting approval")
    approval = db.scalar(select(Approval).where(
        Approval.id == row.approval_id, Approval.user_id == user.id))
    if approval is None or approval.decision != "approved":
        raise VorxError("approval is not approved yet")
    if approval.executed_at is not None:
        raise VorxError("approval was already executed")
    approval.executed_at = datetime.now(timezone.utc)
    row.status = "running"
    db.commit()
    return _execute(db, user, row, text, envelope)


def list_requests(db: Session, user: User, limit: int = 30) -> list[dict]:
    rows = db.scalars(
        select(VorxRequest)
        .where(VorxRequest.user_id == user.id)
        .order_by(VorxRequest.created_at.desc())
        .limit(max(1, min(limit, 100)))
    ).all()
    return [_public(row) for row in rows]


def stats(db: Session, user: User) -> dict:
    rows = db.scalars(select(VorxRequest).where(
        VorxRequest.user_id == user.id)).all()
    by_status: dict[str, int] = {}
    by_system: dict[str, int] = {}
    for row in rows:
        by_status[row.status] = by_status.get(row.status, 0) + 1
        for system in row.systems or []:
            by_system[system] = by_system.get(system, 0) + 1
    return {"total_requests": len(rows), "by_status": by_status,
            "by_system": by_system}

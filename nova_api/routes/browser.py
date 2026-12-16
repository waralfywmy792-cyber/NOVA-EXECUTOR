"""Browser agent endpoints: every fetch needs human approval first.

POST /v1/browser/fetch never fetches directly. It validates the URL shape,
creates a pending approval for the browser_fetch tool, and returns 403 with
the approval id. After the owner approves, the page is fetched exactly once
through POST /v1/approvals/{id}/execute.

GET /v1/browser/policy exposes the non-secret outbound policy (limits and
how many hosts are allowlisted, never which ones) so the UI can explain
the rules before asking. POST /v1/browser/validate runs the same shape,
allowlist and SSRF checks without creating an approval or fetching
anything, so a bad URL fails fast with a clear reason.
"""
from datetime import datetime, timezone
from urllib.parse import urlparse
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from nova_api.db import get_db
from nova_api.models import Approval, AuditEvent, User
from nova_api.services.approval import new_approval_expiry
from nova_api.services.dependencies import current_user
from nova_api.services.integrations import IntegrationError, integration_policy, validate_url

router = APIRouter()

# Injectable for tests; production uses real DNS resolution.
dns_resolver = None


class BrowserFetchRequest(BaseModel):
    url: str = Field(min_length=8, max_length=2048)


def _audit(db: Session, user: User, event_type: str, details: dict) -> None:
    db.add(AuditEvent(user_id=user.id, event_type=event_type, details=details))
    db.commit()


def _validated_host(url: str) -> str:
    """Run full validation; return the host or raise HTTP 400."""
    try:
        validate_url(url, resolver=dns_resolver)
    except IntegrationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return (urlparse(url).hostname or "").lower()


@router.get("/browser/policy")
def browser_policy(user: User = Depends(current_user)):
    """Limits and rules for the read-only browser agent (no host names)."""
    policy = integration_policy()
    return {
        **policy,
        "configured": policy["allowlisted_hosts"] > 0,
        "returns": ["title", "text", "headings", "description", "links",
                    "images", "metadata"],
        "never": ["runs scripts", "submits forms", "follows redirects",
                  "sends credentials", "fetches without approval"],
    }


@router.post("/browser/validate")
def validate_browser_url(
    payload: BrowserFetchRequest,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    """Pre-flight a URL: shape + allowlist + SSRF, no fetch, no approval."""
    url = payload.url.strip()
    try:
        host = _validated_host(url)
    except HTTPException as exc:
        _audit(db, user, "browser.validate_rejected",
               {"url": url[:500], "error": str(exc.detail)})
        raise
    _audit(db, user, "browser.validated", {"url": url[:500], "host": host})
    return {
        "valid": True,
        "host": host,
        "requires_approval": True,
        "fetched": False,
        "policy": integration_policy(),
        "next_step": "POST /v1/browser/fetch to request human approval.",
    }


@router.post("/browser/fetch")
def request_fetch(
    payload: BrowserFetchRequest,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    url = payload.url.strip()
    try:
        # Shape + allowlist + SSRF checks run now so bad requests fail fast,
        # before a human is asked to approve anything.
        host = _validated_host(url)
    except HTTPException as exc:
        _audit(db, user, "browser.fetch_rejected",
               {"url": url[:500], "error": str(exc.detail)})
        raise
    approval = Approval(
        user_id=user.id, kind="tool", tool_name="browser_fetch",
        tool_args={"url": url},
        reason=f"Browser agent wants to read {url}",
        expires_at=new_approval_expiry(),
    )
    db.add(approval)
    db.flush()
    _audit(db, user, "browser.approval_required",
           {"url": url[:500], "host": host, "approval_id": approval.id})
    raise HTTPException(status_code=403, detail={
        "message": "Human approval is required before fetching this page.",
        "approval_id": approval.id,
        "host": host,
        "expires_at": approval.expires_at.isoformat(),
        "execute_via": f"/v1/approvals/{approval.id}/execute",
        "policy": integration_policy(),
    })


# ---------------------------------------------------------------------------
# Batch pre-flight, own history and pending-request management.  Every
# query below is scoped to the caller: another user's browser requests,
# approvals and audit events are indistinguishable from nonexistent ones.
# History returns hosts and outcomes only, never full URLs with queries,
# because query strings are where tokens and search terms tend to hide.
# ---------------------------------------------------------------------------


class BrowserValidateBatchRequest(BaseModel):
    urls: list[str] = Field(min_length=1, max_length=10)


def _host_only(url: str | None) -> str | None:
    if not url:
        return None
    return (urlparse(str(url)).hostname or "").lower() or None


def _request_public(approval: Approval) -> dict:
    url = str((approval.tool_args or {}).get("url", ""))
    return {
        "approval_id": approval.id,
        "host": _host_only(url),
        "decision": approval.decision,
        "created_at": approval.created_at.isoformat(),
        "expires_at": (approval.expires_at.isoformat()
                       if approval.expires_at else None),
        "executed_at": (approval.executed_at.isoformat()
                        if approval.executed_at else None),
        "can_cancel": approval.decision == "pending",
        "execute_via": f"/v1/approvals/{approval.id}/execute",
    }


@router.post("/browser/validate-batch")
def validate_browser_urls(
    payload: BrowserValidateBatchRequest,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    """Pre-flight up to 10 URLs; duplicates collapse, nothing is fetched."""
    seen: set[str] = set()
    results = []
    for raw in payload.urls:
        url = str(raw).strip()
        if url in seen:
            results.append({"url": url, "valid": None,
                            "duplicate": True, "host": _host_only(url),
                            "error": None})
            continue
        seen.add(url)
        if not url or len(url) > 2048:
            results.append({"url": url[:500], "valid": False,
                            "duplicate": False, "host": None,
                            "error": "a valid url is required"})
            continue
        try:
            host = _validated_host(url)
        except HTTPException as exc:
            results.append({"url": url, "valid": False,
                            "duplicate": False,
                            "host": _host_only(url),
                            "error": str(exc.detail)})
        else:
            results.append({"url": url, "valid": True,
                            "duplicate": False, "host": host,
                            "error": None})
    valid_count = sum(1 for row in results if row["valid"] is True)
    _audit(db, user, "browser.validate_batch", {
        "requested": len(payload.urls),
        "unique": len(seen),
        "valid": valid_count,
        "hosts": sorted({row["host"] for row in results if row["host"]}),
    })
    return {
        "results": results,
        "requested": len(payload.urls),
        "unique": len(seen),
        "valid": valid_count,
        "invalid": sum(1 for row in results if row["valid"] is False),
        "fetched": False,
        "requires_approval": True,
    }


@router.get("/browser/history")
def browser_history(
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    """The caller's browser audit trail: hosts and outcomes, no queries."""
    rows = db.scalars(
        select(AuditEvent)
        .where(AuditEvent.user_id == user.id,
               AuditEvent.event_type.like("browser.%"))
        .order_by(AuditEvent.created_at.desc(), AuditEvent.id.desc())
        .limit(limit).offset(offset)).all()
    events = []
    for row in rows:
        details = row.details or {}
        events.append({
            "id": row.id,
            "event_type": row.event_type,
            "host": details.get("host") or _host_only(details.get("url")),
            "approval_id": details.get("approval_id"),
            "error": (str(details["error"])[:200]
                      if details.get("error") else None),
            "created_at": row.created_at.isoformat(),
        })
    by_type: dict[str, int] = {}
    for event in events:
        by_type[event["event_type"]] = by_type.get(
            event["event_type"], 0) + 1
    return {"events": events, "count": len(events),
            "by_event_type": by_type}


@router.get("/browser/requests")
def browser_requests(
    decision: str | None = Query(default=None, max_length=16),
    limit: int = Query(default=50, ge=1, le=200),
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    """The caller's browser_fetch approvals, newest first."""
    if decision is not None and decision not in {
            "pending", "approved", "rejected", "expired"}:
        raise HTTPException(
            status_code=400,
            detail="decision must be pending, approved, rejected or expired")
    query = select(Approval).where(
        Approval.user_id == user.id,
        Approval.kind == "tool",
        Approval.tool_name == "browser_fetch")
    if decision is not None:
        query = query.where(Approval.decision == decision)
    rows = db.scalars(query.order_by(Approval.created_at.desc())
                      .limit(limit)).all()
    return {
        "requests": [_request_public(row) for row in rows],
        "count": len(rows),
        "pending": sum(1 for row in rows if row.decision == "pending"),
    }


@router.post("/browser/requests/{approval_id}/cancel")
def cancel_browser_request(
    approval_id: UUID,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    """Withdraw one own pending browser request before it is decided."""
    approval = db.scalar(select(Approval).where(
        Approval.id == str(approval_id),
        Approval.user_id == user.id,
        Approval.kind == "tool",
        Approval.tool_name == "browser_fetch"))
    if approval is None:
        raise HTTPException(status_code=404,
                            detail="Browser request not found.")
    if approval.decision != "pending":
        raise HTTPException(
            status_code=409,
            detail=f"This request is already {approval.decision}.")
    approval.decision = "rejected"
    approval.decision_reason = "Cancelled by the owner before approval."
    approval.decided_at = datetime.now(timezone.utc)
    _audit(db, user, "browser.request_cancelled", {
        "approval_id": approval.id,
        "host": _host_only(str((approval.tool_args or {}).get("url", ""))),
    })
    db.commit()
    return {**_request_public(approval), "cancelled": True}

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
from urllib.parse import urlparse

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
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

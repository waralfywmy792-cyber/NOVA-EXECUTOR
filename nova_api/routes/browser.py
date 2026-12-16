"""Browser agent endpoint: every fetch needs human approval first.

POST /v1/browser/fetch never fetches directly. It validates the URL shape,
creates a pending approval for the browser_fetch tool, and returns 403 with
the approval id. After the owner approves, the page is fetched exactly once
through POST /v1/approvals/{id}/execute.
"""
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from nova_api.db import get_db
from nova_api.models import Approval, AuditEvent, User
from nova_api.services.approval import new_approval_expiry
from nova_api.services.dependencies import current_user
from nova_api.services.integrations import IntegrationError, validate_url

router = APIRouter()

# Injectable for tests; production uses real DNS resolution.
dns_resolver = None


class BrowserFetchRequest(BaseModel):
    url: str = Field(min_length=8, max_length=2048)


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
        validate_url(url, resolver=dns_resolver)
    except IntegrationError as exc:
        db.add(AuditEvent(
            user_id=user.id, event_type="browser.fetch_rejected",
            details={"url": url[:500], "error": str(exc)},
        ))
        db.commit()
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    approval = Approval(
        user_id=user.id, kind="tool", tool_name="browser_fetch",
        tool_args={"url": url},
        reason=f"Browser agent wants to read {url}",
        expires_at=new_approval_expiry(),
    )
    db.add(approval)
    db.flush()
    db.add(AuditEvent(
        user_id=user.id, event_type="browser.approval_required",
        details={"url": url[:500], "approval_id": approval.id},
    ))
    db.commit()
    raise HTTPException(status_code=403, detail={
        "message": "Human approval is required before fetching this page.",
        "approval_id": approval.id,
        "expires_at": approval.expires_at.isoformat(),
        "execute_via": f"/v1/approvals/{approval.id}/execute",
    })

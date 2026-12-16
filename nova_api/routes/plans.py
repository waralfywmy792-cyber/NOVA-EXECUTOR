from fastapi import APIRouter
from pydantic import BaseModel, Field
from nova_api.agents.planner import plan
from nova_api.services.approval import assess_instruction
from nova_api.services.policy import assess_instruction_risk
router = APIRouter()
class PlanRequest(BaseModel):
    instruction: str = Field(min_length=1, max_length=4000)
@router.post("/plan")
def create_plan(payload: PlanRequest) -> dict:
    decision = assess_instruction(payload.instruction)
    result = plan(payload.instruction)
    result["risk"] = decision.risk.value
    result["requires_human_approval"] = decision.requires_human
    result["approval_reason"] = decision.reason
    risk = assess_instruction_risk(payload.instruction)
    result["risk_level"] = risk["risk_level"]
    result["allowed"] = risk["allowed"]
    result["matched_risk_terms"] = risk["matched_terms"]
    if risk["requires_approval"]:
        result["requires_human_approval"] = True
    return result

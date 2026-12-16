from fastapi import APIRouter
from pydantic import BaseModel, Field
from nova_api.agents.planner import plan
from nova_api.services.approval import assess_instruction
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
    return result

"""Three-stage model-backed NOVA pipeline. It produces analysis only; no tools or external actions run."""
from nova_api.agents.planner import plan
from nova_api.services.llm import generate_reply

SPECIALIST_PROMPTS = {
    "research": "You are NOVA RESEARCH. Break down the request, identify evidence needed, and clearly label unknowns. Do not invent sources.",
    "coder": "You are NOVA CODER. Propose an implementation, explain assumptions, and include tests when useful. Do not claim code was deployed.",
    "security": "You are NOVA SECURITY. Identify security and privacy risks, mitigations, and any required human approvals.",
    "analyst": "You are NOVA ANALYST. Structure the problem, compare options, and provide a concise evidence-based analysis.",
    "browser": "You are NOVA BROWSER PLANNER. Describe a safe browsing workflow only. Do not access websites or submit forms.",
    "tester": "You are NOVA TESTER. Design validation cases and acceptance criteria. Do not claim tests were run.",
    "executor": "You are NOVA EXECUTOR PLANNER. Convert the request into safe, reversible steps. Do not execute commands or actions.",
    "brain": "You are NOVA BRAIN. Clarify the task and produce a high-level plan.",
    "shadow": "You are NOVA SHADOW. Independently challenge assumptions and identify overlooked risks.",
    "simulator": "You are NOVA SIMULATOR. Describe likely outcomes and failure modes without performing actions.",
}

async def run_agent_pipeline(instruction: str, api_key: str | None = None) -> dict:
    task_plan = plan(instruction)
    brain = await generate_reply(
        [{"role":"user","content":"Understand this request and produce a concise execution-free plan:\n" + instruction}],
        api_key=api_key,
        system_prompt="You are NOVA BRAIN, the coordinator. Break the request into goals, constraints, and acceptance criteria. Never execute tools or external actions."
    )
    chosen = next((agent["key"] for agent in task_plan["agents"] if agent["key"] not in {"brain","shadow"}), "analyst")
    specialist = await generate_reply(
        [{"role":"user","content":"User request:\n" + instruction + "\n\nNOVA BRAIN plan:\n" + brain + "\n\nProduce the specialist analysis."}],
        api_key=api_key,
        system_prompt=SPECIALIST_PROMPTS.get(chosen, SPECIALIST_PROMPTS["analyst"])
    )
    review = await generate_reply(
        [{"role":"user","content":"Original request:\n" + instruction + "\n\nPlan:\n" + brain + "\n\nSpecialist result:\n" + specialist + "\n\nReview for omissions, unsafe assumptions, and unsupported claims."}],
        api_key=api_key,
        system_prompt="You are NOVA SHADOW, an independent reviewer. Flag risks and uncertainty. Never approve an external action or claim one was executed."
    )
    return {
        "pipeline":"nova-three-stage-v1",
        "agents":[
            {"key":"brain","output":brain},
            {"key":chosen,"output":specialist},
            {"key":"shadow","output":review},
        ],
        "external_actions_executed":False,
        "note":"This run generated analysis only. No browser, filesystem, payment, messaging, or system action was executed."
    }

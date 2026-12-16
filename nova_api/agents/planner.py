"""Deterministic first-pass routing. A model-backed planner will replace this adapter."""
from nova_api.agents.definitions import AGENTS
def plan(instruction: str) -> dict:
    text = instruction.casefold()
    if any(word in text for word in ("code", "python", "bug", "program", "برمج", "كود")):
        selected = ["coder", "tester", "security"]
    elif any(word in text for word in ("search", "research", "find", "ابحث", "دور")):
        selected = ["research", "analyst", "shadow"]
    elif any(word in text for word in ("website", "browser", "book", "reserve", "احجز", "موقع")):
        selected = ["browser", "security", "shadow"]
    else:
        selected = ["brain", "analyst", "shadow"]
    catalogue = {agent.key: agent for agent in AGENTS}
    return {"agents": [{"key": key, "name": catalogue[key].name, "enabled": catalogue[key].enabled} for key in selected], "execution_enabled": False, "note": "Planning preview only. No external action was executed."}

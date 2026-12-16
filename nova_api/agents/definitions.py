"""Canonical NOVA specialist-agent catalogue. Roles are not autonomous workers yet."""
from dataclasses import dataclass
@dataclass(frozen=True)
class AgentDefinition:
    key: str
    name: str
    purpose: str
    enabled: bool = False
AGENTS = (
    AgentDefinition("brain", "NOVA BRAIN", "Understand requests and coordinate specialist agents."),
    AgentDefinition("research", "RESEARCH", "Collect and compare information from approved sources."),
    AgentDefinition("coder", "CODER", "Create, review, and explain code changes."),
    AgentDefinition("security", "SECURITY", "Review risks and enforce security policy."),
    AgentDefinition("executor", "EXECUTOR", "Run approved actions inside isolated workers."),
    AgentDefinition("browser", "BROWSER", "Navigate approved websites and workflows."),
    AgentDefinition("analyst", "ANALYST", "Analyze data and produce structured findings."),
    AgentDefinition("tester", "TESTER", "Run tests and verify outputs."),
    AgentDefinition("shadow", "SHADOW", "Independently review proposed plans and results."),
    AgentDefinition("simulator", "SIMULATOR", "Preview effects before execution."),
)

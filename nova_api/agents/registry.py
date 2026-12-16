from dataclasses import dataclass

@dataclass(frozen=True)
class Agent:
    name: str
    purpose: str

class AgentRegistry:
    def __init__(self) -> None:
        self._agents: dict[str, Agent] = {}

    def register(self, agent: Agent) -> None:
        if agent.name in self._agents:
            raise ValueError(f"Agent already registered: {agent.name}")
        self._agents[agent.name] = agent

    def get(self, name: str) -> Agent | None:
        return self._agents.get(name)

    def list_agents(self) -> list[Agent]:
        return list(self._agents.values())

registry = AgentRegistry()
registry.register(Agent("NOVA_BRAIN", "Classifies requests and coordinates approved agents."))
registry.register(Agent("NOVA_RESEARCH", "Researches explicitly allowed information sources."))
registry.register(Agent("NOVA_TESTER", "Validates task outputs and reports test results."))

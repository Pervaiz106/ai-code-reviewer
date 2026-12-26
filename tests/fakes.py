"""Fake chat models that answer by role, so the multi-agent graph runs without any API key."""
import threading
from collections.abc import Callable

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatGeneration, ChatResult

ROLE_MARKERS = {
    "planner": "lead reviewer triaging",
    "verifier": "skeptical principal engineer",
    "correctness": "for CORRECTNESS",
    "security": "application security engineer",
    "performance": "performance and reliability engineer",
    "general": "senior software engineer reviewing ONE file",
}


def role_of(messages) -> str:
    system = str(messages[0].content)
    return next((r for r, marker in ROLE_MARKERS.items() if marker in system), "unknown")


def call(name: str, args: dict, call_id: str = "c1") -> AIMessage:
    return AIMessage("", tool_calls=[{"name": name, "args": args, "id": call_id, "type": "tool_call"}],
                     usage_metadata={"input_tokens": 100, "output_tokens": 10, "total_tokens": 110})


class RoleFake(BaseChatModel):
    """responders: role -> fn(messages) -> AIMessage. Missing roles submit nothing."""
    responders: dict = {}
    log: list = []
    lock: object = None

    def model_post_init(self, _ctx):
        self.lock = threading.Lock()
        self.log = []

    @property
    def _llm_type(self) -> str:
        return "role-fake"

    def bind_tools(self, tools, **kw):
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kw) -> ChatResult:
        role = role_of(messages)
        with self.lock:
            self.log.append(role)
        fn: Callable | None = self.responders.get(role)
        if fn is None:
            submit = {"planner": "submit_plan", "verifier": "submit_verdicts"}.get(role, "submit_findings")
            key = {"submit_plan": "files", "submit_verdicts": "verdicts"}.get(submit, "findings")
            msg = call(submit, {key: []})
        else:
            msg = fn(messages)
        return ChatResult(generations=[ChatGeneration(message=msg)])


class FakeProvider:
    def __init__(self, model: RoleFake):
        self.model = model

    def get(self, role):
        return self.model, None

import json
import uuid
from pathlib import Path

import pytest

from agente_perfilamiento.application.orchestrator import app
from agente_perfilamiento.domain.models.conversation_state import ConversationState
from agente_perfilamiento.infrastructure.persistence.provider import set_memory_service


class DummyMemory:
    def __init__(self, window_limit: int = 50):
        self.window_limit = window_limit
        self.store = {}  # (agent, session) -> list[dict]

    def append_and_get_window(self, agent_name: str, session_id: str, role: str, content: str):
        key = (agent_name, session_id)
        self.store.setdefault(key, [])
        self.store[key].append({"role": role, "content": content})
        self.store[key] = self.store[key][-self.window_limit :]
        return list(self.store[key])

    def get_window(self, agent_name: str, session_id: str):
        return list(self.store.get((agent_name, session_id), []))


@pytest.fixture(autouse=True)
def stub_memory():
    """Use in-memory short-term memory to avoid file side effects during tests."""
    set_memory_service(DummyMemory())


def new_state(user_id: str, conversation_id: str) -> ConversationState:
    return ConversationState(
        id_user=user_id,
        id_conversacion=conversation_id,
        input_usuario="",
        intencion=None,
        mensajes_previos=[],
        fecha_inicio="",
        next_node=None,
        current_step="initial",
        conversation_complete=False,
        context_data={},
    )


def run_turn(state: ConversationState, user_input: str) -> ConversationState:
    state = {**state, "input_usuario": user_input}
    return app.invoke(state)


def iter_cases():
    root = Path("tests/fixtures/interviews")
    if not root.exists():
        return []
    return [json.loads(p.read_text(encoding="utf-8")) for p in sorted(root.glob("*.json"))]


@pytest.mark.parametrize("case", iter_cases())
def test_interview_case(case):
    """
    Drive the interviewer using canned answers per question id.
    This test can use the real LLM or your current stub depending on environment.
    """
    answers_by_id = case.get("answers_by_id", {})
    default_answer = case.get("default_answer", "ok")
    keepalive_input = case.get("keepalive_input", "ok")

    state = new_state(f"user_{case.get('name', 'case')}", str(uuid.uuid4()))

    # Start flow (welcome/router)
    state = run_turn(state, "hola")

    safety = 0
    while not state.get("ready_for_analysis"):
        safety += 1
        assert safety < 300, "Flow stuck while interviewing"

        cqi = int(state.get("current_question_index") or 0)
        awaiting = bool(state.get("awaiting_score"))

        if awaiting and cqi > 0:
            qid = f"Q{cqi:02d}"
            answer = answers_by_id.get(qid, default_answer)
            state = run_turn(state, answer)
        else:
            state = run_turn(state, keepalive_input)

    # Summary file should exist
    summary_path = state.get("interview_summary_path")
    assert summary_path, "Expected interview_summary_path"
    sp = Path(summary_path)
    assert sp.exists(), f"Summary not found: {summary_path}"
    summary = json.loads(sp.read_text(encoding="utf-8"))
    assert len(summary.get("conversation_history", [])) > 0
    assert len(summary.get("puntuaciones", [])) > 0

    # Jump to analyst
    state = run_turn(state, "ok")
    assert state.get("evaluation_complete") is True
    recs = state.get("agent_recommendations") or ""
    assert isinstance(recs, str) and len(recs) > 0


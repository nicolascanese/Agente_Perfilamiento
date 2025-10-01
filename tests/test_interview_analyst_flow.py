import json
import uuid
from pathlib import Path

import pytest

from agente_perfilamiento.application.orchestrator import app
from agente_perfilamiento.agents.base_agent import BaseAgent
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
    set_memory_service(DummyMemory())


@pytest.fixture(autouse=True)
def stub_llm(monkeypatch):
    """
    Stub BaseAgent.execute_agent to produce deterministic JSON.

    - Reads the PAYLOAD JSON from the interviewer prompt
    - Returns assistant_reply using 'proxima_pregunta' or a closing message
    - Returns uniform scores=6 for each tag of 'pregunta_respondida.tags_a_evaluar'
    """

    def fake_execute(self, state: ConversationState, **kwargs) -> str:
        text = state.get("input_usuario", "")
        # Extract JSON payload after "PAYLOAD:"
        try:
            anchor = text.index("PAYLOAD:")
            sub = text[anchor + len("PAYLOAD:") :]
            start = sub.index("{")
            end = sub.rindex("}") + 1
            payload = json.loads(sub[start:end])
        except Exception:
            # Fallback: return minimal valid result
            return json.dumps(
                {"assistant_reply": "Dale nomas. Contame un poco mas de vos.", "scores": {}},
                ensure_ascii=False,
            )

        next_q = payload.get("proxima_pregunta") or {}
        asked = payload.get("pregunta_respondida") or {}
        tags = asked.get("tags_a_evaluar") or []

        # Compose a natural follow-up reply
        if next_q and next_q.get("pregunta"):
            reply = f"De lujo. {next_q['pregunta']}"
        else:
            reply = (
                "Genial, con eso ya tengo toda la info que necesitaba. "
                "Dame un momento y te cuento lo que veo para vos."
            )

        # Deterministic scores for test (6 for each tag)
        scores = {str(tag): 6 for tag in tags}

        return json.dumps({"assistant_reply": reply, "scores": scores}, ensure_ascii=False)

    monkeypatch.setattr(BaseAgent, "execute_agent", fake_execute, raising=True)


def new_state(user_id: str, conversation_id: str) -> ConversationState:
    return ConversationState(
        id_user=user_id,
        id_conversacion=conversation_id,
        input_usuario="hola",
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


def test_full_interview_then_analyst():
    """
    Runs through interviewer questions using stub LLM,
    ensures a summary JSON is written, then jumps to analyst and gets recommendations.
    """
    user_id = "test_user"
    conv_id = str(uuid.uuid4())
    state = new_state(user_id, conv_id)

    # Drive the conversation: keep answering "ok" until interviewer closes
    safety_counter = 0
    while True:
        safety_counter += 1
        assert safety_counter < 200, "Loop guard exceeded - router/flow stuck"
        state = run_turn(state, "ok")

        # If interviewer not ready for analysis, another question is coming
        if state.get("ready_for_analysis"):
            break

    # Interview summary persisted
    summary_path = state.get("interview_summary_path")
    assert summary_path, "Expected interview_summary_path"
    path = Path(summary_path)
    assert path.exists(), f"Summary file not found at {summary_path}"

    summary = json.loads(path.read_text(encoding="utf-8"))
    assert "conversation_history" in summary and "puntuaciones" in summary
    assert len(summary["conversation_history"]) == len(summary["puntuaciones"]) > 0

    # Now route to analyst: any input should cause router to pick 'analista'
    state = run_turn(state, "ok")
    # After analyst runs, we expect recommendations text populated
    assert state.get("evaluation_complete") is True
    recs = state.get("agent_recommendations") or ""
    assert isinstance(recs, str) and len(recs) > 0


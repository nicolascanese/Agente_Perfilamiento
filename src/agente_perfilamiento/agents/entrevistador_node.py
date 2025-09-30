"""Simplified entrevistador node for Agente_Perfilamiento."""

import json
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

from agente_perfilamiento.agents.base_agent import BaseAgent
from agente_perfilamiento.domain.models.conversation_state import (
    ConversationState,
    apply_state_defaults,
)
from agente_perfilamiento.infrastructure.config.settings import settings
from agente_perfilamiento.infrastructure.persistence.provider import get_memory_service


class EntrevistadorAgent(BaseAgent):
    """Handles interview flow and per-question scoring."""

    def __init__(self, questions_path: Optional[Path] = None) -> None:
        super().__init__("entrevistador_agent")
        data_root = Path(settings.data_dir)
        default_path = questions_path or (data_root / "Documentos" / "preguntas_perfilamiento.json")
        self.questions: List[Dict[str, Any]] = self._load_questions(default_path)

    def get_tools(self) -> List[Any]:  # type: ignore[override]
        return []

    def get_fallback_response(self) -> str:
        return "Hubo un inconveniente evaluando tu respuesta. Intentemos con la siguiente pregunta."

    def process(self, state: ConversationState) -> ConversationState:
        self.logger.info("Processing entrevistador node")

        state = apply_state_defaults(state)
        total_questions = len(self.questions)
        current_index = int(state.get("current_question_index") or 0)
        user_input = (state.get("input_usuario") or "").strip()

        puntuaciones: List[Dict[str, Any]] = list(state.get("puntuaciones_acumuladas") or [])
        messages: List[Dict[str, str]] = list(state.get("mensajes_previos") or [])
        conversation_history: List[Dict[str, Any]] = list(state.get("conversation_history") or [])

        if current_index > 0 and user_input:
            previous_question = self.questions[current_index - 1]
            scores = self._score_response(state, previous_question, user_input)
            registro: Dict[str, Any] = {
                "question_id": previous_question.get("id"),
                "question": previous_question.get("pregunta"),
                "user_answer": user_input,
            }
            if scores:
                registro["scores"] = scores
                puntuaciones.append(
                    {
                        "question_id": previous_question.get("id"),
                        "scores": scores,
                    }
                )
            else:
                puntuaciones.append(
                    {
                        "question_id": previous_question.get("id"),
                        "user_answer": user_input,
                    }
                )
            conversation_history.append(registro)

        if current_index >= total_questions:
            response = "Muchas gracias por completar la entrevista. Vamos a pasar tu perfil al analisis y te traemos los resultados."
            messages.append({"role": "assistant", "content": response})
            self._append_to_memory(state, response)

            summary_payload = self._build_summary_payload(
                state=state,
                conversation_history=conversation_history,
                puntuaciones=puntuaciones,
                total_questions=total_questions,
            )
            summary_path = self._persist_summary(summary_payload)

            return {
                **state,
                "mensajes_previos": messages,
                "puntuaciones_acumuladas": puntuaciones,
                "conversation_history": conversation_history,
                "ready_for_analysis": True,
                "interview_summary": summary_payload,
                "interview_summary_path": summary_path,
                "next_node": None,
            }

        question_payload = self.questions[current_index]
        question_text = question_payload.get("pregunta", "")

        if user_input and current_index > 0:
            response = self._compose_followup_message(
                state=state,
                next_question=question_payload,
                last_user_answer=user_input,
            ) or ""
        else:
            response = ""

        if not response.strip():
            response = question_text or "Contame un poco mas sobre vos."

        messages.append({"role": "assistant", "content": response})
        self._append_to_memory(state, response)

        return {
            **state,
            "mensajes_previos": messages,
            "puntuaciones_acumuladas": puntuaciones,
            "conversation_history": conversation_history,
            "current_question_index": current_index + 1,
            "ready_for_analysis": False,
            "next_node": None,
        }

    def _load_questions(self, path: Path) -> List[Dict[str, Any]]:
        try:
            with path.open("r", encoding="utf-8") as handle:
                data = json.load(handle)
            if not isinstance(data, list):
                raise ValueError("Question catalog must be a list")
            return data
        except Exception as exc:  # pragma: no cover - defensive
            self.logger.error("Failed to load questions from %s: %s", path, exc)
            return []

    def _score_response(
        self,
        base_state: ConversationState,
        question: Dict[str, Any],
        user_answer: str,
    ) -> Dict[str, float]:
        tags: List[str] = list(question.get("tags_a_evaluar") or [])
        if not tags or not user_answer:
            return {}

        question_text = question.get("pregunta", "")
        tags_clause = ", ".join(tags)
        prompt = (
            f"La pregunta fue: '{question_text}'. La respuesta del usuario es: '{user_answer}'. "
            f"Tu unica tarea es evaluar esta respuesta y puntuar de 1 a 10 que tan fuerte es la evidencia "
            f"para cada una de las siguientes dimensiones: {tags_clause}. "
            "Devuelve unicamente un objeto JSON con los puntajes, como {'tag': puntaje}."
        )

        exec_state = {**base_state, "input_usuario": prompt}
        raw_response = self.execute_agent(exec_state)
        return self._parse_scores(raw_response, tags)

    def _parse_scores(self, raw_response: str, expected_tags: List[str]) -> Dict[str, float]:
        if not raw_response:
            return {}

        candidate: Optional[Dict[str, Any]] = None
        try:
            candidate = json.loads(raw_response)
        except json.JSONDecodeError:
            try:
                start = raw_response.index("{")
                end = raw_response.rindex("}") + 1
                candidate = json.loads(raw_response[start:end])
            except (ValueError, json.JSONDecodeError):
                self.logger.warning("Could not parse scoring response: %s", raw_response)
                return {}

        if not isinstance(candidate, dict):
            return {}

        filtered: Dict[str, float] = {}
        for tag in expected_tags:
            if tag not in candidate:
                continue
            try:
                filtered[tag] = float(candidate[tag])
            except (TypeError, ValueError):
                self.logger.debug("Skipping non-numeric score for tag %s", tag)
        return filtered

    def _append_to_memory(self, state: ConversationState, response: str) -> None:
        try:
            session_id = state.get("id_conversacion")
            if not session_id:
                return
            memory = get_memory_service()
            memory.append_and_get_window(
                agent_name=self.agent_name,
                session_id=session_id,
                role="assistant",
                content=response,
            )
            memory.append_and_get_window(
                agent_name="session_agent",
                session_id=session_id,
                role="assistant",
                content=response,
            )
        except Exception:
            pass

    

    def _compose_followup_message(
        self,
        state: ConversationState,
        next_question: Dict[str, Any],
        last_user_answer: str,
    ) -> str:
        question_text = next_question.get("pregunta", "")
        prompt = (
            "Reconoce la respuesta del usuario a la pregunta anterior y conecta con la siguiente pregunta. "
            "La respuesta del usuario fue: '{respuesta}'. Ahora formula la siguiente pregunta "
            "de manera parafraseada y amistosa, manteniendo un solo interrogante y evitando repetirla textualmente. "
            "Pregunta original: '{pregunta}'. Devuelve solo el mensaje final."
        ).format(respuesta=last_user_answer, pregunta=question_text)

        exec_state = {**state, "input_usuario": prompt}
        try:
            return self.execute_agent(exec_state)
        except Exception:
            return ""


    def _build_summary_payload(
        self,
        state: ConversationState,
        conversation_history: List[Dict[str, Any]],
        puntuaciones: List[Dict[str, Any]],
        total_questions: int,
    ) -> Dict[str, Any]:
        return {
            "id_user": state.get("id_user"),
            "session_id": state.get("id_conversacion"),
            "created_at": datetime.utcnow().isoformat(),
            "total_questions": total_questions,
            "answered_questions": len(conversation_history),
            "conversation_history": conversation_history,
            "puntuaciones": puntuaciones,
        }

    def _persist_summary(self, payload: Dict[str, Any]) -> str:
        base_dir = Path(settings.data_dir) / "interviews"
        base_dir.mkdir(parents=True, exist_ok=True)

        user_id = payload.get("id_user") or "unknown"
        session_id = payload.get("session_id") or "session"
        timestamp = datetime.utcnow().strftime("%Y%m%d%H%M%S")
        filename = f"{user_id}_{session_id}_{timestamp}.json"
        path = base_dir / filename

        with path.open("w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2)

        return str(path)


entrevistador_agent = EntrevistadorAgent()



def entrevistador_node(state: ConversationState) -> ConversationState:
    return entrevistador_agent.process(state)

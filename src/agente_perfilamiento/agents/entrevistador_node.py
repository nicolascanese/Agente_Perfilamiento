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
    """Handles interview flow and per-question scoring via LLM coordination."""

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

        messages: List[Dict[str, str]] = list(state.get("mensajes_previos") or [])
        conversation_history: List[Dict[str, Any]] = list(state.get("conversation_history") or [])
        puntuaciones: List[Dict[str, Any]] = list(state.get("puntuaciones_acumuladas") or [])
        user_input = (state.get("input_usuario") or "").strip()

        if total_questions == 0:
            assistant_reply = "Por ahora no tengo preguntas configuradas. Gracias por tu tiempo."
            messages.append({"role": "assistant", "content": assistant_reply})
            result: ConversationState = {
                **state,
                "mensajes_previos": messages,
                "conversation_history": conversation_history,
                "puntuaciones_acumuladas": puntuaciones,
                "awaiting_score": False,
                "need_next_question": False,
                "ready_for_analysis": True,
                "next_node": None,
            }
            self._append_to_memory(state, assistant_reply)
            return result

        current_index = int(state.get("current_question_index") or 0)
        if current_index < 0:
            current_index = 0
        if current_index > total_questions:
            current_index = total_questions

        awaiting_score = bool(state.get("awaiting_score"))
        # Guard: if a question was asked (tracked via current_question_index)
        # but not yet evaluated (conversation_history shorter), and we received
        # user input, treat this turn as a scoring turn even if the flag was lost.
        asked_count = max(0, current_index)
        answered_count = len(conversation_history)
        if not awaiting_score and user_input and asked_count > answered_count:
            awaiting_score = True

        evaluate_index = current_index - 1 if awaiting_score else None
        question_to_evaluate = self._get_question(evaluate_index)
        if awaiting_score and question_to_evaluate is None:
            self.logger.warning("Awaiting score without a matching question. Resetting state.")
            awaiting_score = False
            evaluate_index = None
            question_to_evaluate = None

        retry = awaiting_score and not user_input
        next_question_payload = (
            question_to_evaluate if retry else self._get_question(current_index)
        )

        if not awaiting_score and next_question_payload is None:
            completion = self._build_completion_message()
            messages.append({"role": "assistant", "content": completion})
            ready_for_analysis = True
            summary_payload = state.get("interview_summary")
            summary_path = state.get("interview_summary_path")
            if summary_payload is None:
                summary_payload = self._build_summary_payload(
                    state=state,
                    conversation_history=conversation_history,
                    puntuaciones=puntuaciones,
                    total_questions=total_questions,
                )
                summary_path = self._persist_summary(summary_payload)
            result = {
                **state,
                "mensajes_previos": messages,
                "conversation_history": conversation_history,
                "puntuaciones_acumuladas": puntuaciones,
                "current_question_index": current_index,
                "awaiting_score": False,
                "need_next_question": False,
                "ready_for_analysis": ready_for_analysis,
                "interview_summary": summary_payload,
                "interview_summary_path": summary_path,
                "next_node": None,
            }
            self._append_to_memory(state, completion)
            return result

        llm_payload = self._build_llm_payload(
            messages=messages,
            user_input=user_input,
            question_to_evaluate=question_to_evaluate,
            next_question=next_question_payload,
            awaiting_score=awaiting_score,
            retry=retry,
        )
        llm_result = self._invoke_llm(state, llm_payload)
        assistant_reply = None
        scores: Dict[str, float] = {}
        if llm_result:
            assistant_reply = llm_result.get("assistant_reply")
            scores = self._filter_scores(llm_result.get("scores"), question_to_evaluate)
        if not assistant_reply:
            assistant_reply = self.get_fallback_response()

        # Enforce not showing scores to the user: sanitize any leaked scoring text
        fallback_question_text = (
            (next_question_payload or {}).get("pregunta") if next_question_payload else None
        )
        assistant_reply = self._sanitize_assistant_reply(assistant_reply, fallback_question_text)

        if awaiting_score and not retry and question_to_evaluate:
            registro: Dict[str, Any] = {
                "question_id": question_to_evaluate.get("id"),
                "question": question_to_evaluate.get("pregunta"),
                "user_answer": user_input,
            }
            if scores:
                registro["scores"] = scores
                puntuaciones.append(
                    {
                        "question_id": question_to_evaluate.get("id"),
                        "scores": scores,
                    }
                )
            else:
                puntuaciones.append(
                    {
                        "question_id": question_to_evaluate.get("id"),
                        "user_answer": user_input,
                    }
                )
            conversation_history.append(registro)
            memo = {
                "question_id": question_to_evaluate.get("id"),
                "user_answer": user_input,
            }
            if scores:
                memo["scores"] = scores
            self._append_to_memory(state, json.dumps(memo, ensure_ascii=False))

        messages.append({"role": "assistant", "content": assistant_reply})
        self._append_to_memory(state, assistant_reply)

        ready_for_analysis = bool(state.get("ready_for_analysis") or False)
        summary_payload = state.get("interview_summary")
        summary_path = state.get("interview_summary_path")

        if retry:
            new_current_index = max(0, current_index)
            awaiting_score_after = True
        else:
            if next_question_payload is not None:
                new_current_index = min(current_index + 1, total_questions)
                awaiting_score_after = True
            else:
                new_current_index = current_index
                awaiting_score_after = False

        if not awaiting_score_after and not retry:
            ready_for_analysis = True
            if summary_payload is None:
                summary_payload = self._build_summary_payload(
                    state=state,
                    conversation_history=conversation_history,
                    puntuaciones=puntuaciones,
                    total_questions=total_questions,
                )
                summary_path = self._persist_summary(summary_payload)

        result = {
            **state,
            "mensajes_previos": messages,
            "conversation_history": conversation_history,
            "puntuaciones_acumuladas": puntuaciones,
            "current_question_index": new_current_index,
            "awaiting_score": awaiting_score_after,
            "need_next_question": retry,
            "ready_for_analysis": ready_for_analysis,
            "interview_summary": summary_payload,
            "interview_summary_path": summary_path,
            "next_node": None,
        }
        return result

    def _sanitize_assistant_reply(self, reply: str, fallback_question: Optional[str]) -> str:
        """Remove any explicit score listings from assistant reply.

        If the sanitized text is empty or clearly listing scores, fallback to asking
        the next question plainly.
        """
        try:
            import re
            lines = [l for l in (reply or '').splitlines()]
            cleaned: List[str] = []
            patt_bullet_score = re.compile(r"^\s*[-*]\s*[^:]{1,40}:\s*\d{1,2}\.?\s*$", re.IGNORECASE)
            patt_mentions = re.compile(r"puntaje|puntajes|scores?", re.IGNORECASE)
            for l in lines:
                if patt_bullet_score.search(l):
                    continue
                if patt_mentions.search(l):
                    continue
                cleaned.append(l)
            text = "\n".join([s for s in cleaned if s.strip()])
            text = text.strip()
            if len(text) < 5 and fallback_question:
                return f"De lujo. {fallback_question}"
            return text or (f"Dale nomas. {fallback_question}" if fallback_question else reply)
        except Exception:
            return reply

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

    def _build_llm_payload(
        self,
        messages: List[Dict[str, str]],
        user_input: str,
        question_to_evaluate: Optional[Dict[str, Any]],
        next_question: Optional[Dict[str, Any]],
        awaiting_score: bool,
        retry: bool,
    ) -> Dict[str, Any]:
        recent_messages: List[Dict[str, str]] = []
        for item in messages[-6:]:
            if not isinstance(item, dict):
                continue
            role = item.get("role")
            content = item.get("content")
            if isinstance(role, str) and isinstance(content, str):
                recent_messages.append({"role": role, "content": content})
        tags = list(question_to_evaluate.get("tags_a_evaluar") or []) if question_to_evaluate else []
        return {
            "estado": {
                "awaiting_score": awaiting_score,
                "retry": retry,
            },
            "respuesta_usuario_actual": user_input,
            "pregunta_respondida": self._question_payload(question_to_evaluate),
            "proxima_pregunta": self._question_payload(next_question),
            "tags_a_evaluar": tags,
            "mensajes_previos": recent_messages,
        }

    def _invoke_llm(self, base_state: ConversationState, payload: Dict[str, Any]) -> Dict[str, Any]:
        instructions = (
            "Analiza el payload JSON que se muestra a continuacion. "
            "Responde en tono cercano paraguayo y devuelve unicamente un JSON con los campos "
            "`assistant_reply` y `scores`. Usa `proxima_pregunta` para formular la siguiente pregunta "
            "cuando exista y, si `estado.retry` es verdadero, vuelve a pedir la misma informacion. "
            "Para cada tag de `pregunta_respondida.tags_a_evaluar` asigna un puntaje entre 1 y 10, "
            "usando valores bajos cuando falte evidencia. Si no hay pregunta para evaluar devuelve "
            "un objeto vacio en `scores`."
        )
        prompt = f"{instructions}\n\nPAYLOAD:\n{json.dumps(payload, ensure_ascii=False, indent=2)}"
        exec_state = {**base_state, "input_usuario": prompt}
        raw_response = self.execute_agent(exec_state)
        return self._parse_llm_response(raw_response)

    def _parse_llm_response(self, raw_response: str) -> Dict[str, Any]:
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
                self.logger.warning("Could not parse interviewer response: %s", raw_response)
                return {}
        if not isinstance(candidate, dict):
            return {}
        result: Dict[str, Any] = {}
        assistant_reply = candidate.get("assistant_reply") or candidate.get("respuesta")
        if isinstance(assistant_reply, str):
            result["assistant_reply"] = assistant_reply.strip()
        scores = candidate.get("scores")
        if isinstance(scores, dict):
            result["scores"] = scores
        return result

    def _filter_scores(
        self,
        scores_data: Any,
        question: Optional[Dict[str, Any]],
    ) -> Dict[str, float]:
        if not question or not isinstance(scores_data, dict):
            return {}
        filtered: Dict[str, float] = {}
        for tag in list(question.get("tags_a_evaluar") or []):
            if tag not in scores_data:
                continue
            try:
                value = float(scores_data[tag])
            except (TypeError, ValueError):
                continue
            value = max(1.0, min(10.0, value))
            filtered[str(tag)] = value
        return filtered

    def _question_payload(self, question: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        if not question:
            return None
        return {
            "id": question.get("id"),
            "pregunta": question.get("pregunta"),
            "tags_a_evaluar": list(question.get("tags_a_evaluar") or []),
        }

    def _get_question(self, index: Optional[int]) -> Optional[Dict[str, Any]]:
        if index is None:
            return None
        if index < 0 or index >= len(self.questions):
            return None
        return self.questions[index]

    def _append_to_memory(self, state: ConversationState, response: str) -> None:
        try:
            session_id = state.get("id_conversacion")
            if not session_id or not response:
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

    def _build_completion_message(self) -> str:
        return (
            "Genial, con eso ya tengo toda la info que necesitaba. "
            "Dame un momento y te cuento lo que veo para vos."
        )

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

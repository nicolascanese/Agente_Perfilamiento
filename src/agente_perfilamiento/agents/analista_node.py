"""Analista node computing vector similarities for Agente_Perfilamiento."""
import json
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional
import numpy as np
from agente_perfilamiento.agents.base_agent import BaseAgent
from agente_perfilamiento.domain.models.conversation_state import (
    ConversationState,
    apply_state_defaults,
)
from agente_perfilamiento.infrastructure.config.settings import settings
class AnalistaAgent(BaseAgent):
    """Generates career recommendations from accumulated scores."""
    def __init__(self, carreras_path: Optional[Path] = None) -> None:
        super().__init__("analista_agent")
        data_root = Path(settings.data_dir)
        default_path = carreras_path or (data_root / "Documentos" / "carreras_academy.json")
        self.carreras_catalogo = self._load_carreras(default_path)
    def get_tools(self) -> List[Any]:  # type: ignore[override]
        return []
    def get_fallback_response(self) -> str:
        return "No pude calcular recomendaciones en este momento."
    def process(self, state: ConversationState) -> ConversationState:
        self.logger.info("Processing analista node")
        state = apply_state_defaults(state)
        puntuaciones = state.get("puntuaciones_acumuladas") or []
        aggregated = self._agrupar_puntuaciones(puntuaciones)
        vector_usuario = self._calcular_vector_usuario(aggregated)
        top_recomendaciones: List[Dict[str, Any]] = []
        if vector_usuario:
            top_recomendaciones = self._calcular_recomendaciones(vector_usuario)
        analysis_path: Optional[str] = None
        if vector_usuario or top_recomendaciones:
            analysis_payload = self._build_analysis_payload(
                state=state,
                vector_usuario=vector_usuario,
                top_recomendaciones=top_recomendaciones,
                puntuaciones=puntuaciones,
            )
            analysis_path = self._persist_analysis(analysis_payload)
        response = self._formatear_respuesta(top_recomendaciones)
        messages: List[Dict[str, str]] = list(state.get("mensajes_previos") or [])
        messages.append({"role": "assistant", "content": response})
        return {
            **state,
            "mensajes_previos": messages,
            "evaluation_complete": True,
            "agent_recommendations": response,
            "ready_for_analysis": False,
            "vector_usuario": vector_usuario or None,
            "top_carreras_recomendadas": top_recomendaciones or None,
            "analysis_result_path": analysis_path,
            "next_node": None,
        }
    def _agrupar_puntuaciones(self, puntuaciones: List[Dict[str, Any]]) -> Dict[str, List[float]]:
        agrupado: Dict[str, List[float]] = {}
        for registro in puntuaciones:
            if not isinstance(registro, dict):
                continue
            items = registro.items()
            if "scores" in registro and isinstance(registro["scores"], dict):
                items = registro["scores"].items()
            for tag, valor in items:
                if tag == "question_id":
                    continue
                try:
                    numero = float(valor)
                except (TypeError, ValueError):
                    continue
                agrupado.setdefault(tag, []).append(numero)
        return agrupado
    def _calcular_vector_usuario(self, agrupado: Dict[str, List[float]]) -> Dict[str, float]:
        vector: Dict[str, float] = {}
        for tag, valores in agrupado.items():
            if not valores:
                continue
            promedio = float(np.mean(valores))
            vector[tag] = promedio
        return vector
    def _calcular_recomendaciones(self, vector_usuario: Dict[str, float]) -> List[Dict[str, Any]]:
        recomendaciones: List[Dict[str, Any]] = []
        for carrera in self.carreras_catalogo:
            nombre = carrera.get("carrera")
            vector_carrera = carrera.get("vector") or {}
            if not isinstance(vector_carrera, dict) or not nombre:
                continue
            vector_carrera_float = {k: float(v) for k, v in vector_carrera.items()}
            similitud = self._similitud_coseno(vector_usuario, vector_carrera_float)
            score = max(similitud, 0.0) * 100.0
            recomendaciones.append({
                "carrera": nombre,
                "score": score,
            })
        recomendaciones.sort(key=lambda item: item["score"], reverse=True)
        return recomendaciones[:3]
    def _similitud_coseno(
        self,
        usuario: Dict[str, float],
        carrera: Dict[str, float],
    ) -> float:
        if not usuario or not carrera:
            return 0.0
        tags = sorted(set(usuario.keys()) | set(carrera.keys()))
        if not tags:
            return 0.0
        usuario_vec = np.array([usuario.get(tag, 0.0) for tag in tags], dtype=float)
        carrera_vec = np.array([carrera.get(tag, 0.0) for tag in tags], dtype=float)
        usuario_norm = np.linalg.norm(usuario_vec)
        carrera_norm = np.linalg.norm(carrera_vec)
        if usuario_norm == 0.0 or carrera_norm == 0.0:
            return 0.0
        return float(np.dot(usuario_vec, carrera_vec) / (usuario_norm * carrera_norm))
    def _formatear_respuesta(self, recomendaciones: List[Dict[str, Any]]) -> str:
        if not recomendaciones:
            return "No pude generar recomendaciones con la informacion disponible."
        lineas = ["Top carreras sugeridas:"]
        for indice, recomendacion in enumerate(recomendaciones, start=1):
            lineas.append(
                f"{indice}. {recomendacion['carrera']} - {recomendacion['score']:.1f}% de afinidad"
            )
        return "\n".join(lineas)
    def _build_analysis_payload(
        self,
        state: ConversationState,
        vector_usuario: Dict[str, float],
        top_recomendaciones: List[Dict[str, Any]],
        puntuaciones: List[Dict[str, Any]],
    ) -> Dict[str, Any]:
        return {
            "id_user": state.get("id_user"),
            "session_id": state.get("id_conversacion"),
            "created_at": datetime.utcnow().isoformat(),
            "vector_usuario": vector_usuario,
            "top_carreras": top_recomendaciones,
            "puntuaciones": puntuaciones,
            "interview_summary_path": state.get("interview_summary_path"),
        }
    def _persist_analysis(self, payload: Dict[str, Any]) -> str:
        base_dir = Path(settings.data_dir) / "analisis"
        base_dir.mkdir(parents=True, exist_ok=True)
        user_id = payload.get("id_user") or "unknown"
        session_id = payload.get("session_id") or "session"
        timestamp = datetime.utcnow().strftime("%Y%m%d%H%M%S")
        filename = f"{user_id}_{session_id}_{timestamp}_analysis.json"
        path = base_dir / filename
        with path.open("w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2)
        return str(path)
    def _load_carreras(self, path: Path) -> List[Dict[str, Any]]:
        try:
            with path.open("r", encoding="utf-8") as handle:
                data = json.load(handle)
            if not isinstance(data, list):
                raise ValueError("Career catalog must be a list")
            return data
        except Exception as exc:  # pragma: no cover - defensive
            self.logger.error("Failed to load careers from %s: %s", path, exc)
            return []
analista_agent = AnalistaAgent()
def analista_node(state: ConversationState) -> ConversationState:
    return analista_agent.process(state)

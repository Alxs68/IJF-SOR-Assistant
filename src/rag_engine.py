import os
import sys
import urllib.request
import urllib.error
from typing import Optional, Dict, Any, Tuple

# Fix Windows cp1252 encoding for print statements with Unicode
if sys.stdout.encoding != 'utf-8':
    sys.stdout.reconfigure(encoding='utf-8')
if sys.stderr.encoding != 'utf-8':
    sys.stderr.reconfigure(encoding='utf-8')

# Carga de variables de entorno administrada externamente por systemd en producción
# o por load_dotenv() en app.py en desarrollo local.

# Import our components
from graph_manager import KnowledgeGraph
from vector_store import VectorStore
from citation_resolver import format_citations
from corpus_config import get_active_corpus_config, EDITION_2026_08
from ada_assistant import ArbitrationDecisionAssistant, VISIBLE_FIELDS
from answer_presentation import used_passage_ids
from llm_provider import MultiProviderLLMManager
from src.data_context import DataContext

def cited_traceability(retrieved_data, answer, structured_answer=None):
    """Trazabilidad final: solo los pasajes recuperados que el texto final de la respuesta cita, en orden de cita.

    RRE y ADA pueden recuperar mas pasajes (excepciones, prohibiciones, remisiones) para razonar; ese contexto no se
    toca. Lo que se muestra como trazabilidad son los identificadores [SOR-...] presentes en el texto visible final
    (respuesta plana y campos visibles de la respuesta estructurada, despues del DIG). Un identificador citado que no
    se recupero no aparece: no esta respaldado. Sin citas en el texto, la lista queda vacia.
    """
    texts = [answer]
    if isinstance(structured_answer, dict):
        texts.extend(structured_answer.get(field) for field in VISIBLE_FIELDS)
    by_id = {}
    for item in retrieved_data or []:
        by_id.setdefault(item.get("id_conocimiento"), item)
    return [by_id[pid] for pid in used_passage_ids(texts) if pid in by_id]


class RagEngine:
    """Orchestrates RRE / ADA for SOR 2026-08 and maintains isolated legacy fallback for 2026-01."""

    def __init__(self, brain_dir, allow_degraded: bool | None = None, llm_manager: Optional[MultiProviderLLMManager] = None, data_context: Optional[DataContext] = None):
        self.brain_dir = brain_dir
        self.data_context = data_context
        self.allow_degraded = allow_degraded
        self.llm_manager = llm_manager or MultiProviderLLMManager()

        # Load active edition config
        self.config = get_active_corpus_config()
        self.is_2026_08 = (self.config.get("source_id") == "SOR-2026-08-14-ENG")

        # Load API key (for legacy backwards-compatibility)
        self.api_key = self.llm_manager.gemini_api_key

        # KnowledgeGraph and VectorStore instances (initialized conditionally)
        self.kg = KnowledgeGraph()
        self.vs = None

        # RRE / ADA Active Architecture initialization for 2026-08
        self.ada = None
        if self.is_2026_08:
            ada_base = os.path.join(brain_dir, self.config.get("data_dir", "data/processed/rebuild_2026_08"))
            self.ada = ArbitrationDecisionAssistant(base_dir=ada_base, allow_degraded=allow_degraded, llm_manager=self.llm_manager, data_context=data_context)
            self.rre = self.ada.rre

        # Paths based on active edition
        if self.is_2026_08:
            self.passages_path = os.path.join(brain_dir, self.config["passages_file"])
            self.graph_path = os.path.join(brain_dir, self.config["graph_file"])
            self.vector_path = os.path.join(brain_dir, self.config["vector_file"])
        else:
            self.graph_path = os.path.join(brain_dir, self.config["graph_file"])
            self.vector_path = os.path.join(brain_dir, self.config["vector_file"])

        # Load resources
        self.load_resources()

    def load_resources(self):
        """Loads KnowledgeGraph from official candidate 2026-08 and verifies exclusivity."""
        print(f"[LOG] [RAG Engine] Activando Corpus Oficial Único Vigente: {self.config['version_label']}")
        if not os.path.exists(self.passages_path) or not os.path.exists(self.graph_path):
            raise FileNotFoundError(f"Artefactos oficiales de agosto 2026 no encontrados en {self.config['data_dir']}")

        # Mismo contexto que ADA/RRE: pasajes y grafo se leen una sola vez
        self.data_context = DataContext.resolve(self.passages_path, self.graph_path, self.data_context)
        self.kg = self.data_context.knowledge_graph
        print(f"[LOG] [RAG Engine] Grafo oficial cargado para inspección UI ({len(self.kg.nodes)} nodos).")
        print(f"[LOG] [RAG Engine] Recuperación activa delegada íntegramente a RRE (Híbrido Denso 384d + Sparse + RRF).")
        return

    def retrieve_context(self, query, k=5, min_score=None, depth=1):
        """Retrieves semantic hits and expands context using graph relations, prioritizing direct evidence."""
        if min_score is None:
            min_score = self.config.get("min_relevance_score", 0.10)

        # 1. Semantic Search (Evidencia directa clasificada por ranking)
        semantic_hits = self.vs.search(query, k=k, api_key=self.api_key)
        valid_hits = [hit for hit in semantic_hits if hit['score'] >= min_score]

        # Abstención si no hay evidencia directa suficiente
        if not valid_hits:
            return "", []

        seed_ids = [hit['id_conocimiento'] for hit in valid_hits]

        # 2. Graph Expansion (Acotada a los vecinos de las mejores semillas)
        expanded_ids = set()
        if depth > 0:
            for seed in seed_ids:
                neighbors = self.kg.get_neighbors(seed)
                for n in neighbors:
                    dest = n['id_destino']
                    if dest not in seed_ids:
                        expanded_ids.add(dest)

        # 3. Context Assembly priorizando evidencia directa primero, luego contexto adicional
        retrieved_kuns = []
        # A. Semillas directas en orden de relevancia
        for hit in valid_hits:
            kun_data = self.kg.get_kun(hit['id_conocimiento'])
            if kun_data:
                kd = dict(kun_data)
                kd['relevance_score'] = hit['score']
                kd['is_seed'] = True
                retrieved_kuns.append(kd)

        # B. Vecinos del grafo como contexto de soporte complementario (máximo 2 adicionales)
        for kun_id in sorted(expanded_ids)[:2]:
            kun_data = self.kg.get_kun(kun_id)
            if kun_data:
                kd = dict(kun_data)
                kd['relevance_score'] = 0.0
                kd['is_seed'] = False
                retrieved_kuns.append(kd)

        # 4. Formulate markdown context text
        context_parts = []
        for kun in retrieved_kuns:
            context_parts.append(
                f"### {kun['id_conocimiento']}: {kun['titulo']} (Tipo: {kun['tipo']})\n"
                f"* **Fuente:** {kun['fuente_origen']} - {kun.get('referencia_especifica', 'Reglamento oficial')}\n"
                f"* **Texto Oficial:** {kun['contenido_traduccion']}\n"
                f"* **Interpretación Oficial:** {kun['interpretacion']}\n"
            )

        context_text = "\n".join(context_parts)
        return context_text, retrieved_kuns

    def call_gemini_api(self, prompt):
        """Calls active LLM provider via multi-provider manager with fallback (zero-dependency)."""
        print(f"[LOG] [LLM Provider Client] Delegando llamada al MultiProviderLLMManager...")
        answer, meta = self.llm_manager.generate_with_fallback(prompt)
        if meta.get("fallback_triggered"):
            print(f"[LOG] [LLM Provider Client] Fallback activado: {meta.get('fallback_reason')}")
        if answer:
            print(f"[LOG] [LLM Provider Client] Respuesta generada exitosamente con {meta.get('successful_provider')} ({meta.get('successful_model')}).")
            return answer
        print(f"[LOG] [LLM Provider Client] Ningún proveedor LLM externo pudo completar la solicitud.")
        return None

    def query(self, user_query, k=5, min_score=None, language: Optional[str] = None):
        """Runs the active ADA / RRE reasoning flow for 2026-08 or legacy fallback for 2026-01."""
        print(f"\n[LOG] [RAG Flow] --- INICIO DE CONSULTA ---")
        print(f"[LOG] [RAG Flow] Consulta recibida: '{user_query}'")

        # 1. Active Architecture: Arbitration Decision Assistant (ADA) + Reasoning Retrieval Engine (RRE)
        if self.is_2026_08 and self.ada is not None:
            ada_res = self.ada.analyze_situation(user_query, top_k=k, language=language)

            # Adaptar a contrato compatible con UI
            retrieved_data = []
            for ev in ada_res.get("evidence", []):
                retrieved_data.append({
                    "id_conocimiento": ev["passage_id"],
                    "titulo": ev["title"],
                    "tipo": "REG",
                    "fuente_origen": "SOR-2026-08-14-ENG",
                    "referencia_especifica": f"Art. {ev.get('article_id')} (Pág. {ev.get('page')})",
                    "contenido_traduccion": ev.get("text_original", ""),
                    "interpretacion": f"Capítulo: {ev.get('title')}",
                    "article_id": ev.get("article_id"),
                    "pdf_page_index": ev.get("page"),
                    "source_url": ev.get("source_url")
                })
            for rel in ada_res.get("related_passages", []):
                retrieved_data.append({
                    "id_conocimiento": rel["passage_id"],
                    "titulo": rel["title"],
                    "tipo": "REG",
                    "fuente_origen": "SOR-2026-08-14-ENG",
                    "referencia_especifica": f"Art. {rel.get('article_id')} (Pág. {rel.get('page')})",
                    "contenido_traduccion": rel.get("text_original", ""),
                    "interpretacion": f"Referencia Cruzada: {rel.get('relation')}",
                    "article_id": rel.get("article_id"),
                    "pdf_page_index": rel.get("page"),
                    "source_url": rel.get("source_url")
                })

            # Mantener coherencia del contrato UI: IDs y registros incluyen evidencias directas y relacionadas.
            retrieved_ids = [item["id_conocimiento"] for item in retrieved_data]
            print(f"[LOG] [ADA/RRE Flow] Estado: {ada_res['status']} | Evidencias RRE: {retrieved_ids}")

            print(f"[LOG] [RAG Flow] --- FIN DE CONSULTA (ADA/RRE) ---")
            return {
                'query': user_query,
                'answer': ada_res['analysis'],
                'structured_answer': ada_res.get('structured_answer'),
                'retrieved_kuns': retrieved_ids,
                'retrieved_kuns_data': retrieved_data,
                # Pasajes citados en la respuesta final (trazabilidad visible); retrieved_kuns_data conserva todo.
                'traceability_kuns_data': cited_traceability(retrieved_data, ada_res['analysis'],
                                                             ada_res.get('structured_answer')),
                'context': "",
                'rre_operating_mode': ada_res.get('rre_operating_mode', 'HYBRID'),
                'degradation_reason': ada_res.get('degradation_reason'),
                'source_sha256_verified': ada_res.get('source_sha256_verified', False),
                'certified_bundle': ada_res.get('certified_bundle'),
                'llm_meta': ada_res.get('llm_meta', {}),
                'token_usage': ada_res.get('token_usage', ada_res.get('llm_meta', {}).get('token_usage', {'prompt_tokens': 0, 'completion_tokens': 0, 'total_tokens': 0})),
                # Estado y origen reales del flujo (la interfaz no debe deducirlos del contenido).
                'status': ada_res.get('status'),
                'mode': ada_res.get('mode'),
                'response_origin': ada_res.get('response_origin'),
                # M9c/M9d: contexto auxiliar Padre-Hijo (Guia nivel 2, complementarios nivel 3) para las pildoras.
                'auxiliary_context': ada_res.get('auxiliary_context', []),
                'decision_integrity': {k: (ada_res.get('decision_integrity') or {}).get(k)
                                       for k in ('decision', 'failed_checks', 'version', 'pruning', 'partial')}
                                      if ada_res.get('decision_integrity') else None,
            }

        # 2. Legacy RAG Flow for 2026-01
        context_text, retrieved_kuns = self.retrieve_context(user_query, k=k, min_score=min_score)

        # Abstención estricta cuando no hay evidencia recuperada
        if not retrieved_kuns:
            print("[LOG] [RAG Flow] Abstención: sin evidencia normativa suficiente.")
            return {
                'query': user_query,
                'answer': (
                    "Lo siento, no tengo esa información certificada en mi base de datos normativa vigente "
                    f"({self.config['version_label']})."
                ),
                'retrieved_kuns': [],
                'retrieved_kuns_data': [],
                'context': ""
            }

        kun_ids = [k['id_conocimiento'] for k in retrieved_kuns]
        print(f"[LOG] [RAG Flow] Recuperación de pasajes/KUNs exitosa: {kun_ids}")

        # Construct Prompt
        prompt = (
            "Eres el asistente oficial del reglamento de la Federación Internacional de Judo (IJF SOR Assistant).\n"
            f"Edición oficial activa: {self.config['version_label']}.\n"
            "Tu misión es responder la pregunta del usuario utilizando exclusivamente la base de conocimiento oficial adjunta.\n\n"
            "--- CONTEXTO DE PASAJES NORMATIVOS --- \n"
            f"{context_text}\n"
            "--------------------------------------------------\n\n"
            "Instrucciones estrictas:\n"
            "1. Responde de forma clara y profesional en base al contexto provisto.\n"
            "2. Cita siempre los identificadores oficiales (ej. [SOR-2026-08-P188-S212] o [KUN-xxxx]) y sus referencias (ej. SOR Art. 18.1.4, Pág. 188).\n"
            "3. Si la respuesta no está contenida en el contexto, indica explícitamente: 'Lo siento, no tengo esa información certificada en mi base de datos'. No inventes ni supongas nada.\n\n"
            f"Pregunta del usuario: {user_query}\n"
            "Respuesta:"
        )
        print(f"[LOG] [RAG Flow] Prompt construido ({len(prompt)} caracteres).")

        # Call API or fallback to mock offline response
        answer = self.call_gemini_api(prompt)

        if not answer:
            print(f"[LOG] [RAG Flow] Fallback: Activando MODO OFFLINE/LOCAL por ausencia de API externa.")
            answer = self._generate_mock_answer(user_query, retrieved_kuns)
        else:
            print(f"[LOG] [RAG Flow] Respuesta del modelo lista para enviarse.")

        # Formatear citas
        formatted_answer = format_citations(answer, retrieved_kuns)

        print(f"[LOG] [RAG Flow] --- FIN DE CONSULTA ---")
        return {
            'query': user_query,
            'answer': formatted_answer,
            'retrieved_kuns': kun_ids,
            'retrieved_kuns_data': retrieved_kuns,
            'context': context_text
        }

    def _generate_mock_answer(self, query, kuns):
        """Generates a clean, user-friendly offline mock answer showing exact normative text without hallucination."""
        if not kuns:
            return (
                "⚠️ **Sin Conexión / Modo Offline**\n\n"
                "Lo siento, no he encontrado ninguna regla en mi base de datos que coincida con tu pregunta."
            )

        ans = (
            f"🔌 **Asistente en Modo Local (Sin Conexión) — Fuente: {self.config['version_label']}**\n\n"
            "*(Respuesta directa desde los pasajes normativos certificados de la base local, sin síntesis externa por IA)*\n\n"
        )

        for k in kuns:
            ans += f"### 🥋 [{k['id_conocimiento']}] {k['titulo']}\n"
            ans += f"* **Referencia Oficial:** {k['fuente_origen']} — {k.get('referencia_especifica', 'SOR Oficial')}\n"
            ans += f"> **Texto Normativo Original (Inglés):**\n"
            # Limitar a los primeros 600 caracteres para legibilidad limpia
            raw_t = k['contenido_traduccion'].strip()
            display_t = (raw_t[:600] + '...') if len(raw_t) > 600 else raw_t
            ans += f"> {display_t}\n\n"
            ans += "---\n\n"

        ans += "💡 *Consejo: Para obtener respuestas sintetizadas interactivamente por IA, active su conexión y configure `GEMINI_API_KEY`.*"
        return ans

if __name__ == '__main__':
    brain_path = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    engine = RagEngine(brain_path)

    test_query = "defensa de cabeza hansoku-make"
    print(f"Querying: '{test_query}'")
    res = engine.query(test_query)
    print("--- ANSWER ---")
    print(res['answer'])
    print("--- RETRIEVED KUNs ---")
    print(res['retrieved_kuns'])

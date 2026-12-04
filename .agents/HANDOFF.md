# Bitácora de traspaso

## 2026-12-04: inicio

- **M1 cerrada** en `refactor/m1-descomposicion-consultas` (commit `c0c8ae3`):
  - una sola llamada al modelo económico, con esquema propio, sustituye a la traducción y devuelve las subconsultas atómicas en español y en inglés técnico;
  - la validación admite magnitudes técnicas y rechaza los localizadores inventados;
  - hay un respaldo estructural por interrogantes;
  - interruptor `ADA_QUERY_DECOMPOSITION=1`, desactivado por defecto;
  - pytest sin `test_voice_field_lookup`: 1081 pasan, 0 fallan.
- **Rama activa:** `refactor/m2-recuperacion-paralela`, creada desde M1.
- **Siguiente paso:** M2, recuperación paralela, presupuesto dinámico y deduplicación en cascada.

## 2026-12-04: M2 cerrada

- **Rama:** `refactor/m2-recuperacion-paralela`, creada desde M1. Interruptor `ADA_QUERY_DECOMPOSITION=1`; sin él, el flujo es el anterior.
- **`src/rre_engine.py`:**
  - `multi_event_budget(n)`: `k = max(2, ceil(10/n))`, `total = min(12, max(10, 2n))`;
  - `retrieve_multi_event(..., balanced_budget=True, sub_ids=...)`: la consulta global se busca primero y sola; después, las subconsultas en paralelo (`RRE_MULTI_EVENT_WORKERS`, 1..3, 3 por defecto);
  - la selección es por turnos con deduplicación en cascada: ID, similitud ≥ 0.85, par artículo y página;
  - cada pasaje lleva `matched_sub_ids`, que incluye las subconsultas cubiertas por un duplicado;
  - los relacionados no repiten ningún pasaje seleccionado;
  - en `multi_event`: `budget`, `coverage`, `uncovered_sub_ids`, `dedup_dropped` y `subquery_errors`.
- **`src/ada_assistant.py`:** en la ruta de la descomposición, el paquete se entrega tal cual al generador y al verificador:
  - sin `_preserve_clause_evidence` ni `_budget_multi_event_evidence`, para no dejar ninguna subconsulta sin pasaje;
  - relacionados solo hasta el tope de 12.
- **Tests nuevos:** `tests/test_multi_event_budget.py` (26). pytest sin `test_voice_field_lookup`: 1107 pasan, 0 fallan.
- **R@5 en DEV** (solo `dev.jsonl`, sin abrir `test_sealed`; interruptores RRE de `docker-compose.yml`): **0.806**. Resultado en `data/eval/m2_recuperacion_2026_12_04/resultados.json`.
  - Ninguna consulta DEV tiene 2 o más interrogantes, así que la ruta M2 no cambia ningún paquete DEV; la descomposición por LLM no se puede medir sin Gemini.
  - Sin `RRE_CHANNEL_CHAMPIONS=1` sale 0.758, igual que antes de M2.
- **Pendiente:**
  - el re-ensamblado (`extra_related`) puede añadir pasajes que pidió el DIG por encima del tope de 12;
  - si `RRE_ENABLE_SHADOW_MODE_MULTISOURCE` se activa, su inicialización diferida es la única no protegida frente a hilos, porque la consulta global se ejecuta antes.
- **Siguiente paso:** M3, síntesis con `sub_answers` y verificador por subconsulta (`SIN_RESPALDO`).

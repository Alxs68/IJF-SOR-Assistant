# Misión 9: canal de unidades v2 (`RRE_UNIT_RETRIEVAL`) frente a la línea base

Datos solo de desarrollo; `test_sealed` no se abre. Sin LLM. Script: `experiments/unidades_v2_2026/benchmark_dev.py`.
Resultados completos: `results_dev.json` (reglas temáticas activas, como en producción) y
`results_dev_sin_topic_boosts.json` (`RRE_TOPIC_BOOSTS=0`).

- **A**: benchmark_v2, split dev. Tiene 41 preguntas, 31 de ellas respondibles. Métricas sobre `RRE.retrieve(top10)`.
- **B**: `scripts/eval_rre_retrieval.py`. Tiene 18 preguntas respondibles con localizador de página o artículo (incluye head diving y defensa con la cabeza) y 5 fuera de dominio (OOD). Métricas sobre `retrieve(top5)`.
- **Latencia**: tiempo de `retrieve()` por consulta, en ms.

## Matriz precalculada
- `unit_dense_embeddings.npy`: 711 × 384, float32, normalizada, generada con PyTorch.
- Equivalencia con ONNX: coseno mínimo 0,9999999.
- `UnitRetrievalIndex` la carga desde disco en 0,11–0,23 s, sin modelo denso.
- La matriz se invalida si cambian `units.jsonl` o `search_windows.jsonl`. Los hashes se calculan con finales de línea LF.

## Producción (reglas temáticas activas)
| Variante | A R@5 | A MRR@10 | A P@1 | B hit@5 | B MRR@5 | B P@1 | OOD | lat p50 / p95 |
|---|---|---|---|---|---|---|---|---|
| BASE (canal desactivado) | 0,774 | **0,527** | **0,387** | 1,000 | 0,935 | 0,889 | 5/5 | **40 / 55** |
| UNIT (remisión 0,5 · excepción 1,10) | 0,774 | 0,515 | 0,355 | 1,000 | 0,935 | 0,889 | 5/5 | 71 / 100 |
| UNIT sin remisión | 0,774 | 0,512 | 0,355 | 1,000 | 0,935 | 0,889 | 5/5 | 73 / 118 |
| UNIT sin excepción | 0,774 | 0,499 | 0,323 | 1,000 | 0,935 | 0,889 | 5/5 | 56 / 75 |
| UNIT sin impulsos | 0,774 | 0,495 | 0,323 | 1,000 | 0,935 | 0,889 | 5/5 | 56 / 87 |

## Sin reglas temáticas (`RRE_TOPIC_BOOSTS=0`)
| Variante | A R@5 | A MRR@10 | A P@1 | B hit@5 | B MRR@5 | B P@1 | lat p50 |
|---|---|---|---|---|---|---|---|
| BASE | 0,742 | **0,570** | **0,452** | 0,722 | 0,588 | 0,500 | 33 |
| UNIT | 0,742 | 0,559 | 0,419 | 0,722 | **0,653** | **0,611** | 60 |
| UNIT sin remisión | 0,742 | 0,555 | 0,419 | 0,722 | 0,653 | 0,611 | 63 |
| UNIT sin excepción | 0,742 | 0,543 | 0,387 | 0,722 | 0,653 | 0,611 | 61 |
| UNIT sin impulsos | 0,742 | 0,539 | 0,387 | 0,722 | 0,653 | 0,611 | 59 |

## Lectura
- **Cobertura:** el canal de unidades no cambia R@5 ni hit@5 en ninguno de los dos escenarios.
- **Ordenación en A:** empeora un poco (MRR −0,011 y P@1 −0,032 en producción). En las 31 preguntas, 1 posición de P@1 vale 0,032.
  - Mejoran 4 preguntas: B2-REF-005 (de 0,5 a 1,0), B2-MLG-003, B2-MUL-004 y B2-SCO-014.
  - Empeoran 2: B2-DIR-008 (de 1,0 a 0,25) y B2-SCO-022 (de 1,0 a 0,5).
- **Ordenación en B:** con reglas temáticas no cambia, porque las reglas escritas a mano dominan la ordenación final. Sin ellas, mejora (MRR de 0,588 a 0,653 y P@1 de 0,50 a 0,61).
- **Impulso por remisión (0,5):** aporta casi nada (+0,004 de MRR en A, 0 en B) y mete ruido en el ranking de unidades.
  - Con "head diving hansoku-make", la primera unidad es 2.7.1 (equipos), que llega por una remisión desde un formulario del apéndice F.
  - El top-5 de pasajes no cambia porque las reglas temáticas lo fijan.
  - Con "How is head diving penalised?" trae Article 18.1.4 (apoyo de cabeza en cadetes), que es pertinente.
- **Impulso por excepción (1,10):** es el único que ayuda de forma consistente en A (+0,016 de MRR y +0,032 de P@1 frente a no usarlo). No afecta a B.
- **Latencia:** el canal añade unos 30 ms por consulta en p50, porque calcula 1–2 embeddings más y hace el producto contra 711 documentos.
- **Tamaño de la muestra:** las diferencias son de 1 o 2 preguntas, sin significación estadística.

## Recomendación
- Mantener `RRE_UNIT_RETRIEVAL=0` en producción: no mejora la línea base actual y añade latencia.
- El canal sí tiene valor como sustituto de las reglas temáticas escritas a mano cuando se retiren (escenario B sin reglas).
- Si se sigue con él, quitar la propagación por remisión o limitarla a remisiones explícitas `Article`/`Section` (sin apéndices ni formularios), y mantener el impulso por excepción.

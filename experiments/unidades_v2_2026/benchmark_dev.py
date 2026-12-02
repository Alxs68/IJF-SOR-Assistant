"""Mision 9: canal de unidades article_units_v2 (RRE_UNIT_RETRIEVAL) frente a la linea base, solo con datos de DESARROLLO.

Sin LLM (ADA._call_llm anulado, claves vacias), sin escribir en el corpus ni en los indices. No abre test_sealed: el
split dev se lee directamente de data/eval/benchmark_v2/splits/dev.jsonl (load_items comprueba el hash de test_sealed
leyendo el archivo, por eso no se usa).

Conjuntos:
  A. benchmark_v2 dev (41 preguntas): metricas de scripts/eval_benchmark_v2_retrieval.py (score/agg): R@k, MRR@10,
     P@1 sobre RRE.retrieve(top10) de la proyeccion ADA, y bundle de ADA.analyze_situation(top5).
  B. scripts/eval_rre_retrieval.py (18 respondibles con localizadores de pagina/articulo, incluidos head diving y
     defensa con la cabeza, + 5 OOD): hit@5, MRR@5 y P@1 sobre RRE.retrieve(top5).
Variantes (mismo motor; el canal se quita poniendo unit_index=None, identico a RRE_UNIT_RETRIEVAL=0):
  BASE, UNIT (remision 0.5, excepcion 1.10), UNIT_SIN_REMISION, UNIT_SIN_EXCEPCION, UNIT_SIN_IMPULSOS.

Uso: python experiments/unidades_v2_2026/benchmark_dev.py   (escribe results_dev.json junto a este script)
     RRE_TOPIC_BOOSTS=0 python experiments/unidades_v2_2026/benchmark_dev.py  (results_dev_sin_topic_boosts.json)
"""
import json
import os
import sys
import time
from statistics import mean, median

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path[:0] = [ROOT, os.path.join(ROOT, "src"), os.path.join(ROOT, "scripts")]
for _k in ("GEMINI_API_KEY", "GOOGLE_API_KEY", "GROQ_API_KEY"):
    os.environ[_k] = ""
os.environ.setdefault("IJF_SOR_EDITION", "2026-08")
os.environ["RRE_UNIT_RETRIEVAL"] = "1"

import eval_benchmark_v2_retrieval as bench_v2  # noqa: E402
import eval_rre_retrieval as bench_d  # noqa: E402
import rre_engine  # noqa: E402
from ada_assistant import ArbitrationDecisionAssistant  # noqa: E402

DEV = os.path.join(ROOT, "data", "eval", "benchmark_v2", "splits", "dev.jsonl")
# RRE_TOPIC_BOOSTS=0 (reglas tematicas desactivadas) se guarda aparte para no mezclar escenarios.
OUT = os.path.join(HERE, "results_dev.json" if os.environ.get("RRE_TOPIC_BOOSTS", "1").strip() != "0"
                   else "results_dev_sin_topic_boosts.json")
VARIANTS = {
    "BASE": None,
    "UNIT": (0.5, 1.10),
    "UNIT_SIN_REMISION": (0.0, 1.10),
    "UNIT_SIN_EXCEPCION": (0.5, 1.0),
    "UNIT_SIN_IMPULSOS": (0.0, 1.0),
}
PROBES = ["How is head diving penalised?", "head diving hansoku-make", "¿Se permite la defensa con la cabeza?"]


def pct(xs, q):
    xs = sorted(xs)
    return round(xs[min(len(xs) - 1, int(round(q * (len(xs) - 1))))], 1) if xs else None


def set_variant(ada, unit_index, params):
    ada.rre.unit_index = None if params is None else unit_index
    if params is not None:
        rre_engine.UNIT_REF_PROPAGATION, rre_engine.UNIT_EXCEPTION_BONUS = params


def run_benchmark_v2(ada, items):
    rows, lat = [], []
    for it in items:
        proj = ada._translate_to_technical_english(it["text"])
        t0 = time.perf_counter()
        res = ada.rre.retrieve(proj, top_k=10, expand_graph=False, domain_query=it["text"])
        lat.append((time.perf_counter() - t0) * 1000)
        st = res.get("status")
        ranked = [e["passage_id"] for e in res.get("evidence", [])] if st == "SUCCESS" else []
        out = ada.analyze_situation(it["text"], top_k=5)
        bundle = list(dict.fromkeys(e.get("passage_id") for e in (out.get("evidence") or []) +
                                    (out.get("related_passages") or [])))
        row = bench_v2.score(it, ranked, bundle, st)
        row["latency_ms"] = round((time.perf_counter() - t0) * 1000, 1)  # retrieve + analyze_situation (sin LLM)
        rows.append(row)
    groups = {"global": rows}
    for r in rows:
        groups.setdefault(f"category={r['category']}", []).append(r)
    return rows, {g: bench_v2.agg(rs) for g, rs in sorted(groups.items())}, lat


def run_benchmark_d(ada):
    rows, lat = [], []
    for qid, es, _en, pages, arts, need in bench_d.ANSWERABLE:
        proj = ada._translate_to_technical_english(es)
        t0 = time.perf_counter()
        res = ada.rre.retrieve(proj, top_k=bench_d.K, domain_query=es)
        lat.append((time.perf_counter() - t0) * 1000)
        s = bench_d.score(res, pages, arts, need)
        rows.append({"id": qid, "hit@5": s["recall"], "rr": s["rr"], "p@1": s["p1"], "first_rank": s["first_rank"],
                     "top5": [e["passage_id"] for e in res.get("evidence", [])[:5]]})
    ood = []
    for qid, q in bench_d.OOD:
        res = ada.rre.retrieve(ada._translate_to_technical_english(q), top_k=bench_d.K, domain_query=q)
        ood.append({"id": qid, "abstained": res.get("status") != "SUCCESS"})
    summary = {"n": len(rows), "hit@5": round(mean(r["hit@5"] for r in rows), 3),
               "mrr@5": round(mean(r["rr"] for r in rows), 3), "p@1": round(mean(r["p@1"] for r in rows), 3),
               "ood_abstained": f"{sum(o['abstained'] for o in ood)}/{len(ood)}"}
    return rows, summary, lat


def probe(ada, query):
    res = ada.rre.retrieve(ada._translate_to_technical_english(query), top_k=5, domain_query=query)
    units = (ada.rre.last_unit_retrieval or {}).get("units") or []
    return {"top5": [f"{e['passage_id']} ({e.get('article_id')})" for e in res.get("evidence", [])[:5]],
            "top_units": [{"unit_id": u["unit_id"], "label": ada.rre.unit_index.units[u["unit_id"]]["article_label"],
                           "score": round(u["score"], 4), "reasons": u["reasons"]} for u in units[:5]]}


def main():
    with open(DEV, encoding="utf-8") as f:
        items = [json.loads(line) for line in f if line.strip()]
    assert items and all(it["split"] == "dev" for it in items)
    t0 = time.perf_counter()
    ada = ArbitrationDecisionAssistant()
    ada._call_llm = lambda prompt: (None, {})
    init_s = time.perf_counter() - t0
    unit_index = ada.rre.unit_index
    report = {"split": "dev", "rre_topic_boosts": os.environ.get("RRE_TOPIC_BOOSTS", "1"),
              "n_benchmark_v2": len(items), "unit_index": {
        "dense_source": unit_index.dense_source, "docs": len(unit_index.docs), "units": len(unit_index.units)},
        "ada_init_s": round(init_s, 2), "variants": {}}
    defaults = (rre_engine.UNIT_REF_PROPAGATION, rre_engine.UNIT_EXCEPTION_BONUS)
    for name, params in VARIANTS.items():
        set_variant(ada, unit_index, params)
        rows_a, sum_a, lat_a = run_benchmark_v2(ada, items)
        rows_b, sum_b, lat_b = run_benchmark_d(ada)
        lat = lat_a + lat_b
        report["variants"][name] = {
            "params": params, "benchmark_v2_dev": sum_a, "rre_eval_set": sum_b,
            "retrieve_latency_ms": {"p50": pct(lat, 0.5), "p95": pct(lat, 0.95), "mean": round(mean(lat), 1)},
            "per_query_v2": [{k: r.get(k) for k in ("id", "category", "recall@5", "rr", "top10")} for r in rows_a],
            "per_query_d": rows_b,
            "probes": {q: probe(ada, q) for q in PROBES} if params is not None or name == "BASE" else None,
        }
        g = sum_a["global"]
        print(f"{name:20} v2: R@5={g.get('recall@5')} MRR={g.get('mrr@10')} P@1={g.get('p@1')} "
              f"Exc={g.get('exception_recall')} XRef={g.get('crossref_recall')} | D: {sum_b} | "
              f"lat p50={pct(lat, 0.5)} p95={pct(lat, 0.95)} ms", flush=True)
    rre_engine.UNIT_REF_PROPAGATION, rre_engine.UNIT_EXCEPTION_BONUS = defaults
    with open(OUT, "w", encoding="utf-8", newline="\n") as fh:
        json.dump(report, fh, ensure_ascii=False, indent=2)
    print("escrito", OUT)


if __name__ == "__main__":
    main()

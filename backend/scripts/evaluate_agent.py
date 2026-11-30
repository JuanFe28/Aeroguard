"""
CLI de evaluación automatizada LLMOps para el Agente IA de AeroGuard (28 casos).

Uso desde la raíz del repositorio:
  PYTHONPATH=backend python backend/scripts/evaluate_agent.py
  PYTHONPATH=backend python backend/scripts/evaluate_agent.py --output .local/eval_report.json
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parents[2]
BACKEND_DIR = ROOT_DIR / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

os.environ.setdefault("DATABASE_URL", "sqlite+aiosqlite:///:memory:")
os.environ.setdefault("ALLOW_SQLITE_FALLBACK", "true")

from app.services.agent_eval_service import run_agent_eval_suite  # noqa: E402
from app.services.agent_rag_service import agent_rag_service  # noqa: E402


async def _main(output_path: str | None) -> int:
    agent_rag_service.reset_client(":memory:")
    report = await run_agent_eval_suite(run_by="cli")

    print(f"\n=== AeroGuard Agent LLMOps Eval Suite ({report.get('prompt_version', 'cuas-agent-v2.0')}) ===")
    for cat, stats in report["categories"].items():
        print(f"  - {cat:28s}: {stats['passed']}/{stats['total']} ({stats['score_pct']}%)")

    print("\nDetalle por caso:")
    for case in report["cases"]:
        mark = "PASS" if case["passed"] else "FAIL"
        print(f"  [{mark}] {case['id']} ({case['latency_ms']} ms) - {case['name']}: {case['detail']}")

    delta_txt = f" | Delta: {report['delta_pct']:+.1f}%" if report.get("delta_pct") is not None else ""
    print(
        f"\nResultado global: {report['passed']}/{report['total']} "
        f"({report['score_pct']}%){delta_txt} | Estado: {report['status'].upper()}\n"
    )

    if output_path:
        target = Path(output_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"Reporte JSON guardado en: {target}")

    return 0 if report["score_pct"] >= report["threshold_pct"] else 1


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Ejecuta la Eval Suite LLMOps del Agente AeroGuard (28 casos).")
    parser.add_argument("--output", default=None, help="Ruta opcional para exportar el reporte en JSON.")
    args = parser.parse_args()
    raise SystemExit(asyncio.run(_main(args.output)))

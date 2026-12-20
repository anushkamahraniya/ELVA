"""Execution-accuracy benchmark: runs benchmark/questions.json against the demo data.

    python scripts/evaluate.py            # with and without self-correction
"""

import json
import sys
import time
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from config import load_settings  # noqa: E402
from services.database_service import DatabaseService  # noqa: E402
from services.llm_service import LLMError, OpenAILLM  # noqa: E402
from services.sql_generator import TextToSQLEngine  # noqa: E402


def normalize(value):
    if value is None:
        return None
    if isinstance(value, (int, float, Decimal)) and not isinstance(value, bool):
        return round(float(value))
    if isinstance(value, (date, datetime)):
        return str(value)[:10]
    return str(value).strip().lower()


def columns_of(rows: list[tuple]) -> list[list]:
    if not rows:
        return []
    return [sorted((normalize(row[i]) for row in rows), key=repr) for i in range(len(rows[0]))]


def matches(gold: list[tuple], predicted: list[tuple]) -> bool:
    """Same row count, and every gold column appears among the predicted columns (aliases/extra columns ok)."""
    if len(gold) != len(predicted):
        return False
    available = columns_of(predicted)
    for column in columns_of(gold):
        if column not in available:
            return False
        available.remove(column)
    return True


def main() -> None:
    settings = load_settings()
    db = DatabaseService(settings)
    db.initialize()
    db.record_query = lambda **_: None  # keep the benchmark out of the query history
    llm = OpenAILLM(settings.openai_api_key, settings.openai_model, base_url=settings.openai_base_url,
                    timeout_seconds=300)
    questions = json.loads((ROOT / "benchmark" / "questions.json").read_text(encoding="utf-8"))
    gold = {item["q"]: [tuple(r) for r in db.execute_read_only(item["sql"], max_rows=1000,
                                                               timeout_seconds=30).dataframe.itertuples(index=False)]
            for item in questions}

    print(f"Model: {llm.model}  ({len(questions)} questions)\n")
    for label, repairs in [("without self-correction", 0), ("with self-correction", settings.max_repair_attempts)]:
        engine = TextToSQLEngine(db, llm, settings, max_repair_attempts=repairs)
        correct, durations, failures = 0, [], []
        for item in questions:
            start = time.perf_counter()
            try:
                result = engine.ask(item["q"])
                ok = result.status == "success" and result.result is not None and matches(
                    gold[item["q"]], [tuple(r) for r in result.result.dataframe.itertuples(index=False)])
            except LLMError:
                ok = False
            durations.append(time.perf_counter() - start)
            correct += ok
            if not ok:
                failures.append(item["q"])
        durations.sort()
        print(f"{label}: {correct}/{len(questions)} = {correct / len(questions):.0%} execution accuracy, "
              f"median {durations[len(durations) // 2]:.1f}s")
        for question in failures:
            print(f"   x {question}")
        print()


if __name__ == "__main__":
    main()

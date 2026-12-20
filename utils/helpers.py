"""Small, framework-independent helpers."""

from __future__ import annotations

import io
import time
from contextlib import contextmanager
from typing import Iterator

import pandas as pd


@contextmanager
def timer() -> Iterator[dict[str, float]]:
    """Measure elapsed wall-clock time in milliseconds: ``with timer() as t: ...; t["ms"]``."""
    result = {"ms": 0.0}
    start = time.perf_counter()
    try:
        yield result
    finally:
        result["ms"] = (time.perf_counter() - start) * 1000


def format_number(value: float | int | None) -> str:
    """Compact human-readable number: 1234 -> 1.2K, 2500000 -> 2.5M."""
    if value is None:
        return "-"
    value = float(value)
    for threshold, suffix in ((1e9, "B"), (1e6, "M"), (1e3, "K")):
        if abs(value) >= threshold:
            return f"{value / threshold:.1f}{suffix}"
    return f"{value:,.0f}" if value == int(value) else f"{value:,.2f}"


def format_duration(ms: float | None) -> str:
    if ms is None:
        return "-"
    return f"{ms:.0f} ms" if ms < 1000 else f"{ms / 1000:.2f} s"


def dataframe_to_csv_bytes(df: pd.DataFrame) -> bytes:
    return df.to_csv(index=False).encode("utf-8")


def dataframe_to_excel_bytes(df: pd.DataFrame, sheet_name: str = "results") -> bytes:
    """Serialize a DataFrame to .xlsx. Timezone-aware datetimes are made naive (Excel has no tz)."""
    export = df.copy()
    for column in export.columns:
        if isinstance(export[column].dtype, pd.DatetimeTZDtype):
            export[column] = export[column].dt.tz_localize(None)
    buffer = io.BytesIO()
    with pd.ExcelWriter(buffer, engine="openpyxl") as writer:
        export.to_excel(writer, index=False, sheet_name=sheet_name[:31])
    return buffer.getvalue()


def truncate(text: object, length: int = 80) -> str:
    # Values from DataFrames can be NaN/None for missing questions or SQL.
    if not isinstance(text, str) or not text:
        return ""
    text = " ".join(text.split())
    return text if len(text) <= length else text[: length - 1] + "…"

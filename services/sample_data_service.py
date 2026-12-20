"""Load the bundled demo CSVs through the regular upload pipeline."""

from __future__ import annotations

from pathlib import Path

from services.database_service import DatabaseService
from services.schema_service import SchemaService
from services.upload_service import (
    clean_dataframe,
    create_table,
    infer_column_specs,
    read_file,
    suggest_primary_key,
)

SAMPLE_DIR = Path(__file__).resolve().parent.parent / "sample_data"
# Parents before children, so the dataset list reads naturally.
SAMPLE_TABLES = ["departments", "employees", "customers", "products", "orders", "order_items"]


def sample_files_available() -> bool:
    return all((SAMPLE_DIR / f"{name}.csv").exists() for name in SAMPLE_TABLES)


def load_sample_datasets(db: DatabaseService, replace: bool = True) -> dict[str, int]:
    """Create one table per sample CSV and detect relationships. Returns rows per table."""
    if not sample_files_available():
        raise FileNotFoundError(
            "Sample CSVs not found. Run `python scripts/generate_sample_data.py` first."
        )
    loaded: dict[str, int] = {}
    for name in SAMPLE_TABLES:
        path = SAMPLE_DIR / f"{name}.csv"
        df, originals, _ = clean_dataframe(read_file(path.read_bytes(), path.name))
        specs = infer_column_specs(df, originals)
        result = create_table(
            db, name, df, specs,
            primary_key=suggest_primary_key(df, specs, name),
            if_exists="replace" if replace else "fail",
            source_type="csv",
            display_name=name.replace("_", " ").title(),
            original_filename=path.name,
            description="Demo retail dataset",
        )
        loaded[name] = result.rows_inserted
    SchemaService(db).detect_relationships(persist=True)
    return loaded

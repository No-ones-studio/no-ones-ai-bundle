
from pathlib import Path
import json

import pandas as pd
from mcp.server.mcpserver import MCPServer

# MCP Server
mcp = MCPServer("Generic Dataset MCP")

# Security configuration
MAX_SAMPLE_ROWS = 12
MAX_COLUMNS = 100
SUPPORTED_EXTENSIONS = {
    ".csv", ".xlsx", ".xls", ".json", ".jsonl", ".parquet"
}

# Allowed roots: configure these for your machine.
ALLOWED_ROOTS = [
    Path.home() / "Desktop",
    Path.home() / "Documents",
    Path.home() / "Downloads",
]


def resolve_dataset_path(file_path: str) -> Path:
    path = Path(file_path).expanduser().resolve(strict=True)

    if not path.is_file():
        raise ValueError("The specified path is not a file.")

    if path.suffix.lower() not in SUPPORTED_EXTENSIONS:
        raise ValueError("Unsupported dataset format.")

    if not any(path.is_relative_to(root.resolve()) for root in ALLOWED_ROOTS):
        raise PermissionError("Access to this directory is not allowed.")

    return path


def load_dataset(path: Path) -> pd.DataFrame:
    suffix = path.suffix.lower()

    if suffix == ".csv":
        return pd.read_csv(path, nrows=100_000)

    if suffix in {".xlsx", ".xls"}:
        return pd.read_excel(path, nrows=100_000)

    if suffix == ".json":
        return pd.read_json(path)

    if suffix == ".jsonl":
        return pd.read_json(path, lines=True, nrows=100_000)

    if suffix == ".parquet":
        return pd.read_parquet(path)

    raise ValueError("Unsupported dataset format.")


def get_dataset_sample(df: pd.DataFrame) -> list[dict]:
    total_rows = len(df)

    if total_rows == 0:
        return []

    if total_rows <= MAX_SAMPLE_ROWS:
        selected_indices = list(range(total_rows))
    else:
        first_indices = list(range(4))
        middle_start = (total_rows - 4) // 2
        middle_indices = list(range(middle_start, middle_start + 4))
        last_indices = list(range(total_rows - 4, total_rows))

        selected_indices = sorted(
            set(first_indices + middle_indices + last_indices)
        )

    sample_df = df.iloc[selected_indices]

    return json.loads(
        json.dumps(
            sample_df.to_dict(orient="records"),
            default=str,
            ensure_ascii=False
        )
    )

@mcp.tool()
def inspect_dataset(file_path: str) -> dict:
    """
    Inspect a dataset and return its structure and a small sample.
    Does not modify the source file.
    """

    path = resolve_dataset_path(file_path)
    df = load_dataset(path)

    columns = []

    for column in df.columns[:MAX_COLUMNS]:
        series = df[column]

        columns.append({
            "name": str(column),
            "dtype": str(series.dtype),
            "null_count": int(series.isna().sum()),
            "unique_count": int(series.nunique()),
        })

    sample = get_dataset_sample(df)

    return {
        "file_name": path.name,
        "format": path.suffix.lower(),
        "rows_loaded": len(df),
        "columns_count": len(df.columns),
        "columns_truncated": len(df.columns) > MAX_COLUMNS,
        "columns": columns,
        "sample": json.loads(
            json.dumps(sample, default=str, ensure_ascii=False)
        ),
    }


if __name__ == "__main__":
    mcp.run()

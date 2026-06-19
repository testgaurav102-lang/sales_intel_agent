import os
import uuid
from pathlib import Path

import duckdb
import pandas as pd

from app.config import settings


class DataLoader:
    def __init__(self):
        self._db_path = None
        self._conn = None
        self._metadata: dict = {}

    @property
    def conn(self) -> duckdb.DuckDBPyConnection:
        if self._conn is None:
            self._conn = duckdb.connect(self._db_path or ":memory:")
        return self._conn

    @property
    def metadata(self) -> dict:
        return self._metadata

    def _validate_file(self, file_path: str) -> str:
        ext = Path(file_path).suffix.lower()
        if ext not in {".csv", ".xls", ".xlsx"}:
            raise ValueError(f"Unsupported file type: {ext}")
        if os.path.getsize(file_path) > settings.max_file_size_mb * 1024 * 1024:
            raise ValueError(f"File exceeds max size of {settings.max_file_size_mb}MB")
        return ext

    def load_file(self, file_path: str, file_name: str) -> dict:
        ext = self._validate_file(file_path)
        table_name = f"data_{uuid.uuid4().hex[:8]}"
        df = None

        if ext == ".csv":
            df = pd.read_csv(file_path)
        elif ext in (".xls", ".xlsx"):
            df = pd.read_excel(
                file_path,
                engine="openpyxl" if ext == ".xlsx" else "xlrd"
            )

        DATE_THRESHOLD = 0.8  # 80% of non-null values must be valid dates

        for col in df.columns:

            # Handle Excel datetime columns
            if pd.api.types.is_datetime64_any_dtype(df[col]):
                df[col] = df[col].dt.strftime("%Y-%m-%d")
                continue

            # Skip numeric columns
            if pd.api.types.is_numeric_dtype(df[col]):
                continue

            try:
                parsed = pd.to_datetime(
                    df[col],
                    errors="coerce",
                    format="mixed"  # Pandas 2.x
                )

                non_null_count = df[col].notna().sum()
                valid_date_count = parsed.notna().sum()

                if (
                    non_null_count > 0 and
                    valid_date_count / non_null_count >= DATE_THRESHOLD
                ):
                    df[col] = parsed.dt.strftime("%Y-%m-%d")

            except Exception as e:
                print(str(e))
                pass

        if df is None or df.empty:
            raise ValueError("No data found in file")
        self.conn.execute(f"DROP TABLE IF EXISTS {table_name}")
        self.conn.register("temp_df", df)
        self.conn.execute(f"CREATE TABLE {table_name} AS SELECT * FROM temp_df")

        row_count = self.conn.execute(f"SELECT COUNT(*) FROM {table_name}").fetchone()[0]
        columns = [col for col in df.columns]
        dtypes = {col: str(df[col].dtype) for col in columns}
        
        self._metadata = {
            "table_name": table_name,
            "file_name": file_name,
            "file_path": file_path,
            "columns": columns,
            "dtypes": dtypes,
            "row_count": row_count,
        }
        return self._metadata

    def execute_query(self, sql: str) -> list[dict]:
        result = self.conn.execute(sql)
        columns = [desc[0] for desc in result.description]
        rows = result.fetchall()
        return [dict(zip(columns, row)) for row in rows]

    def get_column_info(self) -> list[dict]:
        if not self._metadata:
            return []
        table = self._metadata["table_name"]
        info = self.conn.execute(f"DESCRIBE {table}").fetchall()
        return [
            {"column_name": row[0], "column_type": row[1]} for row in info
        ]

    def reset(self):
        if self._conn:
            self._conn.close()
        self._conn = None
        self._metadata = {}


data_loader = DataLoader()

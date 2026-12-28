"""Small, optional BigQuery adapter using Application Default Credentials."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from datetime import datetime


class StorageError(RuntimeError):
    """Storage failure with a safe diagnostic (never includes request data)."""


@dataclass(frozen=True)
class BigQueryConfig:
    project: str
    dataset: str
    location: str

    def __post_init__(self):
        if not re.fullmatch(r"[a-z][a-z0-9-]{4,28}[a-z0-9]", self.project):
            raise StorageError("Invalid or missing GCP_PROJECT_ID.")
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,1023}", self.dataset):
            raise StorageError("Invalid BQ_DATASET.")
        if not re.fullmatch(r"[A-Za-z0-9-]+", self.location):
            raise StorageError("Invalid BQ_LOCATION.")

    @classmethod
    def from_env(cls) -> BigQueryConfig:
        return cls(os.getenv("GCP_PROJECT_ID", ""), os.getenv("BQ_DATASET", "job_agent"),
                   os.getenv("BQ_LOCATION", "EU"))

    @property
    def dataset_id(self) -> str:
        return f"{self.project}.{self.dataset}"

    def table_id(self, name: str) -> str:
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name):
            raise StorageError("Invalid BigQuery table name.")
        return f"{self.dataset_id}.{name}"


class BigQueryClient:
    def __init__(self, config: BigQueryConfig, client=None):
        try:
            from google.cloud import bigquery
        except ImportError:
            raise StorageError("Install the optional BigQuery dependency: uv sync --extra bigquery.") from None
        self.sdk = bigquery
        self.config = config
        try:
            self.client = client if client is not None else bigquery.Client(
                project=config.project, location=config.location)
        except Exception as exc:
            raise StorageError(f"BigQuery authentication failed ({type(exc).__name__}).") from None

    def check_dataset(self) -> None:
        try:
            dataset = self.client.get_dataset(self.config.dataset_id)
        except Exception as exc:
            raise StorageError(f"BigQuery dataset unavailable ({type(exc).__name__}).") from None
        if dataset.location.casefold() != self.config.location.casefold():
            raise StorageError("BigQuery dataset location does not match BQ_LOCATION.")

    def create_table(self, name: str, schema, *, expires: datetime | None = None,
                     exists_ok: bool = False) -> str:
        table_id = self.config.table_id(name)
        table = self.sdk.Table(table_id, schema=schema)
        if expires is not None:
            table.expires = expires
        try:
            self.client.create_table(table, exists_ok=exists_ok)
        except Exception as exc:
            raise StorageError(f"BigQuery table creation failed ({type(exc).__name__}).") from None
        return table_id

    def load_rows(self, table_id: str, rows: list[dict], schema) -> None:
        config = self.sdk.LoadJobConfig(
            schema=schema, write_disposition=self.sdk.WriteDisposition.WRITE_EMPTY,
            max_bad_records=0, ignore_unknown_values=False)
        try:
            self.client.load_table_from_json(
                rows, table_id, job_config=config, location=self.config.location).result()
        except Exception as exc:
            raise StorageError(f"BigQuery staging load failed ({type(exc).__name__}).") from None

    def query(self, sql: str) -> list:
        try:
            return list(self.client.query(sql, location=self.config.location).result())
        except Exception as exc:
            raise StorageError(f"BigQuery query failed ({type(exc).__name__}).") from None

    def delete_table(self, table_id: str) -> None:
        try:
            self.client.delete_table(table_id, not_found_ok=True)
        except Exception as exc:
            raise StorageError(f"BigQuery staging cleanup failed ({type(exc).__name__}).") from None

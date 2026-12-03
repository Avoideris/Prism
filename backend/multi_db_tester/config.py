from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Mapping

from pydantic import BaseModel, Field, SecretStr
from sqlalchemy.engine import URL


DIALECTS = {
    "mysql": "mysql+pymysql", "pymysql": "mysql+pymysql",
    "tdsql": "mysql+pymysql", "tidb": "mysql+pymysql",
    "oceanbase": "mysql+pymysql", "postgres": "postgresql+psycopg2",
    "postgresql": "postgresql+psycopg2", "psycopg2": "postgresql+psycopg2",
    "sqlite": "sqlite",
}


class DBMSConfig(BaseModel):
    name: str = Field(min_length=1)
    driver: str
    host: str = "localhost"
    port: int = Field(default=3306, ge=1, le=65535)
    user: str = ""
    password: SecretStr = SecretStr("")
    database: str = ""
    enabled: bool = True

    def sqlalchemy_url(self) -> URL:
        dialect = DIALECTS.get(self.driver.lower())
        if dialect is None:
            raise ValueError(f"Unsupported driver: {self.driver}")
        if dialect == "sqlite":
            return URL.create("sqlite", database=self.database or ":memory:")
        return URL.create(dialect, username=self.user,
                          password=self.password.get_secret_value(), host=self.host,
                          port=self.port, database=self.database)


def load_configs(path: str | Path | None = None, *,
                 environ: Mapping[str, str] | None = None) -> list[DBMSConfig]:
    env = os.environ if environ is None else environ
    raw = env.get("MULTIDB_CONFIG_JSON")
    location = path or env.get("MULTIDB_CONFIG_PATH")
    if raw is None and location:
        raw = Path(location).read_text(encoding="utf-8")
    if raw is None:
        return []
    value = json.loads(raw)
    records = value["databases"] if isinstance(value, dict) else value
    if not isinstance(records, list):
        raise ValueError("Configuration must contain a databases list")
    configs: list[DBMSConfig] = []
    for record in records:
        item = dict(record)
        if item.get("password_env"):
            key = item.pop("password_env")
            if key not in env:
                raise ValueError(f"Missing database password environment variable: {key}")
            item["password"] = env[key]
        configs.append(DBMSConfig.model_validate(item))
    names = [config.name for config in configs]
    if len(names) != len(set(names)):
        raise ValueError("Duplicate DBMS names are not allowed")
    return configs
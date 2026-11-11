from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv


REPO_ROOT = Path(__file__).resolve().parents[2]


@dataclass(frozen=True)
class Settings:
    database_url: str | None
    sql_dir: Path

    @classmethod
    def from_env(cls) -> "Settings":
        load_dotenv(REPO_ROOT / ".env")
        sql_dir = Path(os.getenv("SUNSTONE_SQL_DIR", str(REPO_ROOT / "sql"))).expanduser().resolve()
        return cls(
            database_url=os.getenv("DATABASE_URL"),
            sql_dir=sql_dir,
        )

    def require_database_url(self) -> str:
        if not self.database_url:
            raise RuntimeError(
                "DATABASE_URL is not set. Copy .env.example to .env or export DATABASE_URL."
            )
        return self.database_url

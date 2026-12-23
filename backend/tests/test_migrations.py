"""A new database is built by Alembic alone, and matches the models."""
import os
import subprocess
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]


def test_migrations_build_the_current_schema(tmp_path):
    env = {**os.environ, "DATABASE_URL": f"sqlite:///{(tmp_path / 'new.db').as_posix()}"}
    # `check` fails if the models have a change that no migration covers.
    for args in (["upgrade", "head"], ["check"], ["downgrade", "base"]):
        result = subprocess.run(
            [sys.executable, "-m", "alembic", *args], cwd=BACKEND, env=env, capture_output=True, text=True
        )
        assert result.returncode == 0, result.stderr

"""Initialize the ZHIMIAN SQLite schema and immutable rubric seed rows.

Run from the repository root or backend/scripts:
    .venv/Scripts/python backend/scripts/init_db.py
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from sqlalchemy import select  # noqa: E402

from app.config import load_settings  # noqa: E402
from app.db import create_engine_for, init_db, make_session_factory, run_in_transaction  # noqa: E402
from app.models import RubricVersion  # noqa: E402
from app.services.rubric import seed_rubrics  # noqa: E402


def main() -> int:
    settings = load_settings()
    engine = create_engine_for(settings)
    try:
        init_db(engine)
        read_factory = make_session_factory(engine)
        write_factory = make_session_factory(engine, write=True)
        # Explicit write transaction: retries create a fresh Session and roll
        # back on any failure; seeding is idempotent (existing rows untouched).
        seeded = run_in_transaction(write_factory, lambda db: seed_rubrics(db))
        with read_factory() as db:
            rows = list(db.execute(select(RubricVersion).order_by(RubricVersion.id)).scalars().all())
            result = {
                "databaseUrl": settings.database_url,
                "seededRubricIds": seeded,
                "rubricCount": len(rows),
                "rubrics": [
                    {
                        "id": row.id,
                        "active": bool(row.active),
                        "dimensionCount": len((row.payload or {}).get("dimensions") or []),
                    }
                    for row in rows
                ],
            }
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    finally:
        engine.dispose()


if __name__ == "__main__":
    raise SystemExit(main())

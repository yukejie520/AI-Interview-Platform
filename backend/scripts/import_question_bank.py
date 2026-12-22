"""Import the official xlsx question bank into the active immutable version.

Run:
    .venv/Scripts/python backend/scripts/import_question_bank.py
Optional environment overrides use the standard ZHIMIAN_ prefix, e.g.
ZHIMIAN_QUESTION_BANK_PATH=...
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
from app.models import Question, QuestionBankVersion  # noqa: E402
from app.services.question_bank import import_question_bank  # noqa: E402
from app.services.rubric import seed_rubrics  # noqa: E402


def main() -> int:
    settings = load_settings()
    engine = create_engine_for(settings)
    try:
        init_db(engine)
        read_factory = make_session_factory(engine)
        write_factory = make_session_factory(engine, write=True)

        def import_once(db):
            seed_rubrics(db)
            return import_question_bank(db, settings.question_bank_path)

        # Single replayable short write transaction. On BUSY a fresh Session is
        # created; import_question_bank is idempotent by content hash and never
        # duplicates questions for the same bank version.
        result = run_in_transaction(write_factory, import_once)
        with read_factory() as db:
            rows = db.execute(
                select(Question).where(Question.bank_version == result["versionId"])
            ).scalars().all()
            by_job_type: dict[str, int] = {}
            for q in rows:
                key = f"{q.job_id}:{q.question_type}"
                by_job_type[key] = by_job_type.get(key, 0) + 1
            versions = list(
                db.execute(select(QuestionBankVersion).order_by(QuestionBankVersion.imported_at)).scalars().all()
            )
            output = {
                **result,
                "sourcePath": str(settings.question_bank_path),
                "sourceFile": settings.question_bank_path.name,
                "distribution": dict(sorted(by_job_type.items())),
                "versionCount": len(versions),
                "activeVersions": [v.id for v in versions if v.active],
            }
        print(json.dumps(output, ensure_ascii=False, indent=2))
        return 0
    finally:
        engine.dispose()


if __name__ == "__main__":
    raise SystemExit(main())

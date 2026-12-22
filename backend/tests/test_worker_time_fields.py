from sqlalchemy import select, text

from app.models import BackgroundTask
from test_worker_hard_lease import pending


async def test_background_task_float_time_fields_after_claim_renew_release(env):
    await pending(env)
    await pending(env)
    worker = env.app.state.worker
    token = worker._claim_task_lease()
    for phase in ("claim", "renew", "release"):
        if phase == "renew":
            worker._renew_lease_tx(token)
        elif phase == "release":
            assert worker._release_lease_tx(token)
        with worker.read_session_factory() as db:
            types = db.execute(text(
                "SELECT typeof(next_run_at),typeof(created_at),typeof(updated_at),typeof(lease_until)"
                " FROM background_tasks WHERE id=:id"), {"id": token.task_id}).one()
            assert tuple(types) == ("real", "real", "real", "null" if phase == "release" else "real")
            rows = list(db.scalars(select(BackgroundTask).order_by(BackgroundTask.next_run_at)))
            assert len(rows) == 2 and rows[0].next_run_at <= rows[1].next_run_at
            task = db.get(BackgroundTask, token.task_id)
            assert task.updated_at >= task.created_at - .01
            if phase != "release":
                assert task.lease_until > task.updated_at

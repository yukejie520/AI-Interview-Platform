"""Task lease identity, fencing and atomic renewal built on existing columns.

``BackgroundTask.attempts`` is a monotonically increasing claim counter: every
claim (``TaskWorker`` or an out-of-band internal execution) increments it inside
the claiming write transaction.  The tuple ``(task_id, attempts)`` therefore
acts as a lease generation/fencing token without changing the database schema.

A writer holding an old token can never pass :func:`is_lease_current` after a
new owner reclaims the task, because the new claim has already incremented
``attempts``.  Expiry alone invalidates ownership.

Heartbeat renewal uses one atomic conditional UPDATE on
``id + status='running' + attempts``.  A local ``lost`` latch is only a
fail-closed safety flag (after confirmed ownership loss or persistent heartbeat
failure); it never grants or assumes ownership by itself.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from sqlalchemy import func, or_, select, update
from sqlalchemy.orm import Session

from ..models import BackgroundTask


@dataclass
class TaskLease:
    """Fencing token plus worker-local renewal/observability state.

    Only ``task_id`` and ``generation`` define lease identity/equality.  The
    remaining fields are runtime heartbeat state and are excluded from
    comparison/repr.
    """

    task_id: str
    generation: int
    deadline_monotonic: float = field(default=0, compare=False, repr=False)
    last_renewed_at: float | None = field(default=None, compare=False, repr=False)
    lease_until: float | None = field(default=None, compare=False, repr=False)
    renew_count: int = field(default=0, compare=False, repr=False)
    transient_failures: int = field(default=0, compare=False, repr=False)
    lost: bool = field(default=False, compare=False, repr=False)
    lost_reason: str | None = field(default=None, compare=False, repr=False)

    def mark_lost(self, reason: str) -> None:
        if not self.lost:
            self.lost = True
            self.lost_reason = reason


class LeaseLostError(RuntimeError):
    """Raised inside a fenced write transaction when the lease is no longer current."""


# REAL epoch seconds. The clock is evaluated inside each SQLite statement.
DB_NOW = func.unixepoch("now", "subsec")


def _owner(lease: TaskLease):
    return (
        BackgroundTask.id == lease.task_id,
        BackgroundTask.status == "running",
        BackgroundTask.attempts == lease.generation,
        BackgroundTask.lease_until > DB_NOW,
    )


def claim(db: Session, seconds: float, started: float, *, target=None) -> TaskLease | None:
    """Poll the next due task, or take a specific I2 generation regardless of schedule."""
    if seconds <= 0:
        raise ValueError("invalid lease duration")
    available = or_(
        BackgroundTask.status == "pending",
        (BackgroundTask.status == "running") & or_(
            BackgroundTask.lease_until.is_(None), BackgroundTask.lease_until <= DB_NOW
        ),
    )
    if target is None:
        due = (select(BackgroundTask.id)
               .where(BackgroundTask.next_run_at <= DB_NOW, available)
               .order_by(BackgroundTask.next_run_at, BackgroundTask.created_at)
               .limit(1).scalar_subquery())
        criteria = (BackgroundTask.id == due,)
    else:
        criteria = (BackgroundTask.id == target.id, BackgroundTask.kind == "generation",
                    BackgroundTask.ref_id == target.ref_id, available)
    row = db.execute(
        update(BackgroundTask).where(*criteria)
        .values(status="running", attempts=BackgroundTask.attempts + 1,
                updated_at=DB_NOW, lease_until=DB_NOW + seconds)
        .returning(BackgroundTask.id, BackgroundTask.attempts, BackgroundTask.lease_until)
        .execution_options(synchronize_session=False)
    ).one_or_none()
    if row is None:
        return None
    if target is not None:
        db.refresh(target)
    return TaskLease(row.id, row.attempts, deadline_monotonic=started + seconds,
                     lease_until=row.lease_until)


def release_lease(db: Session, lease: TaskLease) -> bool:
    return not lease.lost and db.execute(
        update(BackgroundTask).where(*_owner(lease))
        .values(status="pending", lease_until=None, updated_at=DB_NOW, next_run_at=DB_NOW)
        .execution_options(synchronize_session=False)
    ).rowcount == 1


def is_lease_current(db: Session, lease: TaskLease) -> bool:
    return not lease.lost and db.scalar(select(BackgroundTask.id).where(*_owner(lease))) is not None


def require_lease(db: Session, lease: TaskLease) -> None:
    if not is_lease_current(db, lease):
        reason = lease.lost_reason or "not current"
        raise LeaseLostError(
            f"task lease lost task_id={lease.task_id} generation={lease.generation} reason={reason}"
        )


def renew_lease(db: Session, lease: TaskLease, *, lease_seconds: float) -> float:
    """Atomically renew a lease only if this exact token still owns the task.

    The conditional UPDATE checks ``id``, ``status == 'running'`` and
    ``attempts == lease.generation`` in one SQLite statement.  It can never
    overwrite a newer Worker's claim because that claim incremented
    ``attempts`` and committed under the same write-serialised transaction
    rule.  Returns the new ``lease_until``; raises :class:`LeaseLostError` when
    zero rows match (definite ownership loss, not a transient DB error).
    """
    if lease.lost:
        raise LeaseLostError(
            f"task lease already marked lost task_id={lease.task_id} "
            f"generation={lease.generation} reason={lease.lost_reason or 'unknown'}"
        )
    seconds = float(lease_seconds)
    if seconds <= 0:
        raise ValueError("lease_seconds must be > 0")
    until = db.scalar(
        update(BackgroundTask).where(*_owner(lease))
        .values(lease_until=DB_NOW + seconds, updated_at=DB_NOW)
        .returning(BackgroundTask.lease_until)
        .execution_options(synchronize_session=False)
    )
    if until is None:
        raise LeaseLostError(
            f"task lease renewal rejected task_id={lease.task_id} generation={lease.generation}"
        )
    return until

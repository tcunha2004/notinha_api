"""State of an upload job in Redis: one hash per job, scoped to its user, expiring after JOB_TTL.

processing -> done | failed | cancelled. A running job lost with a server restart just expires
(the frontend treats an unknown job as a failure)."""

from uuid import uuid4

import redis

JOB_TTL = 3600  # seconds, renewed on every change


def key(job_id: str) -> str:
    return f"invoice_job:{job_id}"


def create(r: redis.Redis, user_id: str) -> str:
    job_id = str(uuid4())
    r.hset(
        key(job_id),
        mapping={"user_id": user_id, "status": "processing", "step": "queued"},
    )
    r.expire(key(job_id), JOB_TTL)
    return job_id


def _move(
    r: redis.Redis, job_id: str, only_from: tuple[str, ...], **fields: str
) -> bool:
    """Writes `fields` if the job is still in one of the `only_from` states, atomically
    (a cancel and a finish never overwrite each other half way)."""
    k = key(job_id)

    def txn(pipe):
        if pipe.hget(k, "status") not in only_from:
            return False
        pipe.multi()
        pipe.hset(k, mapping=fields)
        pipe.expire(k, JOB_TTL)
        return True

    return r.transaction(txn, k, value_from_callable=True)


def get(r: redis.Redis, job_id: str, user_id: str) -> dict | None:
    """The job's public state; None when it doesn't exist (or expired) or is another user's."""
    job = r.hgetall(key(job_id))
    if not job or job["user_id"] != user_id:
        return None
    job.pop("user_id")
    return job


def is_cancelled(r: redis.Redis, job_id: str) -> bool:
    return r.hget(key(job_id), "status") == "cancelled"


def set_step(r: redis.Redis, job_id: str, step: str) -> None:
    _move(r, job_id, ("processing",), step=step)


def cancel(r: redis.Redis, job_id: str, user_id: str) -> dict | None:
    """Cancels a job that is still processing; one already finished keeps its state (a purchase
    that was saved stays saved). Returns the resulting state, None for a job that isn't the user's."""
    if get(r, job_id, user_id) is None:
        return None
    _move(r, job_id, ("processing",), status="cancelled")
    return get(r, job_id, user_id)


def done(r: redis.Redis, job_id: str, purchase_id: str) -> None:
    # Also from cancelled: the cancel came after the commit, and the purchase exists.
    _move(
        r, job_id, ("processing", "cancelled"), status="done", purchase_id=purchase_id
    )


def fail(
    r: redis.Redis, job_id: str, reason: str, purchase_id: str | None = None
) -> None:
    fields = {"status": "failed", "reason": reason}
    if purchase_id:
        fields["purchase_id"] = purchase_id
    _move(r, job_id, ("processing",), **fields)

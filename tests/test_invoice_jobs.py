"""Job state of an upload in Redis: who owns it, and which moves are allowed."""

import fakeredis
import pytest

from api.invoice import jobs


@pytest.fixture
def r():
    return fakeredis.FakeRedis(decode_responses=True)


def test_new_job_is_processing_and_expires(r):
    job_id = jobs.create(r, "user-1")
    assert jobs.get(r, job_id, "user-1") == {"status": "processing", "step": "queued"}
    assert 0 < r.ttl(jobs.key(job_id)) <= jobs.JOB_TTL


def test_another_users_job_is_not_found(r):
    job_id = jobs.create(r, "user-1")
    assert jobs.get(r, job_id, "user-2") is None
    assert jobs.cancel(r, job_id, "user-2") is None
    assert jobs.get(r, "unknown", "user-1") is None


def test_step_is_recorded_while_processing(r):
    job_id = jobs.create(r, "user-1")
    jobs.set_step(r, job_id, "extract")
    assert jobs.get(r, job_id, "user-1")["step"] == "extract"


def test_cancel_marks_cancelled_and_is_idempotent(r):
    job_id = jobs.create(r, "user-1")
    assert jobs.cancel(r, job_id, "user-1")["status"] == "cancelled"
    assert jobs.cancel(r, job_id, "user-1")["status"] == "cancelled"
    assert jobs.is_cancelled(r, job_id)


def test_failed_does_not_override_cancelled(r):
    job_id = jobs.create(r, "user-1")
    jobs.cancel(r, job_id, "user-1")
    jobs.fail(r, job_id, "unexpected")
    assert jobs.get(r, job_id, "user-1")["status"] == "cancelled"


def test_done_after_cancel_stands_because_the_purchase_was_saved(r):
    job_id = jobs.create(r, "user-1")
    jobs.cancel(r, job_id, "user-1")
    jobs.done(r, job_id, "p1")
    assert jobs.get(r, job_id, "user-1") == {
        "status": "done",
        "step": "queued",
        "purchase_id": "p1",
    }
    # a late cancel changes nothing: the purchase exists
    assert jobs.cancel(r, job_id, "user-1")["status"] == "done"


def test_failed_carries_reason_and_purchase_id(r):
    job_id = jobs.create(r, "user-1")
    jobs.fail(r, job_id, "duplicate", purchase_id="p9")
    assert jobs.get(r, job_id, "user-1") == {
        "status": "failed",
        "step": "queued",
        "reason": "duplicate",
        "purchase_id": "p9",
    }

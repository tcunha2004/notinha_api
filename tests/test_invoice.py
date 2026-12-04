"""The upload is a job: POST starts it (202), the frontend polls its status and can cancel it.
These tests run the real graph wiring with fake nodes (TestClient finishes the background work
before `post` returns)."""

import logging
from uuid import uuid4

import httpx
import pytest
from botocore.exceptions import (
    ClientError,
    ConnectTimeoutError,
    EndpointConnectionError,
    ProxyConnectionError,
    ReadTimeoutError,
    SSLError,
)
from langgraph.types import Command

from api.invoice import jobs, quota
from api.invoice import router as invoice_router
from workflow.extraction import graph as graph_module
from workflow.extraction.nodes.extract.node import InvalidInvoice, UnreadableInvoice
from workflow.extraction.nodes.save.node import DuplicatePurchase, UploadCancelled
from workflow.extraction.state import SaveStatus


@pytest.fixture
def scheduled(monkeypatch):
    """Stands in for what runs after a saved purchase (no web, DB or LLM calls in tests)."""
    calls = []
    monkeypatch.setattr(invoice_router, "fill_brand_logos", lambda: calls.append(1))
    monkeypatch.setattr(
        invoice_router, "refresh_smart_list", lambda user_id, r: calls.append(user_id)
    )
    return calls


@pytest.fixture
def logged_in(client, redis_client):
    redis_client.set("session:abc", "user-1")
    client.cookies.set("session", "abc")
    return client


@pytest.fixture
def pipeline(monkeypatch, scheduled):
    """Builds the real graph from fake nodes; `ran` lists the nodes that ran, in order."""
    ran = []

    def fake(name, then=None):
        def node(state):
            ran.append(name)
            return (then(state) if then else None) or {}

        return node

    def build(**hooks):
        """hooks: node name -> function(state) run inside that node (may raise)."""
        monkeypatch.setattr(
            graph_module,
            "node_extract_data",
            lambda s: (
                ran.append("extract"),
                hooks.get("extract", lambda _s: None)(s),
                Command(update={"save_status": SaveStatus.OK}, goto="lookup"),
            )[-1],
        )
        for name, attr in [
            ("lookup", "node_lookup"),
            ("interpret", "node_interpret"),
            ("store_logo", "node_store_logo"),
            ("save", "node_save"),
            ("smart_list_check", "node_smart_list_check"),
        ]:
            monkeypatch.setattr(graph_module, attr, fake(name, hooks.get(name)))
        monkeypatch.setattr(invoice_router, "graph", graph_module.Graph())
        return ran

    return build


def post(client):
    return client.post(
        "/invoice/upload_invoice",
        files={"image": ("nota.jpg", b"jpeg-bytes", "image/jpeg")},
    )


def only_job(redis_client) -> str:
    (k,) = redis_client.keys("invoice_job:*")
    return k.removeprefix("invoice_job:")


def status_of(client, job_id):
    return client.get(f"/invoice/jobs/{job_id}")


def test_upload_answers_202_with_a_job_id_and_the_job_is_done(logged_in, pipeline):
    ran = pipeline()
    response = post(logged_in)
    assert response.status_code == 202
    job_id = response.json()["job_id"]
    assert ran == [
        "extract",
        "lookup",
        "interpret",
        "store_logo",
        "save",
        "smart_list_check",
    ]
    body = status_of(logged_in, job_id).json()
    assert body["status"] == "done"
    assert body["purchase_id"]


def test_the_graph_gets_the_session_user_and_the_photo(logged_in, pipeline):
    seen = {}
    pipeline(extract=seen.update)
    post(logged_in)
    assert seen["user_id"] == "user-1"
    assert seen["image"] == b"jpeg-bytes"


def test_status_shows_the_real_current_step(logged_in, redis_client, pipeline):
    steps = []
    pipeline(
        interpret=lambda _s: steps.append(
            jobs.get(redis_client, only_job(redis_client), "user-1")
        ),
        save=lambda _s: steps.append(
            jobs.get(redis_client, only_job(redis_client), "user-1")
        ),
    )
    post(logged_in)
    assert [(s["status"], s["step"]) for s in steps] == [
        ("processing", "interpret"),
        ("processing", "save"),
    ]


def test_not_an_image_is_400_and_creates_no_job(logged_in, redis_client):
    response = logged_in.post(
        "/invoice/upload_invoice", files={"image": ("a.txt", b"x", "text/plain")}
    )
    assert response.status_code == 400
    assert redis_client.keys("invoice_job:*") == []


def test_another_users_job_is_404(logged_in, redis_client, pipeline):
    pipeline()
    job_id = post(logged_in).json()["job_id"]
    redis_client.set("session:other", "user-2")
    logged_in.cookies.set("session", "other")
    assert status_of(logged_in, job_id).status_code == 404
    assert logged_in.post(f"/invoice/jobs/{job_id}/cancel").status_code == 404
    # and the owner's job was left alone
    logged_in.cookies.set("session", "abc")
    assert status_of(logged_in, job_id).json()["status"] == "done"


def test_unknown_or_expired_job_is_404(logged_in):
    assert status_of(logged_in, str(uuid4())).status_code == 404


def test_job_routes_need_a_session(client):
    assert client.get("/invoice/jobs/x").status_code == 401
    assert client.post("/invoice/jobs/x/cancel").status_code == 401


def test_saved_purchase_schedules_the_smart_list_then_brand_logos(
    logged_in, pipeline, scheduled
):
    pipeline()
    post(logged_in)
    # The list first: a failing logo search must not skip it.
    assert scheduled == ["user-1", 1]


# Each failure gets a reason the frontend has its own message for.
@pytest.mark.parametrize(
    "error, reason",
    [
        (UnreadableInvoice("x"), "unreadable"),
        (InvalidInvoice("x"), "invalid"),
        (
            ClientError(
                {
                    "Error": {"Code": "ThrottlingException"},
                    "ResponseMetadata": {"HTTPStatusCode": 429},
                },
                "Converse",
            ),
            "unavailable",
        ),
        (
            ClientError(
                {
                    "Error": {"Code": "ModelTimeoutException"},
                    "ResponseMetadata": {"HTTPStatusCode": 408},
                },
                "Converse",
            ),
            "unavailable",
        ),
        (
            ClientError(
                {
                    "Error": {"Code": "ServiceUnavailableException"},
                    "ResponseMetadata": {"HTTPStatusCode": 503},
                },
                "Converse",
            ),
            "unavailable",
        ),
        (ReadTimeoutError(endpoint_url="https://bedrock"), "unavailable"),
        (EndpointConnectionError(endpoint_url="https://bedrock"), "unavailable"),
        (httpx.ReadTimeout("tavily"), "unavailable"),
        (ConnectTimeoutError(endpoint_url="https://bedrock"), "unavailable"),
        (ProxyConnectionError(proxy_url="http://p", error="x"), "unavailable"),
        (SSLError(endpoint_url="https://bedrock", error="x"), "unavailable"),
        (
            ClientError(
                {
                    "Error": {"Code": "ValidationException"},
                    "ResponseMetadata": {"HTTPStatusCode": 400},
                },
                "Converse",
            ),
            "unexpected",
        ),
        (RuntimeError("bug"), "unexpected"),
    ],
)
def test_each_failure_has_its_reason(logged_in, pipeline, scheduled, error, reason):
    def boom(_state):
        raise error

    pipeline(extract=boom)
    job_id = post(logged_in).json()["job_id"]
    body = status_of(logged_in, job_id).json()
    assert (body["status"], body["reason"]) == ("failed", reason)
    assert scheduled == []  # nothing saved: nothing to refresh


def test_duplicate_has_the_existing_purchase_id(logged_in, pipeline):
    existing = uuid4()

    def boom(_state):
        raise DuplicatePurchase(existing)

    pipeline(save=boom)
    body = status_of(logged_in, post(logged_in).json()["job_id"]).json()
    assert body["reason"] == "duplicate"
    assert body["purchase_id"] == str(existing)


def test_unexpected_errors_are_logged_with_their_traceback(logged_in, pipeline, caplog):
    def boom(_state):
        raise RuntimeError("bug in extract")

    pipeline(extract=boom)
    with caplog.at_level(logging.ERROR):
        post(logged_in)
    (record,) = [r for r in caplog.records if r.exc_info]
    assert "bug in extract" in str(record.exc_info[1])


def cancel_from(redis_client, client):
    """A hook that makes the user press Cancelar at this point of the pipeline."""

    # Same effect as POST /jobs/{id}/cancel (a request can't nest inside a TestClient call).
    def hook(_state):
        jobs.cancel(redis_client, only_job(redis_client), "user-1")

    return hook


def test_cancel_before_save_stops_before_the_next_node(
    logged_in, redis_client, pipeline, scheduled
):
    ran = pipeline(interpret=cancel_from(redis_client, logged_in))
    post(logged_in)
    # store_logo and save never started
    assert ran == ["extract", "lookup", "interpret"]
    assert status_of(logged_in, only_job(redis_client)).json()["status"] == "cancelled"
    assert scheduled == []


def test_cancel_during_save_commits_nothing(
    logged_in, redis_client, pipeline, scheduled
):
    # The real save node raises UploadCancelled when its last check says "cancelled".
    def save(state):
        cancel_from(redis_client, logged_in)(state)
        assert state["is_cancelled"]()  # the node sees the cancel through the job
        raise UploadCancelled

    ran = pipeline(save=save)
    post(logged_in)
    assert "smart_list_check" not in ran
    assert status_of(logged_in, only_job(redis_client)).json()["status"] == "cancelled"
    assert scheduled == []


def test_cancel_after_the_commit_answers_done_and_the_purchase_stands(
    logged_in, redis_client, pipeline, scheduled
):
    answers = []

    def late_cancel(_state):
        answers.append(jobs.cancel(redis_client, only_job(redis_client), "user-1"))

    ran = pipeline(smart_list_check=late_cancel)
    post(logged_in)
    assert ran[-1] == "smart_list_check"  # a saved purchase is never abandoned half way
    # The cancel itself already says "done": the frontend opens the purchase.
    assert answers[0]["status"] == "done" and answers[0]["purchase_id"]
    body = status_of(logged_in, only_job(redis_client)).json()
    assert (body["status"], bool(body["purchase_id"])) == ("done", True)
    assert scheduled == ["user-1", 1]


def test_an_error_after_the_commit_does_not_fail_a_saved_purchase(
    logged_in, redis_client, pipeline
):
    def boom(_state):
        raise RuntimeError("redis hiccup")

    pipeline(smart_list_check=boom)
    post(logged_in)
    assert status_of(logged_in, only_job(redis_client)).json()["status"] == "done"


def test_the_list_is_flagged_refreshing_before_the_job_reads_done(
    logged_in, redis_client, pipeline
):
    seen = []
    pipeline(
        smart_list_check=lambda _s: seen.append(
            jobs.get(redis_client, only_job(redis_client), "user-1")["status"]
        )
    )
    post(logged_in)
    # Saved (done) is only visible together with the flag: a GET /smart_list never misses it.
    assert seen == ["done"]
    assert redis_client.exists("smart_list_refreshing:user-1")


def test_cancel_answers_the_resulting_state(logged_in, pipeline, redis_client):
    pipeline()
    job_id = post(logged_in).json()["job_id"]  # already done
    response = logged_in.post(f"/invoice/jobs/{job_id}/cancel")
    assert response.status_code == 200
    assert response.json()["status"] == "done"
    assert response.json()["purchase_id"]


MINE = uuid4()


def post_replacing(client, purchase_id):
    return client.post(
        "/invoice/upload_invoice",
        files={"image": ("nota.jpg", b"jpeg-bytes", "image/jpeg")},
        data={"replace_purchase_id": str(purchase_id)},
    )


@pytest.fixture
def owns(monkeypatch):
    monkeypatch.setattr(
        invoice_router,
        "owns_purchase",
        lambda user_id, purchase_id: (user_id, purchase_id) == ("user-1", MINE),
    )


def test_a_reread_hands_the_purchase_to_replace_to_the_graph(logged_in, pipeline, owns):
    seen = {}
    pipeline(extract=seen.update)
    assert post_replacing(logged_in, MINE).status_code == 202
    assert seen["replace_purchase_id"] == MINE


def test_a_reread_job_reports_the_id_the_purchase_kept(logged_in, pipeline, owns):
    pipeline(save=lambda s: {"purchase_id": MINE})
    job_id = post_replacing(logged_in, MINE).json()["job_id"]
    assert status_of(logged_in, job_id).json()["purchase_id"] == str(MINE)


def test_a_plain_upload_job_reports_the_upload_id(logged_in, pipeline):
    seen = {}
    pipeline(extract=seen.update)
    job_id = post(logged_in).json()["job_id"]
    assert status_of(logged_in, job_id).json()["purchase_id"] == str(seen["uuid"])


def test_an_upload_without_the_field_replaces_nothing(logged_in, pipeline):
    seen = {}
    pipeline(extract=seen.update)
    post(logged_in)
    assert "replace_purchase_id" not in seen


def test_replacing_a_purchase_that_is_not_the_users_is_404_and_creates_no_job(
    logged_in, redis_client, pipeline, owns
):
    ran = pipeline()
    assert post_replacing(logged_in, uuid4()).status_code == 404
    assert redis_client.keys("invoice_job:*") == []
    assert ran == []


def test_replace_purchase_id_must_be_a_uuid(logged_in, redis_client, pipeline, owns):
    pipeline()
    assert post_replacing(logged_in, "not-a-uuid").status_code == 422
    assert redis_client.keys("invoice_job:*") == []


def test_the_job_never_calls_redis_on_the_event_loop(
    logged_in, pipeline, redis_client, monkeypatch
):
    """Redis is synchronous: called from the async upload code, a slow remote Redis would stall every
    other request served by the event loop."""
    import asyncio

    import redis.client

    on_loop = []

    def watch(cls, name):
        original = getattr(cls, name)

        def wrapper(self, *args, **kwargs):
            try:
                asyncio.get_running_loop()
                on_loop.append(args[:1] or name)
            except RuntimeError:
                pass
            return original(self, *args, **kwargs)

        monkeypatch.setattr(cls, name, wrapper)

    for cls, name in [
        (redis.client.Redis, "execute_command"),
        (redis.client.Pipeline, "execute_command"),
        (redis.client.Pipeline, "execute"),
    ]:
        watch(cls, name)
    pipeline()
    job_id = post(logged_in).json()["job_id"]
    assert status_of(logged_in, job_id).json()["status"] == "done"
    assert on_loop == []


# Daily quota: each read is an LLM call, so a user gets DAILY_LIMIT a day.
def fill_quota(client):
    for _ in range(quota.DAILY_LIMIT):
        assert post(client).status_code == 202


def test_past_the_daily_limit_is_429_and_nothing_runs(
    logged_in, redis_client, pipeline
):
    ran = pipeline()
    fill_quota(logged_in)
    ran.clear()
    jobs_before = len(redis_client.keys("invoice_job:*"))
    assert post(logged_in).status_code == 429
    assert len(redis_client.keys("invoice_job:*")) == jobs_before
    assert ran == []


def test_a_refused_file_or_purchase_spends_no_quota(
    logged_in, redis_client, pipeline, owns
):
    pipeline()
    logged_in.post(
        "/invoice/upload_invoice", files={"image": ("a.txt", b"x", "text/plain")}
    )
    post_replacing(logged_in, uuid4())  # not the user's: 404
    assert redis_client.keys("upload_quota:*") == []


@pytest.mark.parametrize(
    "error, given_back",
    [
        (UnreadableInvoice("x"), False),  # the AI read it: the slot is spent
        (InvalidInvoice("x"), False),
        (httpx.ReadTimeout("tavily"), True),  # our side failed: the user gets it back
        (RuntimeError("bug"), True),
    ],
)
def test_a_failure_on_our_side_gives_the_slot_back(
    logged_in, pipeline, scheduled, error, given_back
):
    def boom(_state):
        raise error

    pipeline(extract=boom)
    fill_quota(logged_in)
    assert (post(logged_in).status_code == 202) == given_back

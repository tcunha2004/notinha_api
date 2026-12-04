import asyncio
import logging
from contextlib import aclosing
from typing import Annotated
from uuid import UUID, uuid4

import botocore.exceptions
import httpx
import redis
from fastapi import (
    APIRouter,
    BackgroundTasks,
    Depends,
    Form,
    HTTPException,
    UploadFile,
)

from api.auth.auth import current_user_id, get_redis
from api.background.brand_logo import fill_brand_logos
from api.background.smart_list import mark_refreshing, refresh_smart_list
from api.invoice import jobs, quota
from common.db import connect
from workflow.extraction.graph import Graph
from workflow.extraction.nodes.extract.node import InvalidInvoice, UnreadableInvoice
from workflow.extraction.nodes.save.node import DuplicatePurchase, UploadCancelled
from workflow.extraction.state import MediaType

log = logging.getLogger(__name__)

router = APIRouter(prefix="/invoice", tags=["invoice"])

MAX_IMAGE_SIZE = 10 * 1024 * 1024  # 10 MB

graph = Graph()

# Bedrock / S3 answers worth trying again later: request timeout, throttling and 5xx.
_TRANSIENT_STATUS = {408, 429}


def failure_reason(error: Exception) -> tuple[str, str | None]:
    """(reason, purchase_id) the frontend has its own message for:
    unreadable | invalid | duplicate | unavailable (AI, search or storage busy or slow) | unexpected."""
    if isinstance(error, UnreadableInvoice):
        return "unreadable", None
    if isinstance(error, InvalidInvoice):
        return "invalid", None
    if isinstance(error, DuplicatePurchase):
        return "duplicate", str(error.purchase_id)
    if isinstance(error, botocore.exceptions.ClientError):
        status = error.response.get("ResponseMetadata", {}).get("HTTPStatusCode", 0)
        if status in _TRANSIENT_STATUS or status >= 500:
            return "unavailable", None
    # Timeouts and connection failures (botocore's two base classes cover proxy, SSL and
    # connection errors too) and Tavily errors (httpx).
    elif isinstance(
        error,
        (
            botocore.exceptions.ConnectionError,
            botocore.exceptions.HTTPClientError,
            httpx.HTTPError,
        ),
    ):
        return "unavailable", None
    return "unexpected", None


async def _run_graph(r: redis.Redis, job_id: str, state: dict) -> bool:
    """Redis is called through a thread, like everything blocking here: a slow remote Redis must not
    stall the event loop that serves every other request.
    Runs the pipeline, recording each node the job enters. Returns whether the purchase was saved
    (False: it stopped because of a cancel, checked as every node is about to start, so the next one
    never runs). The job is `done` the moment `save` returns: from then on the purchase exists, a
    cancel answers `done`, and a later error in the rest of the pipeline can't turn it into a failure."""
    saved = False
    async with aclosing(
        graph.compiler.astream(state, stream_mode=["tasks", "updates"])
    ) as events:
        async for mode, chunk in events:
            if mode == "updates":
                if "save" in chunk and not saved:
                    saved = True
                    # Flag first, so no one reads "done" and still sees a list that isn't refreshing.
                    # ponytail: if the pipeline then fails before the refresh runs, the flag lingers
                    # until its TTL (10 min): the card says "being generated" a while longer.
                    await asyncio.to_thread(mark_refreshing, r, state["user_id"])
                    # A node that changes nothing arrives as None; the real save always returns the id.
                    purchase_id = (chunk["save"] or {}).get(
                        "purchase_id", state["uuid"]
                    )
                    await asyncio.to_thread(jobs.done, r, job_id, str(purchase_id))
            # A node is starting (the other kind of "tasks" event reports one's end).
            elif "result" not in chunk:
                if not saved and await asyncio.to_thread(jobs.is_cancelled, r, job_id):
                    return False
                await asyncio.to_thread(jobs.set_step, r, job_id, chunk["name"])
    return saved


async def run_job(
    r: redis.Redis, job_id: str, user_id: str, state: dict, quota_key: str
) -> None:
    """The whole pipeline, after the response. Never raises: the outcome goes to the job.
    A failure on our side (AI or search down, a bug) gives the day's slot back: the user didn't spend it."""
    try:
        saved = await _run_graph(r, job_id, state)
    except UploadCancelled:
        return  # the save node refused to commit: the job is already marked cancelled
    except Exception as e:
        reason, purchase_id = failure_reason(e)
        if reason == "unexpected":
            log.exception("Upload job %s failed", job_id)
        else:
            log.warning("Upload job %s failed (%s): %r", job_id, reason, e)
        # No effect once the job is done.
        await asyncio.to_thread(jobs.fail, r, job_id, reason, purchase_id)
        if reason in ("unavailable", "unexpected"):
            await asyncio.to_thread(quota.give_back, r, quota_key)
        return
    if not saved:
        return
    # After the job is done, so "Processando" waits for neither.
    # The list goes first: it never raises, and a failing logo search would skip whatever runs after it.
    await asyncio.to_thread(refresh_smart_list, user_id, r)
    await asyncio.to_thread(fill_brand_logos)


def owns_purchase(user_id: str, purchase_id: UUID) -> bool:
    with connect() as conn:
        return (
            conn.execute(
                "SELECT 1 FROM purchases WHERE id = %s AND user_id = %s",
                (purchase_id, user_id),
            ).fetchone()
            is not None
        )


@router.post("/upload_invoice", status_code=202)
async def upload_invoice(
    background_tasks: BackgroundTasks,
    image: UploadFile,
    user_id: Annotated[str, Depends(current_user_id)],
    r: Annotated[redis.Redis, Depends(get_redis)],
    replace_purchase_id: Annotated[UUID | None, Form()] = None,
):
    """Starts reading the receipt and answers at once with the job to poll (a proxy may cut a
    request that waits for the AI). The pipeline runs after the response, in this process.
    `replace_purchase_id` ("Ler a nota de novo"): the new purchase takes the place of that one, only
    if the read succeeds (see the save node). It must be the user's own: else 404, and no job."""
    if image.content_type not in set(MediaType):
        raise HTTPException(status_code=400, detail="The file must be an image")
    if image.size and image.size > MAX_IMAGE_SIZE:
        raise HTTPException(status_code=413, detail="The image must have 10 MB maximum")

    if replace_purchase_id and not await asyncio.to_thread(
        owns_purchase, user_id, replace_purchase_id
    ):
        raise HTTPException(status_code=404, detail="Purchase not found")

    # Last check: a request refused above spends no slot.
    quota_key = await asyncio.to_thread(quota.take, r, user_id)
    if quota_key is None:
        raise HTTPException(status_code=429, detail="Daily upload limit reached")

    job_id = await asyncio.to_thread(jobs.create, r, user_id)
    state = {
        "uuid": uuid4(),
        "user_id": user_id,
        "image": await image.read(),
        "media_type": MediaType(image.content_type),
        # The save node asks this right before committing (see UploadCancelled).
        "is_cancelled": lambda: jobs.is_cancelled(r, job_id),
    }
    if replace_purchase_id:
        state["replace_purchase_id"] = replace_purchase_id
    background_tasks.add_task(run_job, r, job_id, user_id, state, quota_key)
    return {"job_id": job_id}


@router.get("/jobs/{job_id}")
def get_job(
    job_id: str,
    user_id: Annotated[str, Depends(current_user_id)],
    r: Annotated[redis.Redis, Depends(get_redis)],
):
    """status processing | done (purchase_id) | failed (reason, and purchase_id for a duplicate) | cancelled,
    plus the pipeline `step` that is running."""
    job = jobs.get(r, job_id, user_id)
    if job is None:  # unknown, expired or someone else's
        raise HTTPException(status_code=404, detail="Job not found")
    return job


@router.post("/jobs/{job_id}/cancel")
def cancel_job(
    job_id: str,
    user_id: Annotated[str, Depends(current_user_id)],
    r: Annotated[redis.Redis, Depends(get_redis)],
):
    """Stops the job before its next step and keeps `save` from committing. Answers the job's
    state: a job that already finished (the purchase was saved) stays `done`."""
    job = jobs.cancel(r, job_id, user_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found")
    return job

import asyncio
import logging
from contextlib import aclosing
from typing import Annotated
from uuid import uuid4

import botocore.exceptions
import httpx
import redis
from fastapi import (
    APIRouter,
    BackgroundTasks,
    Depends,
    HTTPException,
    UploadFile,
)

from api.auth.auth import current_user_id, get_redis
from api.background.brand_logo import fill_brand_logos
from api.background.smart_list import refresh_smart_list
from api.invoice import jobs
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
    # Timeouts and connection failures (botocore) and Tavily errors (httpx).
    elif isinstance(
        error,
        (
            botocore.exceptions.ConnectTimeoutError,
            botocore.exceptions.ReadTimeoutError,
            botocore.exceptions.EndpointConnectionError,
            botocore.exceptions.ConnectionClosedError,
            httpx.HTTPError,
        ),
    ):
        return "unavailable", None
    return "unexpected", None


async def _run_graph(r: redis.Redis, job_id: str, state: dict) -> bool:
    """Runs the pipeline, recording each node the job enters. Returns False when it stopped
    because of a cancel: checked as every node is about to start, so the next one never runs.
    Once `save` is done the purchase exists, so the rest always runs."""
    saved = False
    async with aclosing(
        graph.compiler.astream(state, stream_mode=["tasks", "updates"])
    ) as events:
        async for mode, chunk in events:
            if mode == "updates":
                saved = saved or "save" in chunk
            # A node is starting (the other kind of "tasks" event reports one's end).
            elif "result" not in chunk:
                if not saved and jobs.is_cancelled(r, job_id):
                    return False
                jobs.set_step(r, job_id, chunk["name"])
    return True


async def run_job(r: redis.Redis, job_id: str, user_id: str, state: dict) -> None:
    """The whole pipeline, after the response. Never raises: the outcome goes to the job."""
    try:
        completed = await _run_graph(r, job_id, state)
    except UploadCancelled:
        return  # the save node refused to commit: the job is already marked cancelled
    except Exception as e:
        reason, purchase_id = failure_reason(e)
        if reason == "unexpected":
            log.exception("Upload job %s failed", job_id)
        else:
            log.warning("Upload job %s failed (%s): %r", job_id, reason, e)
        jobs.fail(r, job_id, reason, purchase_id)
        return
    if not completed:
        return
    jobs.done(r, job_id, str(state["uuid"]))
    # Still after the job is done, so "Processando" waits for neither.
    # The list goes first: it never raises, and a failing logo search would skip whatever runs after it.
    await asyncio.to_thread(refresh_smart_list, user_id, r)
    await asyncio.to_thread(fill_brand_logos)


@router.post("/upload_invoice", status_code=202)
async def upload_invoice(
    background_tasks: BackgroundTasks,
    image: UploadFile,
    user_id: Annotated[str, Depends(current_user_id)],
    r: Annotated[redis.Redis, Depends(get_redis)],
):
    """Starts reading the receipt and answers at once with the job to poll (a proxy may cut a
    request that waits for the AI). The pipeline runs after the response, in this process."""
    if image.content_type not in set(MediaType):
        raise HTTPException(status_code=400, detail="The file must be an image")
    if image.size and image.size > MAX_IMAGE_SIZE:
        raise HTTPException(status_code=413, detail="The image must have 10 MB maximum")

    job_id = jobs.create(r, user_id)
    state = {
        "uuid": uuid4(),
        "user_id": user_id,
        "image": await image.read(),
        "media_type": MediaType(image.content_type),
        # The save node asks this right before committing (see UploadCancelled).
        "is_cancelled": lambda: jobs.is_cancelled(r, job_id),
    }
    background_tasks.add_task(run_job, r, job_id, user_id, state)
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

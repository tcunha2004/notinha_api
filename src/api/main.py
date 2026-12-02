import logging
from contextlib import asynccontextmanager

import psycopg
import redis
import redis.exceptions
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from api.auth.auth import router as auth_router
from api.invoice.router import router as invoice_router
from api.products.router import router as products_router
from api.purchases.router import router as purchases_router
from api.smart_list.router import router as smart_list_router
from common.db import close_pool
from common.logs import setup_logging

setup_logging()
log = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    yield
    close_pool()  # the pool opens on first use


api = FastAPI(title="Notinha API", lifespan=lifespan)
api.include_router(auth_router)
api.include_router(invoice_router)
api.include_router(purchases_router)
api.include_router(products_router)
api.include_router(smart_list_router)


@api.exception_handler(redis.exceptions.ConnectionError)
@api.exception_handler(redis.exceptions.TimeoutError)  # not a ConnectionError subclass
@api.exception_handler(psycopg.OperationalError)  # Postgres down or unreachable
async def service_unavailable(request: Request, exc: Exception):
    """One handler for every route that touches Redis or Postgres."""
    log.error(
        "%s %s: service unavailable", request.method, request.url.path, exc_info=exc
    )
    return JSONResponse({"detail": "Unavailable service"}, status_code=503)

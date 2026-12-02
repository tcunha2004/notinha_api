from collections.abc import Callable
from enum import StrEnum
from typing import NotRequired, TypedDict
from uuid import UUID

from workflow.extraction.nodes.extract.models import ExtractionOutput


class MediaType(StrEnum):
    JPG = "image/jpeg"
    JPEG = "image/jpeg"
    PNG = "image/png"


class SaveStatus(StrEnum):
    OK = "ok"
    REVIEW = "needs_review"


class GraphState(TypedDict):
    uuid: UUID
    user_id: str
    image: bytes
    media_type: MediaType
    data: NotRequired[ExtractionOutput]
    extraction_tries: NotRequired[int]
    # gtin_key -> Tavily results of the barcodes the cache didn't know
    search_results: NotRequired[dict[str, list[dict]]]
    save_status: NotRequired[SaveStatus]
    store_logo: NotRequired[str]
    # "Ler a nota de novo": the purchase this read replaces (already checked to be the user's).
    replace_purchase_id: NotRequired[UUID]
    # the id the save node stored the purchase under (the replaced one's, on a re-read)
    purchase_id: NotRequired[UUID]
    # Set by the upload job: the save node asks it right before committing.
    is_cancelled: NotRequired[Callable[[], bool]]

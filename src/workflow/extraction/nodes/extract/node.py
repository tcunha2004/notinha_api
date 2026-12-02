import base64
import io
from typing import Literal

from langchain_core.messages import HumanMessage, SystemMessage
from langgraph.types import Command
from PIL import Image, ImageOps

from workflow.config import LLM
from workflow.extraction.nodes.extract.models import ExtractionResponse
from workflow.extraction.nodes.extract.prompts import (
    extract_system_prompt,
    extract_user_prompt,
)
from workflow.extraction.state import GraphState, SaveStatus

MAX_EXTRACTION_TRIES = 2
MAX_LLM_IMAGE_SIZE = 5 * 1024 * 1024  # Bedrock's limit per image


class UnreadableInvoice(Exception):
    """Nothing at all could be read from the image (too blurry, cut off...)."""


class InvalidInvoice(Exception):
    """The image is not a valid invoice from a supermarket/pharmacy"""


def _fit_for_llm(image: bytes, media_type: str) -> tuple[bytes, str]:
    """Bedrock rejects images over 5 MB: re-encode as JPEG, shrinking until it fits.
    The original (full size) is still what gets saved to S3."""
    if len(image) <= MAX_LLM_IMAGE_SIZE:
        return image, media_type
    img = ImageOps.exif_transpose(Image.open(io.BytesIO(image))).convert("RGB")
    while True:
        buf = io.BytesIO()
        img.save(buf, "JPEG", quality=85)
        if buf.tell() <= MAX_LLM_IMAGE_SIZE:
            return buf.getvalue(), "image/jpeg"
        img = img.resize((img.width * 3 // 4, img.height * 3 // 4))


def node_extract_data(state: GraphState) -> Command[Literal["extract", "lookup"]]:
    image, media_type = _fit_for_llm(state["image"], state["media_type"])
    response: ExtractionResponse = LLM.with_structured_output(  # type: ignore
        ExtractionResponse
    ).invoke(
        [
            SystemMessage(content=extract_system_prompt),
            HumanMessage(
                content=[
                    {
                        "type": "image",
                        "base64": base64.b64encode(image).decode(),
                        "mime_type": media_type,
                    },
                    {"type": "text", "text": extract_user_prompt},
                ]
            ),
        ]
    )

    if response is not None and response.invalid:
        raise InvalidInvoice("The invoice is not valid")

    if response is None or response.data is None:
        raise UnreadableInvoice("Could not extract any data from the invoice image")

    if response.missing:
        tries = state.get("extraction_tries", 0) + 1
        if tries >= MAX_EXTRACTION_TRIES:
            return Command(
                update={
                    "data": response.data,
                    "extraction_tries": tries,
                    "save_status": SaveStatus.REVIEW,
                },
                goto="lookup",
            )
        return Command(update={"extraction_tries": tries}, goto="extract")

    return Command(
        update={"data": response.data, "save_status": SaveStatus.OK},
        goto="lookup",  # type: ignore
    )

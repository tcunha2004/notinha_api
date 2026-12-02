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
MAX_LLM_IMAGE_BYTES = 3_750_000  # Bedrock's limit per image is 3.75 MB (and 8000 px)
MAX_LLM_IMAGE_SIDE = 1568  # Claude downscales anything bigger than this anyway
# Decoding costs ~3 bytes per pixel whatever the file size: a tiny PNG can claim 170 MP (~0.5 GB).
# A JPEG is decoded already reduced (see draft below), so this only bounds the other formats.
MAX_DECODE_PIXELS = 50_000_000


class UnreadableInvoice(Exception):
    """Nothing at all could be read from the image (too blurry, cut off...)."""


class InvalidInvoice(Exception):
    """The image is not a valid invoice from a supermarket/pharmacy"""


def _fit_for_llm(image: bytes) -> tuple[bytes, str]:
    """Bedrock rejects images over 3.75 MB or 8000 px, and phone photos often are.
    Always send a JPEG of at most 1568 px on the long edge (Claude downscales to that
    anyway). The original (full size) is still what gets saved to S3."""
    try:
        img = Image.open(io.BytesIO(image))  # reads the header only
        # JPEG: decode straight at 1/2..1/8 scale, never a 50-200 MP photo at full size.
        img.draft(None, (MAX_LLM_IMAGE_SIDE, MAX_LLM_IMAGE_SIDE))
        if img.width * img.height > MAX_DECODE_PIXELS:
            raise UnreadableInvoice("The image is too large to read")
        img = ImageOps.exif_transpose(img)
    except (OSError, Image.DecompressionBombError) as e:  # corrupt, truncated, huge
        raise UnreadableInvoice("The image file could not be read") from e
    if img.mode.startswith("I"):  # 16-bit gray: convert("RGB") would clip to white
        img = img.point(lambda v: v / 256).convert("L")
    if img.has_transparency_data:  # JPEG has no alpha: flatten onto white, not black
        rgba = img.convert("RGBA")
        img = Image.new("RGB", rgba.size, "white")
        img.paste(rgba, mask=rgba.getchannel("A"))
    img = img.convert("RGB")
    img.thumbnail((MAX_LLM_IMAGE_SIDE, MAX_LLM_IMAGE_SIDE), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=85)
    # ponytail: no byte loop, 1568x1568 q85 of pure noise is ~1.8 MB (tested); add one
    # if the side limit is ever raised.
    return buf.getvalue(), "image/jpeg"


def node_extract_data(state: GraphState) -> Command[Literal["extract", "lookup"]]:
    image, media_type = _fit_for_llm(state["image"])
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

    # Every NFC-e has at least one item: only a total or a store read (e.g. a scribbled-over
    # receipt) is nothing worth saving, ask for a new photo instead.
    if response is None or response.data is None or not response.data.items:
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

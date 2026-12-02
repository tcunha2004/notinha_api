import base64
import io
import os
from uuid import uuid4

import pytest
from PIL import Image

from workflow.extraction.nodes.extract import node as extract_node
from workflow.extraction.nodes.extract.models import (
    ExtractionOutput,
    ExtractionResponse,
    Store,
    TranscribedItem,
)
from workflow.extraction.nodes.extract.node import (
    MAX_LLM_IMAGE_BYTES,
    MAX_LLM_IMAGE_SIDE,
    UnreadableInvoice,
    _fit_for_llm,
)
from workflow.extraction.state import MediaType


def encode(img: Image.Image, fmt: str, **kwargs) -> bytes:
    buf = io.BytesIO()
    img.save(buf, fmt, **kwargs)
    return buf.getvalue()


def fit(data: bytes) -> tuple[Image.Image, str, bytes]:
    out, out_type = _fit_for_llm(data)
    assert len(out) <= MAX_LLM_IMAGE_BYTES
    return Image.open(io.BytesIO(out)), out_type, out


def test_huge_dimensions_shrink_to_max_side_keeping_aspect():
    data = encode(Image.new("RGB", (9000, 4500), "white"), "JPEG")
    img, media_type, _ = fit(data)
    assert img.format == "JPEG" and media_type == "image/jpeg"
    assert img.size == (MAX_LLM_IMAGE_SIDE, MAX_LLM_IMAGE_SIDE // 2)


def test_a_small_file_claiming_a_huge_size_is_refused_before_decoding(monkeypatch):
    # 10000 x 10000 one-bit PNG: a few KB on disk, ~300 MB once decoded to RGB.
    data = encode(Image.new("1", (10_000, 10_000)), "PNG")
    assert len(data) < 100_000
    decoded = []
    monkeypatch.setattr(Image.Image, "load", lambda self: decoded.append(1))
    with pytest.raises(UnreadableInvoice):
        _fit_for_llm(data)
    assert decoded == []


def test_a_huge_jpeg_is_decoded_at_a_reduced_scale(monkeypatch):
    # A 200 MP phone photo must not be decoded at full size (~600 MB) just to be shrunk.
    data = encode(Image.new("RGB", (8000, 8000), "white"), "JPEG")
    sizes = []
    transpose = extract_node.ImageOps.exif_transpose
    monkeypatch.setattr(
        extract_node.ImageOps,
        "exif_transpose",
        lambda img: (sizes.append(img.size), transpose(img))[1],
    )
    img, _, _ = fit(data)
    assert img.size == (MAX_LLM_IMAGE_SIDE, MAX_LLM_IMAGE_SIDE)
    assert sizes == [(2000, 2000)]  # 1/4 scale


def test_photo_between_3_75_and_5_mb_is_shrunk():
    # The old code only touched images over 5 MB.
    noise = Image.frombytes("RGB", (2000, 2000), os.urandom(2000 * 2000 * 3))
    data = encode(noise, "JPEG", quality=95)
    assert MAX_LLM_IMAGE_BYTES < len(data) <= 5 * 1024 * 1024
    img, _, out = fit(data)
    assert len(out) < len(data) and max(img.size) <= MAX_LLM_IMAGE_SIDE


def test_worst_case_noise_fits_without_a_byte_loop():
    side = MAX_LLM_IMAGE_SIDE * 2
    noise = Image.frombytes("RGB", (side, side), os.urandom(side * side * 3))
    img, _, out = fit(encode(noise, "PNG"))
    assert img.size == (MAX_LLM_IMAGE_SIDE, MAX_LLM_IMAGE_SIDE)
    assert len(out) <= MAX_LLM_IMAGE_BYTES


def test_exif_rotation_is_applied_before_reencoding():
    exif = Image.Exif()
    exif[0x0112] = 6  # stored sideways, display rotated 90 degrees clockwise
    left_red = Image.new("RGB", (200, 100), "blue")
    left_red.paste("red", (0, 0, 100, 100))
    img, _, _ = fit(encode(left_red, "JPEG", exif=exif))
    assert img.size == (100, 200)  # portrait now
    assert img.getexif().get(0x0112) is None
    # red half was on the left, after a 90 degrees clockwise turn it is on top
    top, bottom = img.getpixel((50, 20)), img.getpixel((50, 180))
    assert top[0] > 200 > top[2] and bottom[2] > 200 > bottom[0]


def test_png_with_alpha_becomes_rgb_jpeg_on_white():
    rgba = Image.new("RGBA", (300, 200), (0, 0, 0, 0))
    img, media_type, _ = fit(encode(rgba, "PNG"))
    assert (img.format, img.mode, media_type) == ("JPEG", "RGB", "image/jpeg")
    assert min(img.getpixel((150, 100))) > 245


def test_palette_png_with_transparency_becomes_rgb_jpeg():
    pal = Image.new("P", (50, 50))
    img, _, _ = fit(encode(pal, "PNG", transparency=0))
    assert img.mode == "RGB"


def test_16_bit_grayscale_png_is_scaled_not_clipped():
    gray = Image.new("I;16", (256, 1))
    gray.putdata([x * 256 for x in range(256)])  # 0 .. 65280
    img, _, _ = fit(encode(gray, "PNG"))
    assert img.getpixel((10, 0))[0] < 30 and img.getpixel((128, 0))[0] in range(
        110, 145
    )


@pytest.mark.parametrize(
    "data",
    [b"", b"not an image", encode(Image.new("RGB", (400, 400), "red"), "JPEG")[:300]],
)
def test_undecodable_bytes_are_unreadable_not_a_crash(data):
    with pytest.raises(UnreadableInvoice):
        _fit_for_llm(data)


def test_small_image_is_not_upscaled():
    img, _, _ = fit(encode(Image.new("RGB", (400, 300), "white"), "JPEG"))
    assert img.size == (400, 300)


def test_node_sends_shrunk_copy_and_keeps_original_in_state(monkeypatch):
    sent = []

    class LLM:
        def with_structured_output(self, _):
            return self

        def invoke(self, messages):
            sent.append(messages[1].content[0])
            return ExtractionResponse(
                data=ExtractionOutput(
                    store=Store(name="M", id="1", address="R"),
                    items=[TranscribedItem(raw_description="CAFE")],
                )
            )

    monkeypatch.setattr(extract_node, "LLM", LLM())
    original = encode(Image.new("RGB", (4000, 3000), "white"), "PNG")
    state = {
        "uuid": uuid4(),
        "user_id": "u",
        "image": original,
        "media_type": MediaType.PNG,
    }
    extract_node.node_extract_data(state)

    block = sent[0]
    assert block["mime_type"] == "image/jpeg"
    img = Image.open(io.BytesIO(base64.b64decode(block["base64"])))
    assert img.format == "JPEG" and max(img.size) == MAX_LLM_IMAGE_SIDE
    assert state["image"] is original  # S3 still gets the untouched original

"""Persistent raster worker, isolated from other PDFium callers."""
import base64
from collections import OrderedDict
import contextlib
import io
import json
from pathlib import Path
import sys

import pymupdf as fitz
from PIL import Image
import pypdfium2


def render(pdf, page, width, clip=None):
    if clip is None:
        with contextlib.closing(pypdfium2.PdfDocument(pdf)) as document:
            with contextlib.closing(document[page - 1]) as pdf_page:
                with contextlib.closing(pdf_page.render(scale=width / pdf_page.get_width(), draw_annots=False)) as bitmap:
                    return bitmap.to_pil().copy()
    with fitz.open(stream=pdf, filetype="pdf") as document:
        pdf_page = document[page - 1]
        x, y, w, h = clip
        region = fitz.Rect(x, y, x + w, y + h) & pdf_page.rect
        if region.is_empty:
            raise ValueError("Clip does not intersect the page")
        scale = width / region.width
        pixmap = pdf_page.get_pixmap(matrix=fitz.Matrix(scale, scale), clip=region, annots=False)
        return Image.frombytes("RGB", (pixmap.width, pixmap.height), pixmap.samples)


def encode(image, png=False):
    def save(current, **options):
        with io.BytesIO() as stream:
            current.save(stream, format="PNG" if png else "WEBP", **options)
            return stream.getvalue()

    if png:
        return save(image)
    result = save(image, lossless=True, method=1)
    if len(result) <= 520_000:
        return result
    while True:
        result = save(image, quality=86, method=1)
        if len(result) <= 520_000:
            return result
        image.thumbnail((max(1, int(image.width * 0.8)), max(1, int(image.height * 0.8))))


def main():
    output = sys.stdout.buffer
    documents = OrderedDict()
    with contextlib.redirect_stdout(sys.stderr):
        for row in sys.stdin.buffer:
            try:
                request = json.loads(row)
                key = request["build_id"]
                if "pdf_path" in request:
                    documents[key] = Path(request["pdf_path"]).read_bytes()
                elif "pdf" in request:
                    documents[key] = base64.b64decode(request["pdf"])
                documents.move_to_end(key)
                while len(documents) > 4:
                    documents.popitem(last=False)
                image = render(documents[key], request["page"], request["width"], request.get("clip"))
                image_bytes = encode(image, request.get("png", False))
                result = {"data": base64.b64encode(image_bytes).decode("ascii"),
                          "width_px": image.width, "height_px": image.height}
            except Exception as exc:
                result = {"error": str(exc)}
            output.write(json.dumps(result, separators=(",", ":")).encode() + b"\n")
            output.flush()


if __name__ == "__main__":
    main()

"""Native PDF text and CSV interim parsers. Scans never silently become empty text.

Docling/OCR/VLM qualification remains separate; this adapter uses already locked
pdfplumber 0.11.10 and preserves measured page coordinates, not invented locations.
"""

import csv
import io
import sys

import pdfplumber

from workbench.ingestion.text import PARSER_VERSION, Block, parse_text

# Remove csv's default 128 KiB field cap; chunk length is enforced separately.
csv.field_size_limit(sys.maxsize)


class DocumentParseError(ValueError):
    def __init__(self, code):
        self.code = code
        super().__init__(code)


def parser_version(media_type):
    return {
        "application/pdf": "pdfplumber-native-0.11.10-v1",
        "text/csv": "csv-rows-v1",
    }.get(media_type, PARSER_VERSION)


def parse_document(data, media_type):
    if media_type in {"text/plain", "text/markdown"}:
        return parse_text(data, markdown=media_type == "text/markdown")
    if media_type == "text/csv":
        return parse_csv(data)
    if media_type == "application/pdf":
        return parse_pdf(data)
    raise DocumentParseError("format_not_supported")


def parse_csv(data):
    text = data.decode("utf-8-sig")
    if "\x00" in text:
        raise DocumentParseError("binary_csv")
    rows = list(csv.reader(io.StringIO(text), strict=True))
    if not rows or not rows[0]:
        raise DocumentParseError("csv_size_or_header_invalid")
    header = rows[0]
    blocks = []

    def escape(x):
        return x.replace("|", "\\|").replace("\n", " ⏎ ")

    for i, row in enumerate(rows[1:], 2):
        if len(row) != len(header):
            raise DocumentParseError("csv_inconsistent_columns")
        if not any(row):
            continue
        body = (
            "| "
            + " | ".join(map(escape, header))
            + " |\n| "
            + " | ".join("---" for _ in header)
            + " |\n| "
            + " | ".join(map(escape, row))
            + " |"
        )
        blocks.append(
            Block(
                "table",
                body,
                None,
                None,
                [],
                source_locator={
                    "format": "csv",
                    "row_start": i,
                    "row_end": i,
                    "header_row": 1,
                    "column_start": 1,
                    "column_end": len(header),
                    "cells": row,
                    "headers": header,
                },
                extraction_method="table_serialization",
                quality_status="parsed",
            )
        )
    if not blocks:
        raise DocumentParseError("no_table_rows")
    return blocks


def parse_pdf(data):
    if not data.startswith(b"%PDF-"):
        raise DocumentParseError("invalid_pdf_signature")
    blocks = []
    try:
        with pdfplumber.open(io.BytesIO(data)) as pdf:
            if not pdf.pages:
                raise DocumentParseError("pdf_empty")
            for number, page in enumerate(pdf.pages, 1):
                words = page.extract_words()
                if not words:
                    raise DocumentParseError("ocr_required_not_configured")
                lines = []
                for word in sorted(words, key=lambda w: (round(w["top"] / 3), w["x0"])):
                    if not lines or abs(lines[-1][0]["top"] - word["top"]) > 3:
                        lines.append([])
                    lines[-1].append(word)
                for line in lines:
                    body = " ".join(w["text"] for w in line)
                    locator = {
                        "page": number,
                        "bbox": [
                            min(w["x0"] for w in line),
                            min(w["top"] for w in line),
                            max(w["x1"] for w in line),
                            max(w["bottom"] for w in line),
                        ],
                        "coordinate_origin": "top_left",
                        "coordinate_units": "pt",
                        "page_width": page.width,
                        "page_height": page.height,
                        "rotation": page.rotation,
                    }
                    blocks.append(
                        Block(
                            "paragraph",
                            body,
                            None,
                            None,
                            [],
                            source_locator=locator,
                            extraction_method="pdf_text_layer",
                            quality_status="reading_order_unverified",
                        )
                    )
                page.close()
    except DocumentParseError:
        raise
    except Exception:
        raise DocumentParseError("pdf_parse_failed") from None
    return blocks

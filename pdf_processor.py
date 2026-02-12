"""
PDF text extraction and field parsing.
Extracts raw text from tender PDFs and identifies key fields.
"""

import re
import logging
from dataclasses import dataclass, field, asdict
from pathlib import Path
from typing import Any

import pdfplumber

from config import PDF_MIN_TEXT_LENGTH

logger = logging.getLogger(__name__)


@dataclass
class ExtractedFields:
    """Structured fields extracted from a tender PDF."""
    bid_number: str = ""
    buyer_name: str = ""
    items_description: str = ""
    last_submission_date: str = ""
    emd_amount: str = ""
    eligibility_text: str = ""
    msme_exemption: str = ""
    total_value: str = ""
    raw_text: str = ""
    extraction_method: str = "pdfplumber"
    page_count: int = 0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def extract_text_from_pdf(file_path: str | Path) -> str:
    """
    Extract raw text from a PDF file.
    Returns the full text content.
    """
    path = Path(file_path)
    if not path.exists():
        logger.error(f"PDF not found: {path}")
        return ""

    try:
        full_text = ""
        with pdfplumber.open(str(path)) as pdf:
            for page in pdf.pages:
                page_text = page.extract_text()
                if page_text:
                    full_text += page_text + "\n\n"

        if len(full_text.strip()) < PDF_MIN_TEXT_LENGTH:
            logger.warning(
                f"Low text extraction ({len(full_text)} chars) from {path.name}. "
                f"May be image-based PDF — OCR fallback recommended."
            )

        logger.info(f"Extracted {len(full_text)} chars from {path.name}")
        return full_text.strip()

    except Exception as e:
        logger.error(f"PDF extraction error for {path.name}: {e}")
        return ""


def extract_fields(raw_text: str, bid_number: str = "") -> ExtractedFields:
    """
    Parse raw PDF text to extract structured tender fields.
    Uses pattern matching — does NOT infer missing values.
    """
    fields = ExtractedFields(
        bid_number=bid_number,
        raw_text=raw_text,
    )

    if not raw_text:
        return fields

    text_lower = raw_text.lower()

    # --- Bid Number ---
    bid_patterns = [
        r'bid\s*(?:no|number)[:\s]*([A-Z0-9/\-_]+)',
        r'tender\s*(?:no|number)[:\s]*([A-Z0-9/\-_]+)',
        r'GEM/\d{4}/B/\d+',
    ]
    for pattern in bid_patterns:
        match = re.search(pattern, raw_text, re.IGNORECASE)
        if match:
            fields.bid_number = match.group(0) if not match.groups() else match.group(1)
            break

    # --- Buyer Name ---
    buyer_patterns = [
        r'buyer\s*(?:name)?[:\s]*([^\n]+)',
        r'procuring\s*entity[:\s]*([^\n]+)',
        r'organization[:\s]*([^\n]+)',
        r'ministry\s*of\s*([^\n]+)',
    ]
    for pattern in buyer_patterns:
        match = re.search(pattern, raw_text, re.IGNORECASE)
        if match:
            fields.buyer_name = match.group(1).strip()[:200]
            break

    # --- Items / Work Description ---
    items_patterns = [
        r'item\s*description[:\s]*([^\n]+(?:\n[^\n]+){0,3})',
        r'description\s*of\s*(?:goods|services|works?)[:\s]*([^\n]+(?:\n[^\n]+){0,3})',
        r'subject\s*matter[:\s]*([^\n]+(?:\n[^\n]+){0,2})',
    ]
    for pattern in items_patterns:
        match = re.search(pattern, raw_text, re.IGNORECASE)
        if match:
            fields.items_description = match.group(1).strip()[:500]
            break

    # --- Last Submission Date ---
    date_patterns = [
        r'(?:last|final)\s*(?:date|submission)[:\s]*(\d{1,2}[-/]\w{3,}[-/]\d{4}\s*\d{1,2}:\d{2})',
        r'bid\s*(?:end|closing)\s*date[:\s]*(\d{1,2}[-/]\w{3,}[-/]\d{4})',
        r'submission\s*deadline[:\s]*([^\n]+)',
    ]
    for pattern in date_patterns:
        match = re.search(pattern, raw_text, re.IGNORECASE)
        if match:
            fields.last_submission_date = match.group(1).strip()
            break

    # --- EMD Amount ---
    emd_patterns = [
        r'(?:EMD|earnest\s*money)[:\s]*(?:Rs\.?\s*|INR\s*|₹\s*)?([\d,]+(?:\.\d{2})?)',
        r'bid\s*security[:\s]*(?:Rs\.?\s*|INR\s*|₹\s*)?([\d,]+(?:\.\d{2})?)',
    ]
    for pattern in emd_patterns:
        match = re.search(pattern, raw_text, re.IGNORECASE)
        if match:
            fields.emd_amount = match.group(1).strip()
            break

    # --- Total Value ---
    value_patterns = [
        r'(?:total|estimated)\s*(?:value|cost)[:\s]*(?:Rs\.?\s*|INR\s*|₹\s*)?([\d,]+(?:\.\d{2})?)',
    ]
    for pattern in value_patterns:
        match = re.search(pattern, raw_text, re.IGNORECASE)
        if match:
            fields.total_value = match.group(1).strip()
            break

    # --- Eligibility Text ---
    eligibility_markers = [
        'eligibility', 'eligible', 'qualification', 'pre-qualification',
        'bidder shall', 'bidder must', 'minimum criteria',
    ]
    _extract_section(raw_text, eligibility_markers, fields, 'eligibility_text', max_chars=1000)

    # --- MSME / Startup Exemption ---
    msme_markers = [
        'msme', 'micro', 'small and medium', 'startup', 'start-up',
        'exemption', 'relaxation', 'make in india',
    ]
    _extract_section(raw_text, msme_markers, fields, 'msme_exemption', max_chars=500)

    logger.info(
        f"Extracted fields for bid {fields.bid_number}: "
        f"buyer={'yes' if fields.buyer_name else 'no'}, "
        f"EMD={'yes' if fields.emd_amount else 'no'}, "
        f"eligibility={'yes' if fields.eligibility_text else 'no'}"
    )
    return fields


def _extract_section(
    raw_text: str,
    markers: list[str],
    fields: ExtractedFields,
    field_name: str,
    max_chars: int = 500,
) -> None:
    """Extract a section of text around marker keywords."""
    lines = raw_text.split('\n')
    relevant_lines: list[str] = []

    for i, line in enumerate(lines):
        line_lower = line.lower()
        if any(m in line_lower for m in markers):
            # Capture this line and a few surrounding lines
            start = max(0, i)
            end = min(len(lines), i + 5)
            for j in range(start, end):
                if lines[j].strip() and lines[j].strip() not in relevant_lines:
                    relevant_lines.append(lines[j].strip())

    if relevant_lines:
        text = '\n'.join(relevant_lines)[:max_chars]
        setattr(fields, field_name, text)


def process_pdf(file_path: str | Path, bid_number: str = "") -> ExtractedFields:
    """
    Full PDF processing pipeline: extract text → parse fields.
    """
    raw_text = extract_text_from_pdf(file_path)

    if not raw_text:
        logger.warning(f"No text extracted from {file_path}")
        return ExtractedFields(bid_number=bid_number, extraction_method="failed")

    # Count pages
    page_count = 0
    try:
        with pdfplumber.open(str(file_path)) as pdf:
            page_count = len(pdf.pages)
    except Exception:
        pass

    fields = extract_fields(raw_text, bid_number)
    fields.page_count = page_count
    return fields

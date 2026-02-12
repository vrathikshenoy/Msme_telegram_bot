"""
PDF storage and versioning module.
Manages structured file storage, SHA-256 hashing, and version tracking.
"""

import hashlib
import logging
import shutil
from dataclasses import dataclass, asdict
from datetime import datetime
from pathlib import Path
from typing import Any

from config import BIDS_DIR

logger = logging.getLogger(__name__)


@dataclass
class PDFMetadata:
    """Metadata for a stored PDF file."""
    bid_number: str
    pdf_type: str           # 'tender', 'boq', 'corrigendum'
    file_path: str
    file_hash: str
    download_date: str
    file_size: int = 0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _compute_sha256(file_path: str | Path) -> str:
    """Compute SHA-256 hash of a file."""
    sha256 = hashlib.sha256()
    with open(file_path, "rb") as f:
        for chunk in iter(lambda: f.read(8192), b""):
            sha256.update(chunk)
    return sha256.hexdigest()


def _get_bid_dir(bid_number: str) -> Path:
    """Get or create the directory for a specific bid."""
    # Sanitize bid number for filesystem
    safe_name = bid_number.replace("/", "_").replace("\\", "_").replace(" ", "_")
    bid_dir = BIDS_DIR / safe_name
    bid_dir.mkdir(parents=True, exist_ok=True)
    return bid_dir


def store_pdf(
    bid_number: str,
    pdf_type: str,
    source_path: str | Path,
    existing_hash: str | None = None,
) -> PDFMetadata | None:
    """
    Store a PDF file in the structured directory.
    Returns metadata if stored (new or updated), None if identical file exists.
    
    Args:
        bid_number: The bid identifier
        pdf_type: Type of PDF ('tender', 'boq', 'corrigendum')
        source_path: Path to the downloaded PDF
        existing_hash: If provided, skip storage if hash matches
    """
    source = Path(source_path)
    if not source.exists():
        logger.error(f"Source file not found: {source}")
        return None

    # Compute hash of the new file
    new_hash = _compute_sha256(source)

    # Check if identical file already exists
    if existing_hash and new_hash == existing_hash:
        logger.info(f"Bid {bid_number}: {pdf_type} PDF unchanged (hash match)")
        return None

    # Build target path
    bid_dir = _get_bid_dir(bid_number)
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    safe_name = bid_number.replace("/", "_").replace("\\", "_").replace(" ", "_")

    if pdf_type == "corrigendum":
        # Corrigendums get versioned filenames
        existing = list(bid_dir.glob(f"*_corrigendum_*.pdf"))
        version = len(existing) + 1
        filename = f"{safe_name}_corrigendum_{version}_{timestamp}.pdf"
    else:
        filename = f"{safe_name}_{pdf_type}.pdf"

    target_path = bid_dir / filename

    # Don't overwrite — if file exists with same name, add timestamp
    if target_path.exists():
        stem = target_path.stem
        target_path = bid_dir / f"{stem}_{timestamp}.pdf"

    # Copy file to storage
    shutil.copy2(str(source), str(target_path))
    file_size = target_path.stat().st_size

    metadata = PDFMetadata(
        bid_number=bid_number,
        pdf_type=pdf_type,
        file_path=str(target_path),
        file_hash=new_hash,
        download_date=datetime.now().isoformat(),
        file_size=file_size,
    )

    logger.info(
        f"Stored {pdf_type} PDF for bid {bid_number}: {target_path.name} "
        f"({file_size:,} bytes, hash={new_hash[:12]}...)"
    )
    return metadata


def get_existing_hash(bid_number: str, pdf_type: str) -> str | None:
    """Get the hash of the most recently stored PDF for a bid/type combo."""
    bid_dir = _get_bid_dir(bid_number)
    pattern = f"*_{pdf_type}*.pdf" if pdf_type != "tender" else f"*_tender.pdf"
    files = sorted(bid_dir.glob(pattern), key=lambda p: p.stat().st_mtime, reverse=True)

    if files:
        return _compute_sha256(files[0])
    return None


def list_bid_pdfs(bid_number: str) -> list[PDFMetadata]:
    """List all stored PDFs for a bid."""
    bid_dir = _get_bid_dir(bid_number)
    if not bid_dir.exists():
        return []

    pdfs: list[PDFMetadata] = []
    for pdf_file in sorted(bid_dir.glob("*.pdf")):
        # Determine type from filename
        name = pdf_file.name.lower()
        if "corrigendum" in name:
            pdf_type = "corrigendum"
        elif "boq" in name:
            pdf_type = "boq"
        else:
            pdf_type = "tender"

        pdfs.append(PDFMetadata(
            bid_number=bid_number,
            pdf_type=pdf_type,
            file_path=str(pdf_file),
            file_hash=_compute_sha256(pdf_file),
            download_date=datetime.fromtimestamp(pdf_file.stat().st_mtime).isoformat(),
            file_size=pdf_file.stat().st_size,
        ))

    return pdfs

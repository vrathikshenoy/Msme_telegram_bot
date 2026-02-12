"""
Pipeline orchestrator — end-to-end flow for tender intelligence.
Scrape → Download → Extract → Analyze → Match → Notify.

Rate-limit-aware: centralized rate limiter, keyword pre-filtering, cached summaries.
"""

import asyncio
import logging
import tempfile
from pathlib import Path
from typing import Any

from config import ensure_dirs, SCRAPER_DEFAULT_PAGES
from gem_scraper import GemScraper, BidCard, download_bid_pdf, CaptchaDetected
from storage import store_pdf, get_existing_hash
from pdf_processor import process_pdf
from database import (
    upsert_bid,
    save_pdf_record,
    update_pdf_text,
    get_pdf_hash,
    get_all_users,
    has_been_notified,
    record_notification,
    get_bid,
)
from ai_engine import summarize_eligibility, match_user_profile, keyword_pre_filter, _keyword_match
from rate_limiter import get_limiter

logger = logging.getLogger(__name__)


async def run_pipeline(
    num_pages: int = SCRAPER_DEFAULT_PAGES,
    keyword: str | None = None,
    bot: Any = None,
) -> dict[str, int]:
    """
    Full pipeline execution:
    1. Scrape bid listings from GeM BidPlus
    2. Download PDFs for new/updated bids
    3. Extract text from PDFs
    4. Summarize eligibility via AI (rate-limited)
    5. Keyword pre-filter per user (no AI call)
    6. AI match only for keyword-matched users (rate-limited)
    7. Send Telegram notifications

    Returns stats dict.
    """
    ensure_dirs()
    limiter = get_limiter()

    # Prevent concurrent pipeline runs
    if limiter.pipeline_lock.locked():
        logger.warning("Pipeline already running, waiting for lock...")
    async with limiter.pipeline_lock:
        stats = {
            "pages_scraped": 0,
            "bids_found": 0,
            "new_bids": 0,
            "pdfs_downloaded": 0,
            "pdfs_processed": 0,
            "ai_calls": 0,
            "ai_skipped": 0,
            "notifications_sent": 0,
            "errors": 0,
        }

        # Step 1: Scrape bid listings
        logger.info(f"Pipeline: starting scrape ({num_pages} pages, keyword={keyword})")
        scraper = GemScraper()
        bid_cards: list[BidCard] = []

        try:
            await scraper.start()
            bid_cards = await scraper.scrape_pages(num_pages=num_pages, keyword=keyword)
            stats["pages_scraped"] = num_pages
            stats["bids_found"] = len(bid_cards)
        except CaptchaDetected as e:
            logger.critical(f"Pipeline halted: {e}")
            stats["errors"] += 1
            return stats
        except Exception as e:
            logger.error(f"Scraping error: {e}", exc_info=True)
            stats["errors"] += 1
            return stats
        finally:
            await scraper.stop()

        if not bid_cards:
            logger.info("Pipeline: no bids found")
            return stats

        # Step 2: Save bids to DB
        new_bids: list[BidCard] = []
        for card in bid_cards:
            try:
                is_new = await upsert_bid(card.to_dict())
                if is_new:
                    new_bids.append(card)
                    stats["new_bids"] += 1
            except Exception as e:
                logger.error(f"DB error for bid {card.bid_number}: {e}")
                stats["errors"] += 1

        logger.info(f"Pipeline: {stats['new_bids']} new bids out of {stats['bids_found']}")

        # Step 3: Download PDFs and process
        users = await get_all_users()

        for bid_idx, card in enumerate(new_bids):
            if not card.bid_id:
                logger.warning(f"Bid {card.bid_number}: no bid_id, skipping PDF download")
                continue

            try:
                # Download PDF to temp file
                with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as tmp:
                    tmp_path = tmp.name

                success = await download_bid_pdf(card.bid_id, tmp_path)
                if not success:
                    stats["errors"] += 1
                    continue

                stats["pdfs_downloaded"] += 1

                # Store PDF with versioning
                existing_hash = await get_pdf_hash(card.bid_number, "tender")
                metadata = store_pdf(card.bid_number, "tender", tmp_path, existing_hash)

                if metadata is None:
                    logger.info(f"Bid {card.bid_number}: PDF unchanged, skipping")
                    Path(tmp_path).unlink(missing_ok=True)
                    continue

                # Save PDF record to DB
                pdf_id = await save_pdf_record(
                    card.bid_number, "tender", metadata.file_path, metadata.file_hash
                )

                # Extract text from PDF (local, no API call)
                extracted = process_pdf(metadata.file_path, card.bid_number)
                stats["pdfs_processed"] += 1

                # ── AI CALL 1: Summarize eligibility ──
                # Rate limiter handles pacing automatically
                structured_data = await summarize_eligibility(extracted.to_dict())
                ai_succeeded = not structured_data.get("summary", "").startswith("Tender for:")
                stats["ai_calls"] += 1

                # Save to DB (cache for future use)
                await update_pdf_text(pdf_id, extracted.raw_text, structured_data)

                # ── MATCHING: keyword pre-filter → AI only for matches ──
                if bot and users:
                    for user in users:
                        try:
                            if await has_been_notified(user["chat_id"], card.bid_number):
                                continue

                            # FAST: keyword pre-filter (zero API calls)
                            if not keyword_pre_filter(structured_data, user):
                                stats["ai_skipped"] += 1
                                logger.debug(f"Bid {card.bid_number}: skipped AI for user {user['chat_id']} (no keyword match)")
                                continue

                            # SLOW: AI matching (only for keyword-matched users)
                            # Skip AI match if summarization failed — use keyword fallback
                            if ai_succeeded:
                                match_result = await match_user_profile(structured_data, user)
                                stats["ai_calls"] += 1
                            else:
                                match_result = _keyword_match(structured_data, user)
                                stats["ai_skipped"] += 1

                            if match_result["status"] in ("ELIGIBLE", "POSSIBLY ELIGIBLE"):
                                await _send_notification(
                                    bot, user["chat_id"], card, structured_data, match_result
                                )
                                await record_notification(user["chat_id"], card.bid_number)
                                stats["notifications_sent"] += 1

                        except Exception as e:
                            logger.error(f"Matching error for user {user['chat_id']}: {e}")
                            stats["errors"] += 1

                # Cleanup temp file
                Path(tmp_path).unlink(missing_ok=True)

            except Exception as e:
                logger.error(f"Pipeline error for bid {card.bid_number}: {e}", exc_info=True)
                stats["errors"] += 1

        logger.info(
            f"Pipeline complete: {stats['new_bids']} new bids, "
            f"{stats['pdfs_processed']} PDFs, {stats['ai_calls']} AI calls, "
            f"{stats['ai_skipped']} AI skipped, {stats['notifications_sent']} notifications"
        )
        return stats


async def _send_notification(
    bot: Any,
    chat_id: int,
    card: BidCard,
    structured_data: dict[str, Any],
    match_result: dict[str, Any],
) -> None:
    """Send a tender notification to a user via Telegram."""
    import html as html_mod

    status_emoji = {
        "ELIGIBLE": "✅",
        "POSSIBLY ELIGIBLE": "🟡",
        "NOT ELIGIBLE": "❌",
    }

    emoji = status_emoji.get(match_result["status"], "🔵")
    bid_num = html_mod.escape(card.bid_number)
    items = html_mod.escape(card.items[:100]) if card.items else "N/A"
    dept = html_mod.escape(card.department[:100]) if card.department else "N/A"
    end_date = html_mod.escape(card.end_date) if card.end_date else "N/A"
    reason = html_mod.escape(match_result.get("reason", ""))
    status = match_result["status"]

    summary = structured_data.get("summary", "")
    if summary:
        summary = html_mod.escape(summary[:150])

    emd = structured_data.get("emd_required", "Not specified")
    msme = structured_data.get("msme_benefits", "None mentioned")

    msg = (
        f"{emoji} <b>Tender Alert: {status}</b>\n\n"
        f"📋 <b>Bid:</b> {bid_num}\n"
        f"📝 <b>Items:</b> {items}\n"
        f"🏢 <b>Dept:</b> {dept}\n"
        f"⏰ <b>Deadline:</b> {end_date}\n"
        f"💰 <b>EMD:</b> {emd}\n"
        f"🏭 <b>MSME:</b> {msme}\n\n"
        f"🤖 <b>Reason:</b> {reason}\n\n"
        f"ℹ️ <i>{summary}</i>\n\n"
        f"Use /details {bid_num} for full info"
    )

    try:
        await bot.send_message(chat_id=chat_id, text=msg, parse_mode="HTML")
    except Exception as e:
        logger.error(f"Telegram send error for {chat_id}: {e}")


async def check_corrigendum(bid_number: str, bot: Any = None) -> bool:
    """
    Check if a bid's PDF has been updated (corrigendum).
    Returns True if change detected and re-processed.
    """
    bid = await get_bid(bid_number)
    if not bid or not bid.get("bid_id"):
        return False

    # Download current PDF
    with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as tmp:
        tmp_path = tmp.name

    success = await download_bid_pdf(bid["bid_id"], tmp_path)
    if not success:
        Path(tmp_path).unlink(missing_ok=True)
        return False

    # Compare hash
    existing_hash = await get_pdf_hash(bid_number, "tender")
    metadata = store_pdf(bid_number, "corrigendum", tmp_path, existing_hash)

    if metadata is None:
        Path(tmp_path).unlink(missing_ok=True)
        return False

    # Change detected — re-process
    logger.info(f"Corrigendum detected for bid {bid_number}")
    pdf_id = await save_pdf_record(bid_number, "corrigendum", metadata.file_path, metadata.file_hash)

    extracted = process_pdf(metadata.file_path, bid_number)
    structured_data = await summarize_eligibility(extracted.to_dict())
    await update_pdf_text(pdf_id, extracted.raw_text, structured_data)

    # Notify affected users — with pre-filtering
    if bot:
        users = await get_all_users()
        for user in users:
            if await has_been_notified(user["chat_id"], bid_number, "corrigendum"):
                continue

            # Keyword pre-filter first
            if not keyword_pre_filter(structured_data, user):
                continue

            match_result = await match_user_profile(structured_data, user)
            if match_result["status"] in ("ELIGIBLE", "POSSIBLY ELIGIBLE"):
                bid_card = BidCard(bid_number=bid_number, bid_id=bid["bid_id"])
                await _send_notification(bot, user["chat_id"], bid_card, structured_data, match_result)
                await record_notification(user["chat_id"], bid_number, "corrigendum")

    Path(tmp_path).unlink(missing_ok=True)
    return True


# ─── Standalone execution ───────────────────────────────────────

if __name__ == "__main__":
    import sys
    logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(name)s - %(levelname)s - %(message)s")

    async def _main():
        from database import init_db
        await init_db()

        pages = int(sys.argv[1]) if len(sys.argv) > 1 else 2
        keyword = sys.argv[2] if len(sys.argv) > 2 else None

        stats = await run_pipeline(num_pages=pages, keyword=keyword, bot=None)
        print(f"\nPipeline results: {stats}")

    asyncio.run(_main())

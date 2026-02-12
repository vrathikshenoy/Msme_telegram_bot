"""
MSME Tender Intelligence Bot — Telegram bot for GeM BidPlus tender monitoring.
Scrapes bids, downloads PDFs, extracts eligibility, and sends targeted alerts.
"""

import logging
import logging.handlers
import asyncio
import json
import html
from datetime import datetime, time as dt_time
from typing import Any

from telegram import Update, BotCommand, ReplyKeyboardRemove
from telegram.ext import (
    ApplicationBuilder,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
    ConversationHandler,
)

from config import (
    TELEGRAM_BOT_TOKEN,
    ADMIN_CHAT_ID,
    PIPELINE_INTERVAL,
    DAILY_SYNC_HOUR,
    DAILY_SYNC_MINUTE,
    SCRAPER_DEFAULT_PAGES,
    LOG_FILE,
    LOG_FORMAT,
    LOG_LEVEL,
    LOG_MAX_BYTES,
    LOG_BACKUP_COUNT,
    validate_config,
)
from database import (
    init_db,
    register_user_step1,
    update_user_field,
    get_user,
    get_all_users,
    get_stats,
    get_recent_bids,
    search_bids,
    get_bid,
    get_bid_documents,
    has_been_notified,
    record_notification,
    delete_user,
    upsert_bid,
)
from ai_engine import check_relevance_batch
from pipeline import run_pipeline

logger = logging.getLogger(__name__)

# Conversation States
NAME, GSTN, BUSINESS_TYPE, SECTOR = range(4)


def setup_logging() -> None:
    """Configure structured logging with rotation."""
    root_logger = logging.getLogger()
    root_logger.setLevel(LOG_LEVEL)

    formatter = logging.Formatter(LOG_FORMAT)

    console = logging.StreamHandler()
    console.setFormatter(formatter)
    root_logger.addHandler(console)

    file_handler = logging.handlers.RotatingFileHandler(
        LOG_FILE, maxBytes=LOG_MAX_BYTES, backupCount=LOG_BACKUP_COUNT
    )
    file_handler.setFormatter(formatter)
    root_logger.addHandler(file_handler)


# ─── Onboarding Flow ────────────────────────────────────────────

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.message.reply_text(
        "👋 <b>Welcome to Tender Intelligence Bot!</b>\n\n"
        "I monitor GeM BidPlus for government tenders and alert you about relevant opportunities.\n\n"
        "📋 <b>Commands:</b>\n"
        "/setup — Create your business profile\n"
        "/profile — View your profile\n"
        "/keywords — Update search keywords\n"
        "/find &lt;keyword&gt; — Search tenders\n"
        "/details &lt;bid_number&gt; — Full bid details\n"
        "/health — Bot status\n"
        "/stop — Unsubscribe",
        parse_mode="HTML",
    )


async def setup_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    await update.message.reply_text(
        "Let's set up your profile! What is your name or company name?"
    )
    return NAME


async def setup_name(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    name = update.message.text.strip()
    await register_user_step1(update.effective_chat.id, name)
    await update.message.reply_text(
        f"Nice to meet you, {html.escape(name)}! "
        "Do you have a GSTN? (Send your GSTN or /skip)"
    )
    return GSTN


async def setup_gstn(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    gstn = update.message.text.strip()
    if gstn != "/skip":
        await update_user_field(update.effective_chat.id, "gstn", gstn)
    await update.message.reply_text(
        "What is your type of business? (e.g., Manufacturer, Service Provider, Trader)"
    )
    return BUSINESS_TYPE


async def setup_business(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    btype = update.message.text.strip()
    await update_user_field(update.effective_chat.id, "business_type", btype)
    await update.message.reply_text(
        "Which sector or products are you interested in?\n"
        "(e.g., Solar, Laptops, Construction, IT Services)\n\n"
        "These will be used to match tenders for you."
    )
    return SECTOR


async def setup_sector(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    sector = update.message.text.strip()
    chat_id = update.effective_chat.id
    await update_user_field(chat_id, "sector", sector)
    await update_user_field(chat_id, "keywords", sector)
    await update.message.reply_text(
        "✅ Profile complete! I'll start monitoring tenders for you.\n\n"
        "You'll receive alerts when matching bids appear on GeM.\n"
        "Use /find to search existing tenders.",
        reply_markup=ReplyKeyboardRemove(),
    )
    return ConversationHandler.END


async def cancel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    await update.message.reply_text("Setup cancelled.", reply_markup=ReplyKeyboardRemove())
    return ConversationHandler.END


# ─── Commands ────────────────────────────────────────────────────

async def profile_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = await get_user(update.effective_chat.id)
    if not user:
        await update.message.reply_text("No profile found. Use /setup to create one.")
        return

    msg = (
        f"👤 <b>Your Profile</b>\n\n"
        f"📛 <b>Name:</b> {html.escape(user.get('name') or '—')}\n"
        f"🏢 <b>GSTN:</b> {html.escape(user.get('gstn') or '—')}\n"
        f"💼 <b>Business:</b> {html.escape(user.get('business_type') or '—')}\n"
        f"🏭 <b>Sector:</b> {html.escape(user.get('sector') or '—')}\n"
        f"🔑 <b>Keywords:</b> {html.escape(user.get('keywords') or '—')}\n"
        f"📅 <b>Registered:</b> {user.get('created_at', '—')}\n\n"
        f"<i>Update keywords: /keywords solar, laptops, IT</i>"
    )
    await update.message.reply_text(msg, parse_mode="HTML")


async def update_keywords_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not context.args:
        await update.message.reply_text(
            "Usage: <code>/keywords solar, laptops, IT</code>", parse_mode="HTML"
        )
        return
    new_kw = " ".join(context.args).strip()
    user = await get_user(update.effective_chat.id)
    if not user:
        await update.message.reply_text("Please /setup first.")
        return
    await update_user_field(update.effective_chat.id, "keywords", new_kw)
    await update.message.reply_text(
        f"✅ Keywords updated: <b>{html.escape(new_kw)}</b>", parse_mode="HTML"
    )


async def stop_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    deleted = await delete_user(update.effective_chat.id)
    if deleted:
        await update.message.reply_text("✅ Unsubscribed. Use /setup to re-register.")
    else:
        await update.message.reply_text("No profile found.")


async def health_check(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    stats = await get_stats()
    msg = (
        f"📊 <b>Bot Status</b>\n\n"
        f"📡 Status: Active ✅\n"
        f"👥 Users: {stats['users']}\n"
        f"📋 Bids Tracked: {stats['bids']}\n"
        f"📄 PDFs Stored: {stats['pdfs']}\n"
        f"🔔 Notifications: {stats['notifications']}\n"
        f"🌐 Portal: GeM BidPlus\n"
        f"📅 {datetime.now().strftime('%Y-%m-%d %H:%M')}"
    )
    await update.message.reply_text(msg, parse_mode="HTML")


async def find_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not context.args:
        await update.message.reply_text("Usage: <code>/find solar</code>", parse_mode="HTML")
        return

    query = " ".join(context.args)

    # Step 1: Check local DB first
    results = await search_bids(query, limit=10)

    # Step 2: If DB is empty, live-scrape from GeM BidPlus
    if not results:
        await update.message.reply_text(
            f"🔍 No cached results for <b>{html.escape(query)}</b>. "
            f"Searching GeM BidPlus live...",
            parse_mode="HTML",
        )

        try:
            from gem_scraper import GemScraper, CaptchaDetected

            scraper = GemScraper()
            await scraper.start()
            try:
                cards = await scraper.scrape_pages(num_pages=2, keyword=query)
            except CaptchaDetected:
                await update.message.reply_text(
                    "🚨 Captcha detected on GeM portal. Please try again later."
                )
                return
            finally:
                await scraper.stop()

            if not cards:
                await update.message.reply_text(
                    f"No bids found on GeM BidPlus for <b>{html.escape(query)}</b>.",
                    parse_mode="HTML",
                )
                return

            # Save scraped bids to DB for future queries
            for card in cards:
                await upsert_bid(card.to_dict())

            # Convert cards to result dicts for display
            results = [card.to_dict() for card in cards[:10]]
            source_label = "🌐 Live from GeM BidPlus"

        except Exception as e:
            logger.error(f"Live scrape failed for '{query}': {e}", exc_info=True)
            await update.message.reply_text(
                "⚠️ Live search failed. Please try again later."
            )
            return
    else:
        source_label = "📦 From local database"

    # Step 3: Display results (up to 10)
    await update.message.reply_text(
        f"<b>{source_label}</b> — {len(results)} result(s) for <b>{html.escape(query)}</b>:",
        parse_mode="HTML",
    )

    for bid in results[:10]:
        bid_id = bid.get("bid_id", "")
        pdf_url = f"https://bidplus.gem.gov.in/showbidDocument/{bid_id}" if bid_id else ""
        pdf_line = f"\n🔗 <a href='{pdf_url}'>View Bid Document</a>" if pdf_url else ""

        msg = (
            f"📋 <b>Bid:</b> {html.escape(bid.get('bid_number', ''))}\n"
            f"📝 <b>Items:</b> {html.escape((bid.get('items') or '')[:100])}\n"
            f"🏢 <b>Dept:</b> {html.escape((bid.get('department') or '')[:100])}\n"
            f"📅 <b>Start:</b> {html.escape(bid.get('start_date') or '—')}\n"
            f"⏰ <b>End:</b> {html.escape(bid.get('end_date') or '—')}"
            f"{pdf_line}"
        )
        await update.message.reply_text(msg, parse_mode="HTML")


async def details_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not context.args:
        await update.message.reply_text(
            "Usage: <code>/details GEM/2026/B/123456</code>", parse_mode="HTML"
        )
        return

    bid_number = " ".join(context.args)
    bid = await get_bid(bid_number)

    if not bid:
        await update.message.reply_text(f"Bid not found: {html.escape(bid_number)}")
        return

    # Get PDF documents
    docs = await get_bid_documents(bid_number)
    structured_data = None
    for doc in docs:
        if doc.get("structured_data"):
            try:
                structured_data = json.loads(doc["structured_data"])
                break
            except json.JSONDecodeError:
                pass

    msg = f"📋 <b>Bid Details: {html.escape(bid_number)}</b>\n\n"
    msg += f"📝 <b>Items:</b> {html.escape((bid.get('items') or '')[:200])}\n"
    msg += f"🏢 <b>Dept:</b> {html.escape((bid.get('department') or '')[:200])}\n"
    msg += f"📅 <b>Start:</b> {html.escape(bid.get('start_date') or '—')}\n"
    msg += f"⏰ <b>End:</b> {html.escape(bid.get('end_date') or '—')}\n\n"

    if structured_data:
        msg += "<b>📊 AI Analysis:</b>\n"
        msg += f"📖 {html.escape(structured_data.get('summary', 'N/A')[:200])}\n\n"
        msg += f"💰 <b>EMD:</b> {html.escape(str(structured_data.get('emd_required', 'N/A')))}\n"
        msg += f"🏭 <b>MSME:</b> {html.escape(str(structured_data.get('msme_benefits', 'N/A')[:100]))}\n"

        reqs = structured_data.get("eligibility_requirements", [])
        if reqs:
            msg += "\n<b>📋 Eligibility:</b>\n"
            for r in reqs[:5]:
                msg += f"  • {html.escape(str(r)[:80])}\n"

        risks = structured_data.get("risk_indicators", [])
        if risks:
            msg += "\n<b>⚠️ Risks:</b>\n"
            for r in risks[:3]:
                msg += f"  • {html.escape(str(r)[:80])}\n"

    msg += f"\n📄 PDFs stored: {len(docs)}"

    await update.message.reply_text(msg, parse_mode="HTML")


# ─── Scheduled Jobs ─────────────────────────────────────────────

async def frequent_check(context: ContextTypes.DEFAULT_TYPE) -> None:
    logger.info("Starting frequent tender check...")
    try:
        stats = await run_pipeline(num_pages=3, bot=context.bot)
        logger.info(f"Frequent check results: {stats}")
    except Exception as e:
        logger.error(f"Frequent check failed: {e}", exc_info=True)


async def daily_full_scan(context: ContextTypes.DEFAULT_TYPE) -> None:
    logger.info("Starting daily full scan...")
    try:
        stats = await run_pipeline(num_pages=SCRAPER_DEFAULT_PAGES, bot=context.bot)
        logger.info(f"Daily scan results: {stats}")
    except Exception as e:
        logger.error(f"Daily scan failed: {e}", exc_info=True)


async def run_sync_manual(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if ADMIN_CHAT_ID and str(update.effective_chat.id) != str(ADMIN_CHAT_ID):
        await update.message.reply_text("⛔ Admin only.")
        return

    pages = int(context.args[0]) if context.args else SCRAPER_DEFAULT_PAGES
    await update.message.reply_text(f"🔄 Pipeline started ({pages} pages)...")

    task = asyncio.create_task(run_pipeline(num_pages=pages, bot=context.bot))
    task.add_done_callback(_task_done)


def _task_done(task: asyncio.Task) -> None:
    if task.exception():
        logger.error(f"Background task failed: {task.exception()}", exc_info=task.exception())
    else:
        logger.info(f"Background task complete: {task.result()}")


# ─── Startup ────────────────────────────────────────────────────

async def _set_commands(context: ContextTypes.DEFAULT_TYPE) -> None:
    await context.bot.set_my_commands([
        BotCommand("start", "Welcome & help"),
        BotCommand("setup", "Create profile"),
        BotCommand("profile", "View profile"),
        BotCommand("keywords", "Update keywords"),
        BotCommand("find", "Search tenders"),
        BotCommand("details", "Bid details"),
        BotCommand("health", "Bot status"),
        BotCommand("stop", "Unsubscribe"),
        BotCommand("sync", "Run scan (Admin)"),
    ])


def main() -> None:
    setup_logging()

    errors = validate_config()
    for err in errors:
        logger.warning(f"Config: {err}")

    if not TELEGRAM_BOT_TOKEN:
        logger.critical("TELEGRAM_BOT_TOKEN required. Exiting.")
        return

    # Init DB
    asyncio.get_event_loop().run_until_complete(init_db())

    # Ensure data directories
    from config import ensure_dirs
    ensure_dirs()

    app = ApplicationBuilder().token(TELEGRAM_BOT_TOKEN).build()

    # Onboarding conversation
    conv_handler = ConversationHandler(
        entry_points=[CommandHandler("setup", setup_start)],
        states={
            NAME: [MessageHandler(filters.TEXT & ~filters.COMMAND, setup_name)],
            GSTN: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, setup_gstn),
                CommandHandler("skip", setup_gstn),
            ],
            BUSINESS_TYPE: [MessageHandler(filters.TEXT & ~filters.COMMAND, setup_business)],
            SECTOR: [MessageHandler(filters.TEXT & ~filters.COMMAND, setup_sector)],
        },
        fallbacks=[CommandHandler("cancel", cancel)],
    )

    app.add_handler(conv_handler)
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("profile", profile_command))
    app.add_handler(CommandHandler("keywords", update_keywords_command))
    app.add_handler(CommandHandler("stop", stop_command))
    app.add_handler(CommandHandler("health", health_check))
    app.add_handler(CommandHandler("find", find_command))
    app.add_handler(CommandHandler("details", details_command))
    app.add_handler(CommandHandler("sync", run_sync_manual))

    # Jobs
    app.job_queue.run_once(_set_commands, when=1)
    app.job_queue.run_repeating(frequent_check, interval=PIPELINE_INTERVAL, first=30)
    app.job_queue.run_daily(
        daily_full_scan, time=dt_time(hour=DAILY_SYNC_HOUR, minute=DAILY_SYNC_MINUTE)
    )

    logger.info("🚀 Tender Intelligence Bot starting...")
    app.run_polling()


if __name__ == "__main__":
    main()
"""
Playwright-based scraper for GeM BidPlus portal.
Navigates the bid listing, parses bid cards, and downloads tender PDFs.
"""

import asyncio
import logging
import re
from dataclasses import dataclass, field, asdict
from typing import Any

import httpx
from playwright.async_api import async_playwright, Page, Browser, BrowserContext

from config import (
    GEM_ALL_BIDS_URL,
    GEM_BID_DOCUMENT_URL,
    SCRAPER_HEADLESS,
    SCRAPER_PAGE_LOAD_TIMEOUT,
    SCRAPER_NAV_TIMEOUT,
    SCRAPER_DEFAULT_PAGES,
    SCRAPER_INTER_PAGE_DELAY,
    SCRAPER_DOWNLOAD_TIMEOUT,
    USER_AGENT,
)

logger = logging.getLogger(__name__)

# ─── Verified selectors (from debug_scrape.py output) ──────────
SEL_BID_CARD = ".card"                  # each bid is in a div.card
SEL_BID_LINK = "a.bid_no_hover"        # bid number link inside each card
SEL_SEARCH_INPUT = "#searchBid"
SEL_SEARCH_BUTTON = "#searchBidRA"
SEL_PAGINATION = "a.page-link"


@dataclass
class BidCard:
    """Represents a single bid from the listing page."""
    bid_number: str = ""
    bid_id: str = ""           # numeric ID from showbidDocument URL
    items: str = ""
    quantity: str = ""
    department: str = ""
    start_date: str = ""
    end_date: str = ""
    bid_type: str = ""
    has_corrigendum: bool = False
    corrigendum_url: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class CaptchaDetected(Exception):
    """Raised when a captcha is detected on the portal."""
    pass


class GemScraper:
    """Browser automation scraper for GeM BidPlus."""

    def __init__(self) -> None:
        self._browser: Browser | None = None
        self._context: BrowserContext | None = None
        self._page: Page | None = None

    async def start(self) -> None:
        """Launch browser and create page."""
        pw = await async_playwright().start()
        self._browser = await pw.chromium.launch(headless=SCRAPER_HEADLESS)
        self._context = await self._browser.new_context(
            user_agent=USER_AGENT,
            viewport={"width": 1280, "height": 900},
        )
        self._page = await self._context.new_page()
        self._page.set_default_timeout(SCRAPER_NAV_TIMEOUT)
        logger.info("Browser started (headless=%s)", SCRAPER_HEADLESS)

    async def stop(self) -> None:
        """Close browser."""
        if self._browser:
            await self._browser.close()
            self._browser = None
        logger.info("Browser stopped")

    async def _check_captcha(self) -> None:
        """Check for captcha on current page. Raises CaptchaDetected if found."""
        page = self._page
        captcha_selectors = [
            "#captcha", ".captcha", "[id*='captcha']", "[class*='captcha']",
            "img[src*='captcha']", ".g-recaptcha", "#recaptcha",
        ]
        for sel in captcha_selectors:
            if await page.query_selector(sel):
                logger.critical("🚨 CAPTCHA DETECTED! Human intervention required.")
                raise CaptchaDetected(
                    "Captcha detected on the portal. Please solve it manually and retry."
                )

    async def _wait_for_bids(self, timeout: int = 15000) -> None:
        """Wait until bid cards are rendered on the page."""
        page = self._page
        try:
            await page.wait_for_selector(SEL_BID_LINK, timeout=timeout)
        except Exception:
            # JS rendering can be slow — give it extra time
            logger.warning("Bid cards not found after initial wait, waiting longer...")
            await asyncio.sleep(8)

    async def navigate_to_bids(self, page_num: int = 1) -> None:
        """Navigate to the bid listing page."""
        url = f"{GEM_ALL_BIDS_URL}#page-{page_num}"
        await self._page.goto(url, wait_until="networkidle", timeout=SCRAPER_PAGE_LOAD_TIMEOUT)
        await self._wait_for_bids()
        await self._check_captcha()
        logger.info(f"Navigated to bid listing page {page_num}")

    async def search_bids(self, keyword: str) -> None:
        """Search for bids using the keyword search box."""
        page = self._page
        await self.navigate_to_bids(1)

        # Use JavaScript to fill search input (avoids visibility issues in headless)
        filled = await page.evaluate("""(keyword) => {
            const input = document.querySelector('#searchBid');
            if (input) {
                input.scrollIntoView({behavior: 'instant', block: 'center'});
                input.value = keyword;
                input.dispatchEvent(new Event('input', { bubbles: true }));
                input.dispatchEvent(new Event('change', { bubbles: true }));
                return true;
            }
            return false;
        }""", keyword)

        if not filled:
            logger.warning("Search input #searchBid not found, trying unfiltered listing")
            return

        await asyncio.sleep(1)

        # Click search button
        search_btn = await page.query_selector(SEL_SEARCH_BUTTON)
        if search_btn:
            await search_btn.scroll_into_view_if_needed()
            await search_btn.click()
        else:
            # Fallback: press Enter
            await page.press(SEL_SEARCH_INPUT, "Enter")

        # Wait for results to reload (AJAX-based, no full page reload)
        await asyncio.sleep(5)
        await self._wait_for_bids(timeout=10000)
        await self._check_captcha()
        logger.info(f"Searched for keyword: '{keyword}'")

    async def parse_bid_cards(self) -> list[BidCard]:
        """Parse all bid cards from the current page."""
        page = self._page
        await self._check_captcha()

        cards: list[BidCard] = []

        # Use the verified selector: .card
        bid_elements = await page.query_selector_all(SEL_BID_CARD)
        logger.info(f"Found {len(bid_elements)} .card elements on page")

        for elem in bid_elements:
            try:
                card = BidCard()

                # Bid number and document ID
                bid_link = await elem.query_selector(SEL_BID_LINK)
                if not bid_link:
                    bid_link = await elem.query_selector("a[href*='showbidDocument']")
                if bid_link:
                    card.bid_number = (await bid_link.inner_text()).strip()
                    href = await bid_link.get_attribute("href") or ""
                    match = re.search(r"/showbidDocument/(\d+)", href)
                    if match:
                        card.bid_id = match.group(1)

                if not card.bid_number:
                    continue

                # Parse all text content for structured extraction
                full_text = await elem.inner_text()
                lines = [l.strip() for l in full_text.split("\n") if l.strip()]

                for i, line in enumerate(lines):
                    if line.startswith("Items:"):
                        card.items = line.replace("Items:", "").strip()
                    elif line.startswith("Quantity:"):
                        card.quantity = line.replace("Quantity:", "").strip()
                    elif "Department Name And Address" in line:
                        # Department info is on the following lines
                        dept_parts = []
                        for j in range(i + 1, min(i + 4, len(lines))):
                            next_line = lines[j]
                            if any(k in next_line for k in ["Start Date", "End Date", "Items", "Quantity", "BID NO"]):
                                break
                            dept_parts.append(next_line)
                        card.department = " | ".join(dept_parts)
                    elif line.startswith("Start Date:"):
                        card.start_date = line.replace("Start Date:", "").strip()
                    elif line.startswith("End Date:"):
                        card.end_date = line.replace("End Date:", "").strip()

                # Check for corrigendum
                corr_elem = await elem.query_selector("[onclick*='corrigendum'], a[href*='corrigendum']")
                if not corr_elem:
                    # Also check for text mentioning corrigendum
                    if "Corrigendum" in full_text or "View Corrigendum" in full_text:
                        card.has_corrigendum = True

                cards.append(card)

            except Exception as e:
                logger.error(f"Error parsing bid card: {e}")
                continue

        logger.info(f"Parsed {len(cards)} bid cards from current page")
        return cards

    async def go_to_page(self, page_num: int) -> None:
        """Navigate to a specific page using pagination."""
        page = self._page

        # Try clicking the pagination link
        pagi_link = await page.query_selector(f"a.page-link[href='#page-{page_num}']")
        if not pagi_link:
            pagi_link = await page.query_selector(f"a[href*='#page-{page_num}']")

        if pagi_link:
            await pagi_link.scroll_into_view_if_needed()
            await pagi_link.click()
            await asyncio.sleep(SCRAPER_INTER_PAGE_DELAY + 2)
            await self._wait_for_bids()
            await self._check_captcha()
            logger.info(f"Navigated to page {page_num}")
        else:
            # Fall back to direct URL navigation
            await self.navigate_to_bids(page_num)

    async def scrape_pages(
        self,
        num_pages: int = SCRAPER_DEFAULT_PAGES,
        keyword: str | None = None,
    ) -> list[BidCard]:
        """Scrape multiple pages of bid listings."""
        all_cards: list[BidCard] = []

        if keyword:
            await self.search_bids(keyword)
        else:
            await self.navigate_to_bids(1)

        # Parse first page
        cards = await self.parse_bid_cards()
        all_cards.extend(cards)

        # Parse additional pages
        for page_num in range(2, num_pages + 1):
            try:
                await self.go_to_page(page_num)
                cards = await self.parse_bid_cards()
                all_cards.extend(cards)
                await asyncio.sleep(SCRAPER_INTER_PAGE_DELAY)
            except CaptchaDetected:
                raise
            except Exception as e:
                logger.error(f"Error on page {page_num}: {e}")
                continue

        logger.info(f"Total: scraped {len(all_cards)} bids from {num_pages} pages")
        return all_cards


async def download_bid_pdf(bid_id: str, save_path: str) -> bool:
    """Download a bid PDF using httpx (faster than browser download)."""
    url = f"{GEM_BID_DOCUMENT_URL}/{bid_id}"
    headers = {"User-Agent": USER_AGENT}

    try:
        async with httpx.AsyncClient(follow_redirects=True) as client:
            response = await client.get(url, headers=headers, timeout=SCRAPER_DOWNLOAD_TIMEOUT)
            response.raise_for_status()

            # Verify it's actually a PDF
            content_type = response.headers.get("content-type", "")
            if "pdf" not in content_type.lower() and not response.content[:5] == b"%PDF-":
                logger.warning(f"Bid {bid_id}: response is not a PDF (content-type: {content_type})")
                return False

            with open(save_path, "wb") as f:
                f.write(response.content)

            logger.info(f"Downloaded PDF for bid {bid_id} → {save_path}")
            return True

    except httpx.HTTPStatusError as e:
        logger.error(f"HTTP error downloading bid {bid_id}: {e.response.status_code}")
    except Exception as e:
        logger.error(f"Error downloading bid {bid_id}: {e}")

    return False

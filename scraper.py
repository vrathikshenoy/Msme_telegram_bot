"""
Async web scraper for eProcure.gov.in tenders.
Features: retry with exponential backoff, dynamic page detection, structured logging.
"""

import httpx
from bs4 import BeautifulSoup
import asyncio
import logging
from typing import Any

from tenacity import retry, stop_after_attempt, wait_exponential, retry_if_exception_type

from config import BASE_URL, SCRAPE_TIMEOUT, SCRAPE_RETRY_ATTEMPTS, SCRAPE_INTER_BATCH_DELAY, USER_AGENT

logger = logging.getLogger(__name__)


@retry(
    stop=stop_after_attempt(SCRAPE_RETRY_ATTEMPTS),
    wait=wait_exponential(multiplier=1, min=2, max=10),
    retry=retry_if_exception_type((httpx.HTTPStatusError, httpx.ConnectError, httpx.ReadTimeout)),
    before_sleep=lambda rs: logger.warning(f"Retry attempt {rs.attempt_number} for scrape request"),
)
async def scrape_page_async(client: httpx.AsyncClient, page_num: int) -> list[dict[str, Any]]:
    """Scrape a single page asynchronously with retry logic."""
    params = {"page": page_num}
    headers = {"User-Agent": USER_AGENT}

    response = await client.get(BASE_URL, params=params, headers=headers, timeout=SCRAPE_TIMEOUT)
    response.raise_for_status()

    soup = BeautifulSoup(response.content, "html.parser")
    tenders: list[dict[str, Any]] = []
    tables = soup.find_all("table")

    for table in tables:
        rows = table.find_all("tr")
        for row in rows[1:]:
            cols = row.find_all("td")
            if len(cols) >= 6:
                tenders.append({
                    "sl_no": cols[0].text.strip(),
                    "published_date": cols[1].text.strip(),
                    "closing_date": cols[2].text.strip(),
                    "opening_date": cols[3].text.strip(),
                    "tender_title_ref": cols[4].text.strip(),
                    "organization": cols[5].text.strip(),
                })

    logger.debug(f"Page {page_num}: scraped {len(tenders)} tenders")
    return tenders


async def get_total_pages(client: httpx.AsyncClient) -> int:
    """Detect total number of pages from the portal's pagination."""
    from config import DEFAULT_TOTAL_PAGES

    headers = {"User-Agent": USER_AGENT}
    try:
        response = await client.get(BASE_URL, params={"page": 1}, headers=headers, timeout=SCRAPE_TIMEOUT)
        response.raise_for_status()
        soup = BeautifulSoup(response.content, "html.parser")

        # Look for pagination links — the last page number
        pagination = soup.find_all("a", href=True)
        max_page = 0
        for link in pagination:
            href = link.get("href", "")
            if "page=" in href:
                try:
                    page_num = int(href.split("page=")[-1].split("&")[0])
                    max_page = max(max_page, page_num)
                except ValueError:
                    continue

        if max_page > 0:
            logger.info(f"Detected total pages from portal: {max_page}")
            return max_page
        else:
            logger.warning(f"Could not detect total pages, using default: {DEFAULT_TOTAL_PAGES}")
            return DEFAULT_TOTAL_PAGES

    except Exception as e:
        logger.error(f"Error detecting total pages: {e}. Using default: {DEFAULT_TOTAL_PAGES}")
        return DEFAULT_TOTAL_PAGES


async def scrape_multiple_pages(
    start_page: int,
    end_page: int,
    batch_size: int = 10
) -> list[dict[str, Any]]:
    """Fetch a range of pages in parallel batches with retry support."""
    all_tenders: list[dict[str, Any]] = []

    async with httpx.AsyncClient(limits=httpx.Limits(max_connections=batch_size)) as client:
        for i in range(start_page, end_page + 1, batch_size):
            batch_end = min(i + batch_size - 1, end_page)
            tasks = [scrape_page_async(client, p) for p in range(i, batch_end + 1)]
            results = await asyncio.gather(*tasks, return_exceptions=True)

            for idx, res in enumerate(results):
                if isinstance(res, Exception):
                    logger.error(f"Page {i + idx} failed after retries: {res}")
                else:
                    all_tenders.extend(res)

            # Polite delay between batches
            await asyncio.sleep(SCRAPE_INTER_BATCH_DELAY)

    logger.info(f"Scraped pages {start_page}-{end_page}: {len(all_tenders)} total tenders")
    return all_tenders
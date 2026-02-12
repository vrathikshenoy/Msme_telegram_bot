"""
AI-powered tender intelligence using Google Gemini.
Eligibility summarization, risk detection, and user profile matching.

Uses centralized rate limiter, Pydantic structured output, and Gemini 2.5 Flash.
"""

import asyncio
import json
import logging
from typing import Any

from google import genai

from config import GOOGLE_API_KEY, GEMINI_MODEL
from rate_limiter import get_limiter
from schemas import TenderSummary, MatchResult

logger = logging.getLogger(__name__)


def _get_gemini_client() -> genai.Client | None:
    if not GOOGLE_API_KEY:
        return None
    return genai.Client(api_key=GOOGLE_API_KEY)


async def _call_gemini(
    client: genai.Client,
    prompt: str,
    schema: type,
) -> str | None:
    """
    Call Gemini with rate limiting and structured output.
    Uses Pydantic schema for guaranteed valid JSON.
    Returns response text or None on failure.
    """
    limiter = get_limiter()

    for attempt in range(2):  # at most 1 retry
        await limiter.acquire()

        try:
            response = await asyncio.to_thread(
                client.models.generate_content,
                model=GEMINI_MODEL,
                contents=prompt,
                config={
                    "response_mime_type": "application/json",
                    "response_json_schema": schema.model_json_schema(),
                },
            )
            return response.text.strip()

        except Exception as e:
            err_str = str(e).lower()
            if "rate" in err_str or "429" in err_str or "quota" in err_str or "resource" in err_str:
                limiter.report_rate_limit()
                if attempt == 0:
                    logger.warning("Rate limited, will retry after global backoff")
                    continue
                else:
                    logger.error("Rate limited on retry, giving up")
                    return None
            else:
                logger.error(f"Gemini API error: {e}")
                return None

    return None


# ─── Eligibility Summarization ──────────────────────────────────

async def summarize_eligibility(extracted_fields: dict[str, Any]) -> dict[str, Any]:
    """
    Summarize tender eligibility from extracted PDF text.
    Returns structured dict with eligibility summary, requirements, and risk indicators.
    """
    client = _get_gemini_client()

    if not client:
        return _basic_summary(extracted_fields)

    raw_text = extracted_fields.get("raw_text", "")
    if not raw_text:
        return _basic_summary(extracted_fields)

    # Truncate to avoid token limits
    text_for_ai = raw_text[:4000]

    prompt = f"""
    SYSTEM: You are a tender eligibility analyst for MSME bidders in India.
    TASK: Summarize the following tender document. Be factual and descriptive only.
    
    RULES:
    1. Do NOT provide legal advice or recommendations.
    2. Output must be descriptive, not prescriptive.
    3. Only state what the document says, never infer.
    
    TENDER TEXT:
    {text_for_ai}
    """

    text = await _call_gemini(client, prompt, TenderSummary)
    if text:
        try:
            result = TenderSummary.model_validate_json(text)
            logger.info("AI eligibility summary generated")
            return result.model_dump()
        except Exception as e:
            logger.error(f"Pydantic validation error: {e}")

    return _basic_summary(extracted_fields)


def _basic_summary(fields: dict[str, Any]) -> dict[str, Any]:
    """Basic summary from extracted fields without AI."""
    return {
        "summary": f"Tender for: {fields.get('items_description', 'N/A')}",
        "buyer": fields.get("buyer_name", "Not specified"),
        "items": fields.get("items_description", "Not specified"),
        "estimated_value": fields.get("total_value", "Not specified"),
        "emd_required": fields.get("emd_amount", "Not specified"),
        "submission_deadline": fields.get("last_submission_date", "Not specified"),
        "eligibility_requirements": [],
        "msme_benefits": fields.get("msme_exemption", "None mentioned"),
        "risk_indicators": [],
        "bid_type": "unknown",
    }


# ─── User Profile Matching ──────────────────────────────────────

def keyword_pre_filter(
    structured_data: dict[str, Any],
    user_profile: dict[str, Any],
) -> bool:
    """
    Fast keyword check BEFORE calling AI. Returns True if there's any
    keyword overlap (worth sending to AI), False if clearly irrelevant.
    """
    keywords = [k.strip().lower() for k in user_profile.get("keywords", "").split(",") if k.strip()]
    if not keywords:
        return False

    text = " ".join([
        structured_data.get("summary", ""),
        structured_data.get("items", ""),
        structured_data.get("buyer", ""),
        str(structured_data.get("eligibility_requirements", "")),
    ]).lower()

    return any(k in text for k in keywords)


async def match_user_profile(
    structured_data: dict[str, Any],
    user_profile: dict[str, Any],
) -> dict[str, Any]:
    """
    Match tender against user profile.
    Returns: status (ELIGIBLE / POSSIBLY ELIGIBLE / NOT ELIGIBLE) + reason.
    """
    client = _get_gemini_client()

    # Keyword-based fallback
    if not client:
        return _keyword_match(structured_data, user_profile)

    keywords = user_profile.get("keywords", "")
    sector = user_profile.get("sector", "")
    business_type = user_profile.get("business_type", "")

    prompt = f"""
    SYSTEM: You are a tender eligibility matcher for MSME bidders.
    TASK: Determine if this tender is relevant to the user's business.
    
    RULES:
    1. Be conservative — mark as NOT ELIGIBLE if clearly unrelated.
    2. Use POSSIBLY ELIGIBLE when partial match exists.
    3. Always provide a human-readable reason.
    4. Do NOT provide legal advice.
    
    USER PROFILE:
    - Keywords: {keywords}
    - Sector: {sector}
    - Business Type: {business_type}
    
    TENDER SUMMARY:
    {json.dumps(structured_data, indent=2)[:2000]}
    """

    text = await _call_gemini(client, prompt, MatchResult)
    if text:
        try:
            result = MatchResult.model_validate_json(text)
            return result.model_dump()
        except Exception as e:
            logger.error(f"Pydantic validation error: {e}")

    return _keyword_match(structured_data, user_profile)


def _keyword_match(
    structured_data: dict[str, Any],
    user_profile: dict[str, Any],
) -> dict[str, Any]:
    """Simple keyword-based matching fallback — zero API calls."""
    keywords = [k.strip().lower() for k in user_profile.get("keywords", "").split(",") if k.strip()]

    text = " ".join([
        structured_data.get("summary", ""),
        structured_data.get("items", ""),
        structured_data.get("buyer", ""),
    ]).lower()

    matched = [k for k in keywords if k in text]

    if matched:
        return {
            "status": "POSSIBLY ELIGIBLE",
            "reason": f"Keyword match: {', '.join(matched[:3])}",
            "confidence": 0.5,
        }

    return {
        "status": "NOT ELIGIBLE",
        "reason": "No keyword match found",
        "confidence": 0.3,
    }


# ─── Backward-Compatible Batch Check ────────────────────────────

async def check_relevance_batch(
    bids: list[dict[str, Any]],
    user_keywords: str,
) -> list[tuple[dict[str, Any], str, str]]:
    """
    Quick batch relevance check for bid listing data (no PDF needed).
    Uses keyword matching only — no AI calls (rate-limit safe).
    """
    user_profile = {"keywords": user_keywords}
    results: list[tuple[dict[str, Any], str, str]] = []

    for bid in bids:
        summary = {
            "summary": bid.get("items", ""),
            "items": bid.get("items", ""),
            "buyer": bid.get("department", ""),
        }
        match_result = _keyword_match(summary, user_profile)
        if match_result["status"] in ("ELIGIBLE", "POSSIBLY ELIGIBLE"):
            results.append((bid, match_result["status"], match_result["reason"]))

    return results

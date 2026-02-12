"""
Pydantic schemas for structured AI responses.
Used with Gemini's response_json_schema for guaranteed valid output.
"""

from typing import Literal

from pydantic import BaseModel, Field


class TenderSummary(BaseModel):
    """Structured summary of a tender document."""

    summary: str = Field(description="2-3 sentence overview of the tender")
    buyer: str = Field(description="Buyer or organization name")
    items: str = Field(description="What is being procured")
    estimated_value: str = Field(
        default="Not specified",
        description="Estimated value if mentioned",
    )
    emd_required: str = Field(
        default="Not specified",
        description="EMD amount or 'Not specified'",
    )
    submission_deadline: str = Field(
        default="Not specified",
        description="Submission deadline date or 'Not specified'",
    )
    eligibility_requirements: list[str] = Field(
        default_factory=list,
        description="List of key eligibility criteria from the document",
    )
    msme_benefits: str = Field(
        default="None mentioned",
        description="Any MSME/Startup exemptions mentioned, or 'None mentioned'",
    )
    risk_indicators: list[str] = Field(
        default_factory=list,
        description="Risk factors like inspections, reverse auctions, etc.",
    )
    bid_type: str = Field(
        default="unknown",
        description="Type of bid: product, service, or works",
    )


class MatchResult(BaseModel):
    """Result of matching a tender against a user profile."""

    status: Literal["ELIGIBLE", "POSSIBLY ELIGIBLE", "NOT ELIGIBLE"] = Field(
        description="Eligibility status"
    )
    reason: str = Field(
        description="Brief human-readable explanation, max 30 words"
    )
    confidence: float = Field(
        ge=0.0,
        le=1.0,
        description="Confidence score between 0.0 and 1.0",
    )

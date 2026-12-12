"""ad_studio 广告投放策划与创意合规工作台的强类型 L2 Artifact 契约（Phase 3）。"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class CompetitorItem(BaseModel):
    name: str
    url: str | None = None
    core_selling_points: list[str] = Field(default_factory=list)
    price_band: str | None = None
    ad_angles: list[str] = Field(default_factory=list)


class CompetitorIntelArtifact(BaseModel):
    brand_id: str | None = None
    summary: str
    competitors: list[CompetitorItem] = Field(default_factory=list)
    market_trends: list[str] = Field(default_factory=list)
    differentiation_opportunities: list[str] = Field(default_factory=list)
    citations: list[str] = Field(default_factory=list)


class ChannelAllocation(BaseModel):
    channel: str
    budget_cny: float = Field(..., ge=0)
    share_pct: float = Field(..., ge=0, le=100)
    estimated_impressions: int = Field(..., ge=0)
    estimated_clicks: int = Field(..., ge=0)
    estimated_conversions: int = Field(..., ge=0)
    estimated_cpa_cny: float = Field(..., ge=0)
    estimated_roas: float = Field(..., ge=0)
    audience_segments: list[str] = Field(default_factory=list)


class MediaPlanArtifact(BaseModel):
    summary: str
    total_budget_cny: float = Field(..., gt=0)
    target_aov_cny: float = Field(..., gt=0)
    allocations: list[ChannelAllocation] = Field(default_factory=list)
    blended_cpa_cny: float = Field(..., ge=0)
    blended_roas: float = Field(..., ge=0)
    assumptions: list[str] = Field(default_factory=list)


class ChannelCreative(BaseModel):
    channel: str
    headline: str
    body: str
    cta: str
    storyboard: list[str] = Field(default_factory=list)
    used_claims: list[str] = Field(default_factory=list)
    evidence_refs: list[str] = Field(default_factory=list)


class CreativePackArtifact(BaseModel):
    brand_id: str | None = None
    campaign_theme: str
    summary: str
    creatives: list[ChannelCreative] = Field(default_factory=list)


class ComplianceIssue(BaseModel):
    severity: Literal["high", "medium", "low"] = "high"
    location: str
    rule: str
    matched_text: str | None = None
    detail: str
    suggestion: str | None = None


class ComplianceReportArtifact(BaseModel):
    verdict: Literal["PASS", "REVISE", "REJECT"]
    score: int = Field(..., ge=0, le=100)
    summary: str
    checked_channels: list[str] = Field(default_factory=list)
    issues: list[ComplianceIssue] = Field(default_factory=list)


class PublishReceiptArtifact(BaseModel):
    campaign_id: str
    brand_id: str | None = None
    status: str
    sandbox_mode: bool = True
    channels: list[str] = Field(default_factory=list)
    total_budget_cny: float = 0.0
    published_at: str
    endpoint: str | None = None

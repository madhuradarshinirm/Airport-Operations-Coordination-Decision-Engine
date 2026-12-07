"""Data contracts for the Analysis Agent.

Think of these classes as "forms": the agent only accepts a filled-in
AnalysisRequest and always returns a filled-in AnalysisResult.
Pydantic checks every field, so bad data is rejected early.
"""

from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

from app.research_agent.schemas import DataMode, ErrorInfo, ResearchResult

SCHEMA_VERSION: Literal["1.0"] = "1.0"

# Shown wherever an estimate or recommendation appears (PRD section A8).
ADVISORY_DISCLAIMER = (
    "Advisory decision support only. All values are ESTIMATES produced by "
    "transparent simulated rules. This is not an ATC clearance, not an "
    "official forecast, and a human duty officer must make every decision."
)


class AnalysisStatus(str, Enum):
    """success = everything ran; partial_success = ran with gaps;
    no_data = nothing to analyse; failed = could not run."""

    success = "success"
    partial_success = "partial_success"
    no_data = "no_data"
    failed = "failed"


class FlightInput(BaseModel):
    """One flight to analyse. Can be typed in directly or loaded from the DB."""

    flight_number: str = Field(min_length=2, max_length=20)
    status: str = Field(default="SCHEDULED", max_length=20)
    delay_minutes: int = Field(default=0, ge=0, le=2000)
    origin_code: str | None = None
    destination_code: str | None = None

    @field_validator("flight_number", "status", mode="before")
    @classmethod
    def _clean_text(cls, v: Any) -> Any:
        return v.strip().upper() if isinstance(v, str) else v


class AnalysisRequest(BaseModel):
    """Everything the agent needs to start."""

    request_id: str
    workflow_id: str
    airport_code: str
    disruption_description: str = Field(default="", max_length=2000)
    flights: list[FlightInput] = Field(default_factory=list, max_length=50)
    affected_flights: list[str] = Field(default_factory=list, max_length=50)
    research_result: ResearchResult | None = None
    data_mode: DataMode | None = None

    @field_validator("airport_code", mode="before")
    @classmethod
    def _airport(cls, v: Any) -> str:
        if not isinstance(v, str):
            raise ValueError("airport_code must be a string.")
        code = v.strip().upper()
        if not (len(code) in (3, 4) and code.isalpha()):
            raise ValueError("airport_code must be 3 or 4 letters (IATA/ICAO).")
        return code


class WeatherAssessment(BaseModel):
    """Result of running the existing weather rules on the research evidence."""

    status: Literal["evaluated", "unavailable"]
    risk_level: Literal["LOW", "MEDIUM", "HIGH"] | None = None
    triggered_rules: int = 0
    messages: list[str] = Field(default_factory=list)
    inputs_used: dict[str, float | int | None] = Field(default_factory=dict)
    storm_code_detected: bool = False
    weather_source: str = "unavailable"
    data_type: str = "unavailable"


class FactorContribution(BaseModel):
    """One reason behind a score (matches 'top_factors' in PRD A7)."""

    factor: str
    value: str
    effect: Literal["increases", "neutral"] = "increases"
    impact: float


class DelayEstimate(BaseModel):
    """Delay estimate in the PRD A7 shape. Always labelled as an estimate."""

    delay_probability: float = Field(ge=0, le=1)
    expected_delay_minutes: int = Field(ge=0)
    risk_level: Literal["Low", "Medium", "High"]
    top_factors: list[FactorContribution] = Field(default_factory=list)
    weather_source: str
    method: str
    estimate: Literal[True] = True
    disclaimer: str = ADVISORY_DISCLAIMER


class FlightAnalysis(BaseModel):
    flight_number: str
    status: str
    reported_delay_minutes: int
    flight_risk_score: int
    flight_risk_level: str
    weather_risk_level: str | None
    combined_score: int
    overall_risk_level: Literal["LOW", "MEDIUM", "HIGH", "CRITICAL"]
    priority_rank: int
    delay_estimate: DelayEstimate
    data_source: Literal["inline", "database"]


class AgentActivity(BaseModel):
    """One line of the agent's 'diary' (PRD AG-11) so the UI can show steps."""

    step: str
    status: Literal["completed", "skipped", "failed"]
    detail: str
    timestamp: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class AnalysisResult(BaseModel):
    schema_version: Literal["1.0"] = SCHEMA_VERSION
    request_id: str
    workflow_id: str
    agent: Literal["analysis_agent"] = "analysis_agent"
    status: AnalysisStatus
    airport_code: str
    data_mode: DataMode
    summary: str
    airport_risk_level: Literal["LOW", "MEDIUM", "HIGH", "UNKNOWN"] = "UNKNOWN"
    weather_assessment: WeatherAssessment | None = None
    flight_analyses: list[FlightAnalysis] = Field(default_factory=list)
    key_findings: list[str] = Field(default_factory=list)
    limitations: list[str] = Field(default_factory=list)
    missing_information: list[str] = Field(default_factory=list)
    errors: list[ErrorInfo] = Field(default_factory=list)
    activity: list[AgentActivity] = Field(default_factory=list)
    research_status: str | None = None
    summary_source: Literal["llm", "deterministic"] = "deterministic"
    estimate: Literal[True] = True
    advisory_only: Literal[True] = True
    disclaimer: str = ADVISORY_DISCLAIMER
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))

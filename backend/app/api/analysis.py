"""Analysis Agent API endpoint, integrated into the airport backend."""

from __future__ import annotations

import logging
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from app.analysis_agent.agent import run_analysis_agent
from app.analysis_agent.schemas import AnalysisRequest, AnalysisResult, FlightInput
from app.core.dependencies import get_current_user
from app.database.audit import log_audit_event
from app.research_agent.schemas import DataMode, ResearchResult

logger = logging.getLogger("airport_backend")

router = APIRouter(prefix="/api/analysis", tags=["Analysis Agent"])


class AnalysisExecutionRequest(BaseModel):
    """What the dashboard (or Swagger) sends to start an analysis."""

    airport_code: str = Field(min_length=3, max_length=4, examples=["DEL"])
    disruption_description: str = Field(default="", max_length=2000)
    # Option 1: type flights in directly.
    flights: list[FlightInput] = Field(default_factory=list, max_length=50)
    # Option 2: give flight numbers that exist in the database.
    affected_flights: list[str] = Field(default_factory=list, max_length=50)
    # Option 3 (optional): reuse an earlier Research Agent result.
    research_result: ResearchResult | None = None
    data_mode: DataMode | None = None


@router.post("/execute", response_model=AnalysisResult)
def execute_analysis(
    body: AnalysisExecutionRequest,
    current_user: dict = Depends(get_current_user),
) -> AnalysisResult:
    """Analyse weather and flight risk. Output is advisory estimates only."""
    try:
        request = AnalysisRequest(
            request_id=str(uuid4()),
            workflow_id=f"ANALYSIS-{uuid4().hex[:10].upper()}",
            airport_code=body.airport_code,
            disruption_description=body.disruption_description,
            flights=body.flights,
            affected_flights=body.affected_flights,
            research_result=body.research_result,
            data_mode=body.data_mode,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    result = run_analysis_agent(request)

    # Record the tool call in the audit log (PRD: log every tool call).
    try:
        log_audit_event(
            user_id=str(current_user.get("user_id")),
            action="ANALYSIS_EXECUTED",
            resource_type="analysis",
            resource_id=result.workflow_id,
            details={
                "airport": result.airport_code,
                "status": result.status.value,
                "flights_analysed": len(result.flight_analyses),
                "summary_source": result.summary_source,
            },
        )
    except Exception:
        logger.warning("Could not write analysis audit event", exc_info=True)

    return result

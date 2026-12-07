"""Public entry point: run_analysis_agent(request) -> AnalysisResult.

Like the Research Agent, this function NEVER raises. Any unexpected problem is
turned into a safe 'failed' result so one bad tool cannot crash a workflow.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone

from app.analysis_agent.graph import AnalysisDependencies, build_analysis_graph
from app.analysis_agent.schemas import AgentActivity, AnalysisRequest, AnalysisResult, AnalysisStatus
from app.research_agent.schemas import DataMode, ErrorInfo

logger = logging.getLogger("airport_backend")

_GRAPH = None


def _get_graph():
    global _GRAPH
    if _GRAPH is None:
        _GRAPH = build_analysis_graph()
    return _GRAPH


def default_dependencies() -> AnalysisDependencies:
    """Build normal dependencies, adding the LLM only if it is configured."""
    from app.research_agent.config import settings
    from app.research_agent.providers.llm_provider import (
        LLMConfigError, get_llm, is_llm_configured,
    )

    deps = AnalysisDependencies(data_mode_default=DataMode(settings.DATA_MODE))
    if not is_llm_configured(settings):
        return deps
    try:
        deps.llm = get_llm(settings)
    except LLMConfigError as exc:
        deps.llm_error = ErrorInfo(tool="llm", code="LLM_CONFIG_ERROR",
                                   message=exc.message, retryable=False)
    except Exception as exc:
        deps.llm_error = ErrorInfo(tool="llm", code="LLM_UNAVAILABLE",
                                   message=f"LLM could not be created ({type(exc).__name__}).",
                                   retryable=False)
    return deps


def run_analysis_agent(
    request: AnalysisRequest,
    deps: AnalysisDependencies | None = None,
) -> AnalysisResult:
    try:
        deps = deps or default_dependencies()
        final_state = _get_graph().invoke({"request": request, "deps": deps})
        result = final_state.get("result")
        if isinstance(result, AnalysisResult):
            return result
        raise RuntimeError("Pipeline did not produce an AnalysisResult.")
    except Exception as exc:
        logger.exception("Analysis agent failed unexpectedly")
        return AnalysisResult(
            request_id=getattr(request, "request_id", "unknown"),
            workflow_id=getattr(request, "workflow_id", "unknown"),
            status=AnalysisStatus.failed,
            airport_code=getattr(request, "airport_code", "ZZZ"),
            data_mode=getattr(request, "data_mode", None) or DataMode.synthetic,
            summary="Analysis failed because of an unexpected internal error.",
            missing_information=["Analysis did not complete."],
            errors=[ErrorInfo(tool="analysis_agent", code="INTERNAL_ERROR",
                              message=f"Unexpected internal error ({type(exc).__name__}).",
                              retryable=False)],
            activity=[AgentActivity(step="analysis_agent", status="failed",
                                    detail="Unexpected internal error.")],
            created_at=datetime.now(timezone.utc),
        )

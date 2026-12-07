"""LangGraph workflow for the Analysis Agent.

Read this file top to bottom like a recipe. Each function is one STEP (node).
A node receives the shared "state" (a dict), does one job, and returns only
the keys it changed. LangGraph runs the steps in the order wired at the bottom:

  validate_request -> get_research -> resolve_flights -> assess_weather_step
  -> analyse_flights -> write_summary -> finalize
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, TypedDict
from uuid import uuid4

from langgraph.graph import END, START, StateGraph

from app.analysis_agent.schemas import (
    AgentActivity,
    AnalysisRequest,
    AnalysisResult,
    AnalysisStatus,
    DelayEstimate,
    FlightAnalysis,
    FlightInput,
    WeatherAssessment,
)
from app.analysis_agent.scoring import ScoredFlight, assess_weather, estimate_delay, score_flight
from app.analysis_agent.synthesis import (
    build_bundle,
    deterministic_summary,
    llm_summary,
)
from app.research_agent.schemas import (
    DataMode,
    DisruptionType,
    ErrorInfo,
    ResearchRequest,
    ResearchResult,
    ResultStatus,
)

logger = logging.getLogger("airport_backend")

DelayEstimatorFn = Callable[[FlightInput, "WeatherAssessment | None", ScoredFlight], DelayEstimate]


# ----------------------------------------------------------------------
# Default tools. They can be swapped in tests or by other teams.
# ----------------------------------------------------------------------

def default_research_fn(request: AnalysisRequest) -> ResearchResult:
    """Ask the existing Research Agent for weather and flight evidence."""
    from app.research_agent.agent import run_research_agent  # lazy: heavy imports
    from app.research_agent.config import settings as research_settings

    numbers = request.affected_flights or [f.flight_number for f in request.flights]
    research_request = ResearchRequest(
        request_id=str(uuid4()),
        workflow_id=request.workflow_id,
        airport_code=request.airport_code,
        disruption_type=DisruptionType.weather,
        disruption_description=request.disruption_description or "Airport risk analysis",
        affected_flights=numbers,
        research_requirements=[
            "current weather conditions, wind, visibility and precipitation",
            "flight aircraft state and status for affected flights",
        ],
        as_of=datetime.now(timezone.utc),
        data_mode=request.data_mode or DataMode(research_settings.DATA_MODE),
    )
    return run_research_agent(research_request)


def default_flight_lookup(
    numbers: list[str], airport_code: str
) -> tuple[list[FlightInput], list[str]]:
    """Load flights from the local database. Returns (flights, not_found)."""
    from app.database.flight_database import get_all_flights

    rows = get_all_flights()

    def to_input(row: dict) -> FlightInput:
        return FlightInput(
            flight_number=row["flight_number"],
            status=row.get("status") or "SCHEDULED",
            delay_minutes=int(row.get("delay_minutes") or 0),
            origin_code=row.get("origin_code"),
            destination_code=row.get("destination_code"),
        )

    if numbers:
        wanted = {n.strip().upper() for n in numbers}
        found = [to_input(r) for r in rows if str(r["flight_number"]).upper() in wanted]
        found_numbers = {f.flight_number for f in found}
        return found, sorted(wanted - found_numbers)

    if len(airport_code) == 3:
        found = [
            to_input(r)
            for r in rows
            if airport_code in (r.get("origin_code"), r.get("destination_code"))
        ]
        return found[:20], []
    return [], []


@dataclass
class AnalysisDependencies:
    """Everything the agent calls from outside. Replace any of them in tests."""

    research_fn: Callable[[AnalysisRequest], ResearchResult] = default_research_fn
    flight_lookup_fn: Callable[[list[str], str], tuple[list[FlightInput], list[str]]] = (
        default_flight_lookup
    )
    delay_estimator: DelayEstimatorFn = estimate_delay
    llm: Any = None
    llm_error: ErrorInfo | None = None
    data_mode_default: DataMode = DataMode.synthetic
    extra: dict = field(default_factory=dict)


# ----------------------------------------------------------------------
# Shared state
# ----------------------------------------------------------------------

class AnalysisState(TypedDict, total=False):
    request: AnalysisRequest
    deps: AnalysisDependencies
    research: ResearchResult | None
    flights: list[FlightInput]
    flight_source: str
    weather: WeatherAssessment | None
    flight_analyses: list[FlightAnalysis]
    summary: str
    summary_source: str
    key_findings: list[str]
    limitations: list[str]
    missing_information: list[str]
    errors: list[ErrorInfo]
    activity: list[AgentActivity]
    failed: bool
    result: AnalysisResult | None


def _log(state: AnalysisState, step: str, status: str, detail: str) -> list[AgentActivity]:
    logger.info("analysis_agent | %s | %s | %s", step, status, detail)
    return [*state.get("activity", []), AgentActivity(step=step, status=status, detail=detail)]


def _mode(state: AnalysisState) -> DataMode:
    request = state["request"]
    research = state.get("research")
    if research is not None:
        return research.data_mode
    return request.data_mode or state["deps"].data_mode_default


# ----------------------------------------------------------------------
# Steps (nodes)
# ----------------------------------------------------------------------

def validate_request(state: AnalysisState) -> dict[str, Any]:
    request = state.get("request")
    if not isinstance(request, AnalysisRequest):
        error = ErrorInfo(
            tool="validate_request", code="INVALID_REQUEST",
            message="Request is not a valid AnalysisRequest.", retryable=False,
        )
        return {
            "failed": True,
            "errors": [*state.get("errors", []), error],
            "activity": _log(state, "validate_request", "failed", error.message),
        }
    return {"activity": _log(state, "validate_request", "completed", "Request is valid.")}


def get_research(state: AnalysisState) -> dict[str, Any]:
    """Use research evidence passed in, or call the Research Agent."""
    request, deps = state["request"], state["deps"]
    errors = list(state.get("errors", []))
    missing = list(state.get("missing_information", []))

    if request.research_result is not None:
        return {
            "research": request.research_result,
            "activity": _log(state, "get_research", "skipped",
                             "Used research result supplied in the request."),
        }

    try:
        research = deps.research_fn(request)
        # Only inherit weather-related gaps. Live aircraft position gaps (OpenSky)
        # do not affect this analysis, so they should not downgrade its status.
        weather_errors = [e for e in research.errors if "weather" in e.tool.lower()]
        weather_gaps = [m for m in research.missing_information if "weather" in m.lower()]
        return {
            "research": research,
            "errors": [*errors, *weather_errors],
            "missing_information": [*missing, *weather_gaps],
            "activity": _log(state, "get_research", "completed",
                             f"Research Agent finished with status '{research.status.value}'."),
        }
    except Exception as exc:
        errors.append(ErrorInfo(
            tool="research_agent", code="RESEARCH_FAILED",
            message=f"Research evidence could not be collected ({type(exc).__name__}).",
            retryable=True,
        ))
        missing.append("Research evidence unavailable; analysis continues without weather.")
        return {
            "research": None, "errors": errors, "missing_information": missing,
            "activity": _log(state, "get_research", "failed", "Research Agent call failed."),
        }


def resolve_flights(state: AnalysisState) -> dict[str, Any]:
    """Decide which flights to analyse: typed-in, by flight number, or by airport."""
    request, deps = state["request"], state["deps"]
    errors = list(state.get("errors", []))
    missing = list(state.get("missing_information", []))

    if request.flights:
        return {
            "flights": request.flights, "flight_source": "inline",
            "activity": _log(state, "resolve_flights", "completed",
                             f"Using {len(request.flights)} flight(s) from the request."),
        }

    try:
        flights, not_found = deps.flight_lookup_fn(request.affected_flights, request.airport_code)
    except Exception as exc:
        errors.append(ErrorInfo(
            tool="flight_database", code="FLIGHT_LOOKUP_FAILED",
            message=f"Flights could not be read from the database ({type(exc).__name__}).",
            retryable=False,
        ))
        missing.append("Flight records unavailable from the database.")
        return {
            "flights": [], "flight_source": "database", "errors": errors,
            "missing_information": missing,
            "activity": _log(state, "resolve_flights", "failed", "Database lookup failed."),
        }

    if not_found:
        missing.append(f"Flights not found in the database: {', '.join(not_found)}.")
    if not flights:
        missing.append("No flights available to analyse for this request.")
    return {
        "flights": flights, "flight_source": "database", "missing_information": missing,
        "activity": _log(state, "resolve_flights", "completed",
                         f"Loaded {len(flights)} flight(s) from the database."),
    }


def assess_weather_step(state: AnalysisState) -> dict[str, Any]:
    """Run the weather rules on the research evidence."""
    request = state["request"]
    research = state.get("research")
    missing = list(state.get("missing_information", []))

    weather = assess_weather(research.weather if research else None, request.airport_code)
    if weather.status == "unavailable":
        missing.append("Weather evidence unavailable; weather risk was not evaluated.")
        detail = "Weather unavailable; skipped weather rules."
        status = "skipped"
    else:
        detail = f"Weather risk {weather.risk_level} ({weather.triggered_rules} rule(s) triggered)."
        status = "completed"
    return {"weather": weather, "missing_information": missing,
            "activity": _log(state, "assess_weather", status, detail)}


def analyse_flights(state: AnalysisState) -> dict[str, Any]:
    """Score every flight, estimate delay, then rank by priority."""
    deps, weather = state["deps"], state.get("weather")
    flights = state.get("flights", [])
    errors = list(state.get("errors", []))
    source = state.get("flight_source", "inline")

    rows: list[tuple[FlightInput, ScoredFlight, DelayEstimate]] = []
    for flight in flights:
        try:
            scored = score_flight(flight, weather)
            estimate = deps.delay_estimator(flight, weather, scored)
            rows.append((flight, scored, estimate))
        except Exception as exc:
            errors.append(ErrorInfo(
                tool="scoring", code="FLIGHT_SCORING_FAILED",
                message=f"Flight {flight.flight_number} could not be scored ({type(exc).__name__}).",
                retryable=False,
            ))

    rows.sort(key=lambda r: (r[1].combined_score, r[2].expected_delay_minutes), reverse=True)
    analyses = [
        FlightAnalysis(
            flight_number=flight.flight_number,
            status=flight.status,
            reported_delay_minutes=flight.delay_minutes,
            flight_risk_score=int(scored.flight_risk["risk_score"]),
            flight_risk_level=scored.flight_risk["risk_level"],
            weather_risk_level=weather.risk_level if weather and weather.status == "evaluated" else None,
            combined_score=scored.combined_score,
            overall_risk_level=scored.overall_level,
            priority_rank=index,
            delay_estimate=estimate,
            data_source=source,
        )
        for index, (flight, scored, estimate) in enumerate(rows, start=1)
    ]
    return {
        "flight_analyses": analyses, "errors": errors,
        "activity": _log(state, "analyse_flights", "completed" if analyses else "skipped",
                         f"Scored and ranked {len(analyses)} flight(s)."),
    }


def write_summary(state: AnalysisState) -> dict[str, Any]:
    """Write the summary: LLM if available and safe, otherwise a template."""
    request, deps = state["request"], state["deps"]
    weather, analyses = state.get("weather"), state.get("flight_analyses", [])
    errors = list(state.get("errors", []))
    missing = list(state.get("missing_information", []))
    mode = _mode(state).value

    fallback = deterministic_summary(request.airport_code, mode, weather, analyses, missing)
    summary, source = fallback, "deterministic"

    if deps.llm_error is not None:
        errors.append(deps.llm_error)
        activity = _log(state, "write_summary", "skipped", "LLM not configured; template summary used.")
    elif deps.llm is None:
        activity = _log(state, "write_summary", "skipped", "No LLM available; template summary used.")
    else:
        bundle = build_bundle(request.airport_code, mode, weather, analyses, missing)
        text, problem = llm_summary(deps.llm, bundle, request.disruption_description)
        if text:
            summary, source = text, "llm"
            activity = _log(state, "write_summary", "completed", "LLM summary passed safety checks.")
        else:
            errors.append(ErrorInfo(tool="llm", code="LLM_SUMMARY_REJECTED",
                                    message=problem or "LLM summary rejected.", retryable=True))
            activity = _log(state, "write_summary", "failed", f"{problem} Template summary used.")

    findings: list[str] = []
    if weather and weather.status == "evaluated":
        findings.append(f"Estimated weather risk at {request.airport_code}: {weather.risk_level}.")
        findings.extend(weather.messages)
    for item in analyses[:3]:
        findings.append(
            f"#{item.priority_rank} {item.flight_number}: {item.overall_risk_level} risk, "
            f"estimated delay ~{item.delay_estimate.expected_delay_minutes} min "
            f"(probability {item.delay_estimate.delay_probability})."
        )

    limitations = [
        "Delay values are rule-based ESTIMATES, not machine-learning predictions or official forecasts.",
        "Airport weather is applied to every supplied flight; weather along each route is not evaluated.",
        "Thresholds are simulated demonstration values, not real aviation safety limits.",
    ]
    if mode == "synthetic":
        limitations.append("Synthetic data mode: results are illustrative, not real-world performance.")

    return {
        "summary": summary, "summary_source": source, "key_findings": findings,
        "limitations": limitations, "errors": errors, "activity": activity,
    }


def finalize(state: AnalysisState) -> dict[str, Any]:
    """Assemble the final AnalysisResult."""
    request = state["request"]
    research = state.get("research")
    weather = state.get("weather")
    analyses = state.get("flight_analyses", [])
    missing = list(dict.fromkeys(state.get("missing_information", [])))
    errors = state.get("errors", [])

    weather_ok = weather is not None and weather.status == "evaluated"
    research_failed = research is not None and research.status == ResultStatus.failed

    if not analyses and not weather_ok:
        status = AnalysisStatus.no_data
    elif weather_ok and analyses and not research_failed and not missing:
        status = AnalysisStatus.success
    else:
        status = AnalysisStatus.partial_success

    result = AnalysisResult(
        request_id=request.request_id,
        workflow_id=request.workflow_id,
        status=status,
        airport_code=request.airport_code,
        data_mode=_mode(state),
        summary=state.get("summary", "Analysis completed."),
        airport_risk_level=weather.risk_level if weather_ok else "UNKNOWN",
        weather_assessment=weather,
        flight_analyses=analyses,
        key_findings=state.get("key_findings", []),
        limitations=state.get("limitations", []),
        missing_information=missing,
        errors=errors,
        activity=_log(state, "finalize", "completed", f"Analysis finished with status '{status.value}'."),
        research_status=research.status.value if research else None,
        summary_source=state.get("summary_source", "deterministic"),
    )
    return {"result": result}


# ----------------------------------------------------------------------
# Wiring: connect the steps in order
# ----------------------------------------------------------------------

def _after_validate(state: AnalysisState) -> str:
    return END if state.get("failed") else "get_research"


def build_analysis_graph() -> Any:
    graph = StateGraph(AnalysisState)
    graph.add_node("validate_request", validate_request)
    graph.add_node("get_research", get_research)
    graph.add_node("resolve_flights", resolve_flights)
    graph.add_node("assess_weather", assess_weather_step)
    graph.add_node("analyse_flights", analyse_flights)
    graph.add_node("write_summary", write_summary)
    graph.add_node("finalize", finalize)

    graph.add_edge(START, "validate_request")
    graph.add_conditional_edges("validate_request", _after_validate,
                                {"get_research": "get_research", END: END})
    graph.add_edge("get_research", "resolve_flights")
    graph.add_edge("resolve_flights", "assess_weather")
    graph.add_edge("assess_weather", "analyse_flights")
    graph.add_edge("analyse_flights", "write_summary")
    graph.add_edge("write_summary", "finalize")
    graph.add_edge("finalize", END)
    return graph.compile()

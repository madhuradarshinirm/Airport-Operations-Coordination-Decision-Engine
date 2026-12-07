"""Live demo of the Analysis Agent in the terminal (no login needed).

Run from the backend folder:
    python demo_analysis.py              -> calm weather
    python demo_analysis.py storm        -> storm scenario (what-if)
    python demo_analysis.py live         -> real Open-Meteo weather via Research Agent
"""

import sys
from uuid import uuid4

from app.analysis_agent.agent import run_analysis_agent
from app.analysis_agent.schemas import AnalysisRequest, FlightInput
from app.research_agent.schemas import (
    DataMode, ResearchResult, ResultStatus, WeatherDataType, WeatherResult, WeatherStatus,
)

SCENARIOS = {
    "calm": {"wind_speed_10m": 12.0, "wind_gusts_10m": 16.0, "visibility": 10000.0,
             "precipitation": 0.0, "weather_code": 1},
    "storm": {"wind_speed_10m": 48.0, "wind_gusts_10m": 72.0, "visibility": 700.0,
              "precipitation": 14.0, "weather_code": 95},
}

FLIGHTS = [
    FlightInput(flight_number="AI101", status="SCHEDULED", delay_minutes=0),
    FlightInput(flight_number="6E202", status="DELAYED", delay_minutes=45),
    FlightInput(flight_number="SG404", status="DELAYED", delay_minutes=95),
    FlightInput(flight_number="UK303", status="CANCELLED", delay_minutes=0),
]


def scenario_research(name: str) -> ResearchResult:
    return ResearchResult(
        request_id=str(uuid4()), workflow_id="DEMO", status=ResultStatus.success,
        airport_code="DEL", data_mode=DataMode.synthetic,
        summary=f"Demo '{name}' scenario (synthetic what-if weather).",
        weather=WeatherResult(status=WeatherStatus.success, provider="demo-scenario",
                              data_type=WeatherDataType.synthetic,
                              observations=SCENARIOS[name]),
    )


def main() -> None:
    mode = sys.argv[1] if len(sys.argv) > 1 else "calm"
    live = mode == "live"
    request = AnalysisRequest(
        request_id=str(uuid4()), workflow_id=f"DEMO-{mode.upper()}", airport_code="DEL",
        disruption_description=f"Demo scenario: {mode}", flights=FLIGHTS,
        research_result=None if live else scenario_research(mode),
        data_mode=DataMode.live if live else DataMode.synthetic,
    )
    result = run_analysis_agent(request)

    line = "=" * 72
    print(f"\n{line}\nANALYSIS AGENT  |  {result.airport_code}  |  status: {result.status.value}\n{line}")
    print(f"\nAirport weather risk : {result.airport_risk_level}")
    if result.weather_assessment:
        for message in result.weather_assessment.messages:
            print(f"   - {message}")
    print("\nFlights ranked by priority (all values are ESTIMATES):")
    for f in result.flight_analyses:
        e = f.delay_estimate
        print(f"  #{f.priority_rank} {f.flight_number:<7} {f.status:<10} risk={f.overall_risk_level:<8} "
              f"score={f.combined_score:<3} est.delay={e.expected_delay_minutes:>3} min  p={e.delay_probability}")
        for factor in e.top_factors[:2]:
            print(f"        because: {factor.factor} (+{factor.impact:g})")
    print(f"\nSummary ({result.summary_source}):\n  {result.summary}")
    print("\nAgent activity:")
    for step in result.activity:
        print(f"  [{step.status:<9}] {step.step}: {step.detail}")
    if result.missing_information:
        print("\nMissing information:", *result.missing_information, sep="\n  - ")
    print(f"\n{result.disclaimer}\n")


if __name__ == "__main__":
    main()

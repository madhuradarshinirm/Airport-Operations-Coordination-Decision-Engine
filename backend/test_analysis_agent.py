"""Tests for the Analysis Agent. Run with:  python -m pytest test_analysis_agent.py -v

No internet, database or API keys are needed: every outside tool is replaced
with a small fake (this is called dependency injection).
"""

from datetime import datetime, timezone

from app.analysis_agent.agent import run_analysis_agent
from app.analysis_agent.graph import AnalysisDependencies
from app.analysis_agent.schemas import AnalysisRequest, AnalysisStatus, FlightInput
from app.research_agent.schemas import (
    DataMode, ResearchResult, ResultStatus, WeatherDataType, WeatherResult, WeatherStatus,
)

CALM = {"wind_speed_10m": 10.0, "wind_gusts_10m": 14.0, "visibility": 10000.0,
        "precipitation": 0.0, "weather_code": 0}
STORM = {"wind_speed_10m": 45.0, "wind_gusts_10m": 70.0, "visibility": 800.0,
         "precipitation": 15.0, "weather_code": 95}


def make_research(observations, status=WeatherStatus.success) -> ResearchResult:
    return ResearchResult(
        request_id="r1", workflow_id="w1", status=ResultStatus.success,
        airport_code="DEL", data_mode=DataMode.synthetic, summary="test",
        weather=WeatherResult(status=status, provider="test-provider",
                              data_type=WeatherDataType.synthetic,
                              observations=observations),
    )


def make_request(research=None, flights=None, **kw) -> AnalysisRequest:
    return AnalysisRequest(
        request_id="a1", workflow_id="w1", airport_code="DEL",
        research_result=research,
        flights=flights if flights is not None else [
            FlightInput(flight_number="AI101", status="SCHEDULED", delay_minutes=0),
            FlightInput(flight_number="6E202", status="DELAYED", delay_minutes=70),
        ], **kw)


def no_llm_deps(**kw) -> AnalysisDependencies:
    return AnalysisDependencies(**kw)


# ---------------- core behaviour ----------------

def test_calm_weather_is_low_risk_and_labelled_estimate():
    result = run_analysis_agent(make_request(make_research(CALM)), no_llm_deps())
    assert result.status == AnalysisStatus.success
    assert result.airport_risk_level == "LOW"
    assert result.estimate is True and result.advisory_only is True
    assert "ESTIMATES" in result.disclaimer
    assert all(f.delay_estimate.estimate for f in result.flight_analyses)


def test_storm_raises_risk_and_delayed_flight_ranks_first():
    result = run_analysis_agent(make_request(make_research(STORM)), no_llm_deps())
    assert result.airport_risk_level == "HIGH"
    assert result.weather_assessment.storm_code_detected is True
    first = result.flight_analyses[0]
    assert first.flight_number == "6E202" and first.priority_rank == 1
    assert first.combined_score > result.flight_analyses[1].combined_score
    assert first.delay_estimate.expected_delay_minutes >= 70


def test_weather_unavailable_does_not_crash():
    research = make_research({}, status=WeatherStatus.unavailable)
    result = run_analysis_agent(make_request(research), no_llm_deps())
    assert result.status == AnalysisStatus.partial_success
    assert result.airport_risk_level == "UNKNOWN"
    assert any("Weather" in m for m in result.missing_information)
    assert len(result.flight_analyses) == 2


def test_research_agent_failure_is_handled():
    def boom(_request):
        raise RuntimeError("network down")
    result = run_analysis_agent(make_request(None), no_llm_deps(research_fn=boom))
    assert result.status == AnalysisStatus.partial_success
    assert any(e.code == "RESEARCH_FAILED" for e in result.errors)


def test_flights_loaded_from_database_lookup():
    def lookup(numbers, airport):
        return [FlightInput(flight_number="AI999", status="DELAYED", delay_minutes=40)], ["XX000"]
    result = run_analysis_agent(
        make_request(make_research(CALM), flights=[], affected_flights=["AI999", "XX000"]),
        no_llm_deps(flight_lookup_fn=lookup))
    assert result.flight_analyses[0].data_source == "database"
    assert any("XX000" in m for m in result.missing_information)


def test_database_failure_is_reported():
    def broken(_n, _a):
        raise RuntimeError("no such table: flights")
    result = run_analysis_agent(
        make_request(make_research(CALM), flights=[]), no_llm_deps(flight_lookup_fn=broken))
    assert result.status == AnalysisStatus.partial_success
    assert any(e.code == "FLIGHT_LOOKUP_FAILED" for e in result.errors)


def test_no_flights_and_no_weather_is_no_data():
    result = run_analysis_agent(
        make_request(None, flights=[]),
        no_llm_deps(research_fn=lambda r: make_research({}, WeatherStatus.error),
                    flight_lookup_fn=lambda n, a: ([], [])))
    assert result.status == AnalysisStatus.no_data


def test_ml_estimator_can_be_swapped_in():
    from app.analysis_agent.schemas import DelayEstimate

    def fake_ml(flight, weather, scored):
        return DelayEstimate(delay_probability=0.9, expected_delay_minutes=99,
                             risk_level="High", weather_source="ml", method="fake_ml")
    result = run_analysis_agent(make_request(make_research(CALM)), no_llm_deps(delay_estimator=fake_ml))
    assert result.flight_analyses[0].delay_estimate.method == "fake_ml"


# ---------------- LLM guardrails ----------------

class FakeLLM:
    def __init__(self, text):
        self.text = text

    def with_structured_output(self, schema):
        text = self.text

        class Runner:
            def invoke(self, _messages):
                return schema(summary=text)
        return Runner()


def test_good_llm_summary_is_used():
    llm = FakeLLM("The estimated weather risk is low and both flights look manageable.")
    result = run_analysis_agent(make_request(make_research(CALM)), no_llm_deps(llm=llm))
    assert result.summary_source == "llm"


def test_llm_with_invented_numbers_is_rejected():
    llm = FakeLLM("This estimate says the delay will be 777 minutes for every flight today.")
    result = run_analysis_agent(make_request(make_research(CALM)), no_llm_deps(llm=llm))
    assert result.summary_source == "deterministic"
    assert any(e.code == "LLM_SUMMARY_REJECTED" for e in result.errors)


def test_llm_without_estimate_label_is_rejected():
    llm = FakeLLM("Everything is fine today and flights will leave on time as planned.")
    result = run_analysis_agent(make_request(make_research(CALM)), no_llm_deps(llm=llm))
    assert result.summary_source == "deterministic"


def test_llm_with_decision_language_is_rejected():
    llm = FakeLLM("This estimate suggests we should grant takeoff to the flights right now.")
    result = run_analysis_agent(make_request(make_research(CALM)), no_llm_deps(llm=llm))
    assert result.summary_source == "deterministic"


def test_llm_exception_falls_back():
    class Broken:
        def with_structured_output(self, schema):
            raise RuntimeError("429 rate limited")
    result = run_analysis_agent(make_request(make_research(CALM)), no_llm_deps(llm=Broken()))
    assert result.summary_source == "deterministic"
    assert result.status == AnalysisStatus.success


def test_invalid_airport_code_rejected():
    import pytest
    with pytest.raises(ValueError):
        AnalysisRequest(request_id="x", workflow_id="y", airport_code="12")

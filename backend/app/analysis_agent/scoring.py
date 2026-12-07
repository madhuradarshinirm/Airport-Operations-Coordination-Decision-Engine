"""Scoring: the "analysis brain" of the agent. Plain Python, no LLM.

Why no LLM here? Risk numbers must be repeatable and explainable.
The LLM is only used later to *describe* these numbers in words.

Two existing project modules are reused (nothing is re-invented):
  * app.rule_engine.weather_adapter  -> weather rules (rain / visibility / wind)
  * app.rule_engine.flight_risk      -> flight risk from delay + status
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from app.analysis_agent.schemas import (
    ADVISORY_DISCLAIMER,
    DelayEstimate,
    FactorContribution,
    FlightInput,
    WeatherAssessment,
)
from app.research_agent.schemas import WeatherResult, WeatherStatus
from app.rule_engine.flight_risk import calculate_flight_risk
from app.rule_engine.weather_adapter import evaluate_airport_weather

# Simulated points added to a flight's score by weather (NOT aviation standards).
WEATHER_POINTS = {"LOW": 0, "MEDIUM": 15, "HIGH": 30}
STORM_CODE_POINTS = 15
THUNDERSTORM_CODES = {95, 96, 99}  # WMO codes used by Open-Meteo

# Starting cut-offs proposed in the PRD (ML-10) for the delay probability.
MEDIUM_PROBABILITY_CUTOFF = 0.30
HIGH_PROBABILITY_CUTOFF = 0.55

METHOD_NAME = "rule_based_heuristic_v1 (ML delay model not yet integrated)"


def _number(observations: dict[str, Any], key: str) -> float | None:
    value = observations.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def assess_weather(weather: WeatherResult | None, airport_code: str) -> WeatherAssessment:
    """Run the project's weather rules on the research agent's weather evidence."""
    if (
        weather is None
        or weather.status != WeatherStatus.success
        or not weather.observations
    ):
        return WeatherAssessment(status="unavailable")

    obs = weather.observations
    rain = _number(obs, "precipitation")
    visibility = _number(obs, "visibility")
    wind = _number(obs, "wind_speed_10m")
    gust = _number(obs, "wind_gusts_10m")
    code = _number(obs, "weather_code")

    if rain is None and visibility is None and wind is None and gust is None:
        return WeatherAssessment(status="unavailable")

    # The rule engine has one wind input, so we give it the stronger of wind/gust.
    wind_for_rules = max(v for v in (wind, gust, 0.0) if v is not None)

    rules = evaluate_airport_weather(
        airport_code=airport_code,
        rainfall_mm=rain if rain is not None else 0.0,
        visibility_m=visibility if visibility is not None else 10000.0,
        wind_speed_kmh=wind_for_rules,
    )

    storm = code is not None and int(code) in THUNDERSTORM_CODES
    messages = list(rules["messages"])
    if storm:
        messages.append("Thunderstorm weather code reported in the forecast data.")

    return WeatherAssessment(
        status="evaluated",
        risk_level=rules["risk_level"],
        triggered_rules=rules["triggered_rules"],
        messages=messages,
        inputs_used={
            "rainfall_mm": rain,
            "visibility_m": visibility,
            "wind_speed_kmh": wind,
            "wind_gust_kmh": gust,
            "wind_used_for_rules_kmh": wind_for_rules,
            "weather_code": int(code) if code is not None else None,
        },
        storm_code_detected=storm,
        weather_source=f"{weather.provider} ({weather.data_type.value})",
        data_type=weather.data_type.value,
    )


@dataclass
class ScoredFlight:
    flight_risk: dict
    weather_points: int
    combined_score: int
    overall_level: str
    factors: list[FactorContribution]


def level_from_score(score: int) -> str:
    """Same cut-offs the project's flight risk engine already uses."""
    if score >= 75:
        return "CRITICAL"
    if score >= 50:
        return "HIGH"
    if score >= 25:
        return "MEDIUM"
    return "LOW"


def score_flight(flight: FlightInput, weather: WeatherAssessment | None) -> ScoredFlight:
    """Combine flight risk (delay/status) with weather risk into one score."""
    flight_risk = calculate_flight_risk(flight.delay_minutes, flight.status)

    factors = [
        FactorContribution(
            factor=item["factor_type"].lower(),
            value=item["description"],
            impact=float(item["score"]),
        )
        for item in flight_risk["risk_factors"]
    ]

    weather_points = 0
    if weather is not None and weather.status == "evaluated":
        weather_points = WEATHER_POINTS.get(weather.risk_level or "LOW", 0)
        if weather_points:
            factors.append(
                FactorContribution(
                    factor="weather_rules",
                    value="; ".join(
                        m for m in weather.messages if "Thunderstorm" not in m
                    ) or f"Weather risk {weather.risk_level}",
                    impact=float(weather_points),
                )
            )
        if weather.storm_code_detected:
            weather_points += STORM_CODE_POINTS
            factors.append(
                FactorContribution(
                    factor="thunderstorm_weather_code",
                    value="Thunderstorm code in forecast",
                    impact=float(STORM_CODE_POINTS),
                )
            )

    combined = min(100, int(flight_risk["risk_score"]) + weather_points)
    factors.sort(key=lambda f: f.impact, reverse=True)
    return ScoredFlight(
        flight_risk=flight_risk,
        weather_points=weather_points,
        combined_score=combined,
        overall_level=level_from_score(combined),
        factors=factors[:5],
    )


def estimate_delay(
    flight: FlightInput,
    weather: WeatherAssessment | None,
    scored: ScoredFlight,
) -> DelayEstimate:
    """Default delay estimator (simple, transparent formula).

    When the ML team delivers `predict_flight`, pass a function with this same
    signature as `AnalysisDependencies.delay_estimator` and nothing else changes.
    """
    probability = round(min(0.95, 0.10 + 0.0085 * scored.combined_score), 2)
    expected = max(int(round(scored.combined_score * 0.6)), flight.delay_minutes)

    if probability >= HIGH_PROBABILITY_CUTOFF:
        level = "High"
    elif probability >= MEDIUM_PROBABILITY_CUTOFF:
        level = "Medium"
    else:
        level = "Low"

    return DelayEstimate(
        delay_probability=probability,
        expected_delay_minutes=expected,
        risk_level=level,
        top_factors=scored.factors,
        weather_source=weather.weather_source if weather else "unavailable",
        method=METHOD_NAME,
        disclaimer=ADVISORY_DISCLAIMER,
    )

"""Air-quality rules. Levels, thresholds and the daily limit are duplicated in the frontend's App.tsx."""

from typing import Literal

Sensitivity = Literal["conservative", "standard", "relaxed"]

LEVELS = [
    (12, "good"),
    (35.4, "moderate"),
    (55.4, "sensitive"),
    (150.4, "unhealthy"),
    (250.4, "very-unhealthy"),
    (float("inf"), "hazardous"),
]
SENSITIVITY_THRESHOLDS: dict[str, float] = {"conservative": 12, "standard": 35.4, "relaxed": 55.4}
BREATHING_RATES = {"resting": 7.5, "light": 15, "moderate": 30, "intense": 50}  # litres/min
DEPOSITION_FRACTION = 0.7
SAFE_DAILY_DOSE = 252  # µg

ALERT_REASONS = {
    "moderate": "Exposure exceeded your {sensitivity} threshold",
    "sensitive": "Unhealthy threshold reached",
    "unhealthy": "Unhealthy level — move indoors recommended",
    "very-unhealthy": "Very unhealthy level — stay indoors",
    "hazardous": "Hazardous level — avoid all outdoor activity",
}


def level_for(pm25: float) -> str:
    return next(level for limit, level in LEVELS if pm25 <= limit)


def level_floor(pm25: float) -> float:
    """The PM2.5 value a reading must exceed to be in the same level as `pm25`."""
    return max((limit for limit, _ in LEVELS if limit < pm25), default=0)


def activity_for(heart_rate: int | None) -> str:
    if heart_rate is None or heart_rate <= 70:
        return "resting"
    if heart_rate <= 100:
        return "light"
    if heart_rate <= 140:
        return "moderate"
    return "intense"


def dose_rate(pm25: float, activity: str) -> float:
    """Inhaled dose in µg/min."""
    return round(pm25 * BREATHING_RATES[activity] * 0.001 * DEPOSITION_FRACTION, 3)


def max_daily_dose(age: int, outdoor_hours: float) -> float:
    age_factor = 0.8 if age < 18 or age >= 65 else 1
    return round(SAFE_DAILY_DOSE * (outdoor_hours / 24) * age_factor, 2)

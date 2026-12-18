"""Unified biometrics, sleep, activity, weight, and blood pressure tools."""

from __future__ import annotations

from typing import Literal, Optional

from pydantic import Field

from ..common import Detail, ToolArgs, ds, err
from ..registry import register

BiometricMetric = Literal[
    "summary",
    "sleep",
    "sleep_sessions",
    "activity",
    "readiness",
    "scores",
    "hrv",
    "heart_rate",
    "stress",
    "spo2",
    "calories",
    "tags",
    "daily",
    "trends",
    "weight",
    "body_composition",
    "blood_pressure",
    "vitals",
    "workout_summary",
]
BiometricSource = Literal["auto", "oura", "withings", "apple_health"]


class BiometricsArgs(ToolArgs):
    metric: BiometricMetric = Field(
        default="summary",
        description=(
            "What to read: 'summary', 'sleep', 'sleep_sessions' (detailed stages/HRV/efficiency), "
            "'activity', 'readiness', 'scores', 'hrv', 'heart_rate', 'stress', 'spo2' (blood oxygen & breathing disturbances), "
            "'calories', 'tags', 'daily' (single day combined), 'trends', 'weight', 'body_composition', "
            "'blood_pressure', 'vitals' (cross-device rollup), or 'workout_summary' (weekly/monthly Oura)."
        ),
    )
    source: BiometricSource = Field(
        default="auto",
        description="Device source: 'auto' (default), 'oura', 'withings', or 'apple_health'.",
    )
    date: Optional[str] = Field(
        default=None,
        description="Single date (YYYY-MM-DD). Used for single-day reads (sleep, activity, readiness, heart_rate, daily, stress, spo2).",
    )
    days: Optional[int] = Field(
        default=None,
        description="Number of days to look back (defaults vary sensibly by metric: 7–90, 365 for weight).",
    )
    detail: Detail = Field(
        default="standard",
        description="'summary' returns aggregates/latest/trends; 'standard' returns clean rows; 'full' includes raw_json or timeseries.",
    )
    trend_metric: Optional[str] = Field(
        default=None,
        description=(
            "Specific metric for metric='trends' (e.g. 'sleep_score', 'activity_score', 'readiness_score', "
            "'avg_hrv', 'hrv_balance', 'steps', 'active_calories', 'deep_sleep', 'rem_sleep', 'resting_hr', "
            "'spo2_average', 'breathing_disturbance_index') "
            "or metric='stress' with detail='summary' ('stress_minutes', 'recovery_minutes', 'recovery_debt', 'day_summary')."
        ),
    )
    tag_type: Optional[str] = Field(
        default=None,
        description="Filter tag type when metric='tags' (e.g. 'tag_sleep_alcohol', 'tag_generic_sauna').",
    )
    main_sleep_only: bool = Field(
        default=True,
        description="Exclude naps when metric='sleep_sessions' (default true).",
    )
    period: Literal["day", "week", "month", "quarter", "semester", "year"] = Field(
        default="month",
        description="Period granularity when metric='workout_summary'.",
    )
    periods_back: int = Field(
        default=1,
        description="Number of periods back when metric='workout_summary'.",
    )


@register(
    name="get_biometrics",
    description=(
        "Read wearable and scale biometrics across Oura, Withings, and Apple Health: sleep, "
        "readiness, activity, HRV, heart rate, stress, blood oxygen (SpO2) and breathing disturbances, "
        "calories, tags, weight/height/BMI/body composition, "
        "blood pressure, and cross-device vitals. Use detail='summary' for aggregates/trends/latest "
        "or detail='full' for raw payloads / 5-minute timeseries."
    ),
    args_model=BiometricsArgs,
    read_only=True,
    category="biometrics",
)
def get_biometrics(args: BiometricsArgs) -> str:
    d = ds()
    m = args.metric
    src = args.source
    full = args.detail == "full"
    summ = args.detail == "summary"

    def _days(default: int) -> int:
        return default if args.days is None else args.days

    # Cross-device vitals rollup
    if m == "vitals":
        return d.get_vitals_summary(days=_days(7))

    # Blood pressure (Withings cuff)
    if m == "blood_pressure":
        if summ and args.days is None:
            return d.get_blood_pressure_summary()
        if summ:
            return d.analyze_blood_pressure_trends(days=args.days)
        if full or args.days is not None:
            return d.get_blood_pressure_readings(days=_days(90))
        return d.get_blood_pressure_latest()

    # Weight & body composition (Withings)
    if m == "weight":
        if summ and args.days is None:
            return d.get_withings_summary()
        if args.days is None and not full:
            return d.get_withings_latest()
        return d.get_withings_weight_trend(days=_days(365))

    if m == "body_composition":
        if summ and args.days is None:
            return d.get_withings_summary()
        return d.get_withings_body_composition(days=_days(365))

    # Apple Health explicit source
    if src == "apple_health":
        if m == "sleep":
            return d.get_apple_health_sleep(day=args.date, days=_days(7))
        if m == "heart_rate":
            return d.get_apple_health_heart_rate(day=args.date, days=_days(1))
        if m in ("daily", "activity", "summary"):
            return d.get_apple_health_daily(days=_days(30))
        return d.get_vitals_summary(days=_days(7))

    # Withings explicit source with summary
    if src == "withings" and m == "summary":
        return d.get_withings_summary()

    # Oura (default / auto)
    if m == "summary":
        return d.get_oura_summary()
    if m == "sleep":
        return d.get_oura_sleep(day=args.date, days=_days(7), include_raw=full)
    if m == "sleep_sessions":
        return d.get_oura_sleep_sessions(
            day=args.date,
            days=_days(7),
            include_timeseries=full,
            main_sleep_only=args.main_sleep_only,
        )
    if m == "activity":
        return d.get_oura_activity(day=args.date, days=_days(7), include_raw=full)
    if m == "readiness":
        return d.get_oura_readiness(day=args.date, days=_days(7), include_raw=full)
    if m == "scores":
        return d.get_oura_scores(days=_days(7))
    if m == "hrv":
        return d.get_oura_hrv(days=_days(30))
    if m == "heart_rate":
        if not args.date:
            return err("date (YYYY-MM-DD) is required for Oura heart_rate; or pass source='apple_health'.")
        return d.get_oura_heart_rate(day=args.date)
    if m == "stress":
        if summ or args.trend_metric:
            return d.get_oura_stress_trend(days=_days(30), metric=args.trend_metric or "recovery_debt")
        return d.get_oura_stress(day=args.date, days=_days(30))
    if m == "spo2":
        return d.get_oura_spo2(day=args.date, days=_days(30))
    if m == "calories":
        return d.get_oura_calories(days=_days(30))
    if m == "tags":
        return d.get_oura_tags(days=_days(90), tag_type=args.tag_type)
    if m == "daily":
        if not args.date:
            return err("date (YYYY-MM-DD) is required for metric='daily'.")
        return d.get_oura_daily(day=args.date, include_raw=full)
    if m == "trends":
        return d.get_oura_trends(metric=args.trend_metric or "sleep_score", days=_days(30))
    if m == "workout_summary":
        return d.get_oura_workout_summary(period=args.period, periods_back=args.periods_back)
    return err(f"Unsupported biometric metric: {m}")


class CompareBiometricsArgs(ToolArgs):
    domain: Literal["oura", "withings"] = Field(
        default="oura",
        description="Which biometric dataset to compare: 'oura' (sleep/readiness/activity) or 'withings' (weight/body comp).",
    )
    start_date_a: str = Field(description="Period A start date (YYYY-MM-DD).")
    end_date_a: str = Field(description="Period A end date (YYYY-MM-DD).")
    start_date_b: str = Field(description="Period B start date (YYYY-MM-DD).")
    end_date_b: str = Field(description="Period B end date (YYYY-MM-DD).")


@register(
    name="compare_biometrics",
    description="Compare biometric averages between two date ranges for Oura (sleep/readiness/activity) or Withings (weight/body composition).",
    args_model=CompareBiometricsArgs,
    read_only=True,
    category="biometrics",
)
def compare_biometrics(args: CompareBiometricsArgs) -> str:
    d = ds()
    if args.domain == "withings":
        return d.compare_withings_periods(
            start1=args.start_date_a,
            end1=args.end_date_a,
            start2=args.start_date_b,
            end2=args.end_date_b,
        )
    return d.compare_oura_periods(
        start1=args.start_date_a,
        end1=args.end_date_a,
        start2=args.start_date_b,
        end2=args.end_date_b,
    )

"""Nutrition, food logging, calorie balance, and food goal tools."""

from __future__ import annotations

from typing import Literal, Optional

from pydantic import Field

from ..common import ToolArgs, ds, set_fields
from ..registry import register


class NutritionArgs(ToolArgs):
    view: Literal["summary", "log", "balance", "caffeine", "alcohol", "trends", "recent"] = Field(
        default="summary",
        description=(
            "'summary' (daily macro totals vs goals), 'log' (individual entries by meal), "
            "'balance' (intake vs Oura burn / deficit), 'caffeine', 'alcohol', "
            "'trends' (multi-day nutrition analysis), or 'recent' (recently logged foods)."
        ),
    )
    date: Optional[str] = Field(
        default=None,
        description="Date (YYYY-MM-DD), or end date for view='balance'. Defaults to user's local today.",
    )
    days: Optional[int] = Field(
        default=None,
        description="Number of days to include (defaults: 1 for log/caffeine, 7 for summary/alcohol, 30 for balance/trends).",
    )
    limit: Optional[int] = Field(
        default=None,
        description="Max items for view='recent' (default 20).",
    )


@register(
    name="get_nutrition",
    description=(
        "Read nutrition data: daily macro summary vs goals, itemized food log, intake-vs-burn "
        "calorie balance, caffeine/alcohol intake, multi-day nutrition trends, or recently logged foods."
    ),
    args_model=NutritionArgs,
    read_only=True,
    category="food",
)
def get_nutrition(args: NutritionArgs) -> str:
    d = ds()
    v = args.view
    _days = lambda default: default if args.days is None else args.days  # noqa: E731
    if v == "log":
        return d.get_food_log(date=args.date, days=_days(1))
    if v == "balance":
        return d.get_calorie_balance(days=_days(30), end_date=args.date)
    if v == "caffeine":
        return d.get_caffeine_log(date=args.date, days=_days(1))
    if v == "alcohol":
        return d.get_alcohol_log(date=args.date, days=_days(7))
    if v == "trends":
        return d.analyze_nutrition_trends(days=_days(30))
    if v == "recent":
        return d.get_recent_foods(limit=20 if args.limit is None else args.limit)
    return d.get_nutrition_summary(date=args.date, days=_days(7))


class FoodGoalsArgs(ToolArgs):
    date: Optional[str] = Field(
        default=None,
        description="Date (YYYY-MM-DD) for dynamic goal calculation (defaults to user's local today).",
    )


@register(
    name="get_food_goals",
    description=(
        "Get daily calorie, macro, fiber, and alcohol goals, including today's dynamic "
        "burn-adjusted goal and End of Day Goal Estimate when in deficit mode."
    ),
    args_model=FoodGoalsArgs,
    read_only=True,
    not_counted_reason="meta",
)
def get_food_goals(args: FoodGoalsArgs) -> str:
    return ds().get_food_goals(target_date=args.date)


class SearchFoodsArgs(ToolArgs):
    query: str = Field(description="Food name or ingredient to search in the nutrition database.")


@register(
    name="search_foods",
    description="Search the food nutrition database (local + USDA) for calories and macros.",
    args_model=SearchFoodsArgs,
    read_only=True,
    not_counted_reason="meta",
)
def search_foods(args: SearchFoodsArgs) -> str:
    return ds().search_foods(query=args.query)


MealType = Literal["breakfast", "lunch", "dinner", "snacks"]


class LogFoodArgs(ToolArgs):
    food_name: str = Field(description="Name of the food or meal.")
    meal: MealType = Field(description="Meal category.")
    calories: Optional[float] = Field(default=None, description="Calories (kcal) per serving.")
    protein: Optional[float] = Field(default=None, description="Protein (g) per serving.")
    carbs: Optional[float] = Field(default=None, description="Carbohydrates (g) per serving.")
    fat: Optional[float] = Field(default=None, description="Fat (g) per serving.")
    fiber: Optional[float] = Field(default=None, description="Fiber (g) per serving.")
    caffeine: Optional[float] = Field(default=None, description="Caffeine (mg) per serving.")
    alcohol_drinks: Optional[float] = Field(default=None, description="Standard alcoholic drinks per serving.")
    servings: float = Field(default=1.0, description="Number of servings (default 1).")
    date: Optional[str] = Field(default=None, description="Date (YYYY-MM-DD; defaults to user's local today).")
    time: Optional[str] = Field(default=None, description="Local time eaten (HH:MM, 24h).")


@register(
    name="log_food",
    description=(
        "Log a food entry to the user's food diary with calories, macros, caffeine, or alcohol. "
        "Per-serving nutrients are multiplied by servings."
    ),
    args_model=LogFoodArgs,
    read_only=False,
    destructive=False,
    idempotent=False,
    not_counted_reason="write",
)
def log_food(args: LogFoodArgs) -> str:
    return ds().log_food(
        food_name=args.food_name,
        meal=args.meal,
        calories=args.calories,
        protein=args.protein,
        carbs=args.carbs,
        fat=args.fat,
        fiber=args.fiber,
        caffeine=args.caffeine,
        alcohol_drinks=args.alcohol_drinks,
        servings=args.servings,
        date=args.date,
        time=args.time,
    )


_UPDATE_FOOD_FIELDS = (
    "food_name", "meal", "servings", "calories", "protein", "carbs", "fat",
    "fiber", "caffeine", "alcohol_drinks", "date", "time",
)


class UpdateFoodArgs(ToolArgs):
    entry_id: int = Field(description="ID of the food_log entry to edit.")
    food_name: Optional[str] = None
    meal: Optional[MealType] = None
    servings: Optional[float] = None
    calories: Optional[float] = None
    protein: Optional[float] = None
    carbs: Optional[float] = None
    fat: Optional[float] = None
    fiber: Optional[float] = None
    caffeine: Optional[float] = None
    alcohol_drinks: Optional[float] = None
    date: Optional[str] = Field(default=None, description="Date (YYYY-MM-DD).")
    time: Optional[str] = Field(default=None, description="Local time (HH:MM) or null to clear.")


@register(
    name="update_food",
    description="Update fields on an existing food log entry (omitted fields stay unchanged; pass null to clear nullable fields).",
    args_model=UpdateFoodArgs,
    read_only=False,
    destructive=False,
    idempotent=True,
    not_counted_reason="write",
    clearable_fields=(
        "calories", "protein", "carbs", "fat", "fiber", "caffeine", "alcohol_drinks", "time",
    ),
)
def update_food(args: UpdateFoodArgs) -> str:
    return ds().update_food_log_entry(entry_id=args.entry_id, **set_fields(args, _UPDATE_FOOD_FIELDS))


class SetFoodGoalsArgs(ToolArgs):
    calorie_goal: Optional[int] = Field(default=None, description="Base daily calorie goal (kcal).")
    protein_pct: Optional[float] = Field(default=None, description="Protein percentage of calories (0-100).")
    carbs_pct: Optional[float] = Field(default=None, description="Carbs percentage of calories (0-100).")
    fat_pct: Optional[float] = Field(default=None, description="Fat percentage of calories (0-100).")
    protein_g: Optional[float] = Field(default=None, description="Protein goal in grams.")
    carbs_g: Optional[float] = Field(default=None, description="Carbs goal in grams.")
    fat_g: Optional[float] = Field(default=None, description="Fat goal in grams.")
    fiber_goal: Optional[int] = Field(default=None, description="Daily fiber goal (g).")
    goal_mode: Optional[Literal["fixed", "activity", "deficit"]] = Field(default=None, description="Calorie goal mode.")
    calorie_deficit: Optional[int] = Field(default=None, description="Daily deficit (kcal) when goal_mode='deficit'.")
    alcohol_weekly_goal: Optional[float] = Field(default=None, description="Weekly alcohol limit (US standard drinks; 0 means no drinking).")
    food_region: Optional[Literal["US", "UK"]] = Field(default=None, description="Preferred food search region ('US' or 'UK').")


@register(
    name="set_food_goals",
    description="Update the user's daily calorie, macro, fiber, deficit mode, or weekly alcohol goals.",
    args_model=SetFoodGoalsArgs,
    read_only=False,
    destructive=False,
    idempotent=True,
    not_counted_reason="write",
)
def set_food_goals(args: SetFoodGoalsArgs) -> str:
    return ds().set_food_goals(
        calorie_goal=args.calorie_goal,
        protein_pct=args.protein_pct,
        carbs_pct=args.carbs_pct,
        fat_pct=args.fat_pct,
        protein_g=args.protein_g,
        carbs_g=args.carbs_g,
        fat_g=args.fat_g,
        fiber_goal=args.fiber_goal,
        goal_mode=args.goal_mode,
        calorie_deficit=args.calorie_deficit,
        alcohol_weekly_goal=args.alcohol_weekly_goal,
        food_region=args.food_region,
    )

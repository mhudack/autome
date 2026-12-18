"""Calorie estimation utilities for workouts."""


def estimate_strength_calories(duration_seconds: int, total_volume: float = 0) -> int:
    """
    Estimate calories burned during strength training.

    Based on MET (Metabolic Equivalent of Task) values:
    - Strength training MET: 3.5-6.0 depending on intensity
    - Using MET of 5 for moderate strength training
    - Assuming average body weight of 75kg

    Formula: calories = MET × weight_kg × duration_hours
    Base: 5 × 75 × (duration_seconds / 3600) ≈ 0.104 × duration_seconds

    Additional adjustment for volume (intensity indicator):
    - Higher volume = higher intensity = more calories
    - Add ~1 calorie per 100kg of volume lifted
    """
    if not duration_seconds or duration_seconds <= 0:
        return 0

    # Base calories from duration (MET 5, 75kg body weight)
    base_calories = 0.104 * duration_seconds

    # Volume bonus: roughly 1 calorie per 100kg lifted
    volume_bonus = (total_volume or 0) / 100

    # Cap volume bonus at 50% of base to avoid unrealistic estimates
    volume_bonus = min(volume_bonus, base_calories * 0.5)

    return int(base_calories + volume_bonus)

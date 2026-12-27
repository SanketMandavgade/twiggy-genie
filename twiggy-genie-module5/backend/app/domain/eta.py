import math


def travel_minutes(distance_km: float, speed_kmh: float) -> int:
    """Straight-line distance at a constant speed, rounded up to whole minutes."""
    return math.ceil(round(distance_km / speed_kmh * 60, 9))


def dish_eta(prep_minutes: int, distance_km: float, speed_kmh: float) -> int:
    """ETA = preparation time + travel time."""
    return prep_minutes + travel_minutes(distance_km, speed_kmh)


def order_eta(prep_minutes: list[int], distance_km: float, speed_kmh: float) -> int:
    """One kitchen cooks everything in parallel, so the slowest dish sets the preparation time."""
    return dish_eta(max(prep_minutes), distance_km, speed_kmh)

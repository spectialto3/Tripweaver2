"""Straight-line hints for grouping; never evidence of travel time."""
import math


def distance_meters(left, right):
    latitude = math.radians((left.latitude + right.latitude) / 2)
    longitude_delta = (left.longitude - right.longitude) * math.cos(latitude)
    return 111_200 * math.hypot(left.latitude - right.latitude, longitude_delta)

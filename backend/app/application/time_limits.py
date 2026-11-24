"""Unbounded time stays internal; external JSON uses null, never Infinity."""
import math


def visible_seconds(seconds):
    return round(seconds, 1) if math.isfinite(seconds) else None


def timeout_delay(seconds):
    return max(.01, seconds) if math.isfinite(seconds) else None


def configured_seconds(seconds):
    return seconds if seconds > 0 else math.inf

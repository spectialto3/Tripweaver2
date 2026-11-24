"""Forecast scope is calculated, never inferred from model prose."""
import asyncio
from datetime import timedelta
import json
from zoneinfo import ZoneInfo

from ..contracts.trips import Fact, utcnow, uid


def weather_context(requirements, facts):
    today = utcnow().astimezone(ZoneInfo(requirements.timezone)).date()
    outside = bool(requirements.start_date and requirements.end_date and
                   (requirements.start_date < today or requirements.end_date > today + timedelta(days=15)))
    fresh = [f for f in facts.values() if f.field == "weather" and f.entity_id == requirements.destination and f.fresh(utcnow())]
    for fact in reversed(fresh):
        try:
            data = json.loads(fact.value)
            dates = data.get("daily", {}).get("time", [])
            if str(requirements.start_date) in dates and str(requirements.end_date) in dates:
                return {"status": "VERIFIED", "fact_id": fact.id, "forecast": data.get("daily", {}),
                        "message": "已有本次日期的天气预报；预报仍会变化，出行前复查。"}
        except (ValueError, TypeError, AttributeError):
            continue
    return {"status": "UNKNOWN", "outside_forecast_window": outside,
            "message": "日期超出当前天气适配器的预报范围，出行前确认天气。" if outside else
                       "当日天气尚未取得可用预报，出行前确认天气；不能据此声称日期超出预报范围。"}


def normalize_weather_notes(notes, requirements, facts):
    if not any("天气" in note for note in notes):
        return notes
    scope = weather_context(requirements, facts)
    other = [note for note in notes if "天气" not in note]
    if scope["status"] != "VERIFIED":
        other.append(scope["message"])
    return other


async def collect_weather(c, report_id):
    if getattr(c, "weather", None) is None or c.remaining_seconds < 25:
        return
    if c.repository.workflow_state(c.task_run_id).get("weather_attempted"):
        return
    c.repository.update_workflow(c.task_run_id, c.lease, weather_attempted=True)
    req = c.requirements
    if weather_context(req, c.evidence())["status"] == "VERIFIED":
        return
    report = c.repository.artifact(report_id, c.trip_id, "research")["payload"]
    if not report["places"]:
        return
    place = report["places"][0]
    try:
        async with asyncio.timeout(5):
            result = await c.weather.forecast(place["longitude"], place["latitude"], req.start_date, req.end_date)
    except TimeoutError:
        return
    facts = []
    if result.status == "OK":
        facts = [Fact(id=uid(), entity_id=req.destination, field="weather", value=json.dumps(result.data, ensure_ascii=False),
                      status="VERIFIED", source_url=result.source, observed_at=result.observed_at, expires_at=result.expires_at)]
    c.save("weather", [req.destination, str(req.start_date), str(req.end_date)], result, facts)

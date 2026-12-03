"""Evaluate queued v2 tasks against a checked-in scenario set.

Dry-run is the default. --execute performs real, potentially billable model calls.
Requires a migrated PostgreSQL database, Redis, a running worker and an existing
dedicated evaluation user. Never reports fixture tests as live agent success rates.
"""
import argparse
import asyncio
import json
from pathlib import Path

from app.contracts.trips import ACTIVE, CreateTrip, TripMessage, TripRequirements
from app.db.database import engine
from app.persistence.repository import Repository
from app.domain.evaluation import audit_result
from app.workers.worker import enqueue


async def evaluate(args):
    cases = json.loads(Path(args.cases).read_text(encoding="utf-8"))[:args.limit]
    if not args.execute:
        print(json.dumps({"cases": len(cases), "scenario_types": sorted({c['scenario'] for c in cases}), "model_calls": 0}, ensure_ascii=False, indent=2))
        return
    if not args.user_id:
        raise ValueError("--execute requires --user-id for an existing evaluation account")
    from app.db.models import User
    with Repository(engine).transaction() as s:
        if s.get(User, args.user_id) is None:
            raise ValueError("Evaluation user does not exist")
    repo = Repository(engine)
    results = []
    async def wait(run_id):
        run = repo.run(run_id)
        while run["status"] in ACTIVE:
            await asyncio.sleep(1)
            run = repo.run(run_id)
        return run

    def delivered(run):
        if run["status"] != "COMPLETED" or not run["artifact_id"]:
            return None
        artifact = repo.artifact(run["artifact_id"], run["trip_id"], "plan")
        return artifact["payload"] if artifact["run_id"] == run["id"] else None

    for case in cases:
        if case["scenario"] == "tool_failure":
            results.append({"case_id": case["id"], "scenario": case["scenario"], "status": "NOT_EVALUATED",
                            "accepted": False, "reason": "Live worker has no fault-injection hook; covered by offline adapter failure tests."})
            Path(args.output).write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
            continue
        req = TripRequirements.model_validate(case["requirements"])
        trip, run = repo.create(args.user_id, CreateTrip(requirements=req, message=case["message"]))
        await enqueue(run["id"])
        result = await wait(run["id"])
        initial_status = result["status"]
        base = delivered(result)
        if case.get("followup") and initial_status == "COMPLETED":
            next_run = repo.message(trip["id"], args.user_id, TripMessage(content=case["followup"]))
            await enqueue(next_run["id"])
            result = await wait(next_run["id"])
        level = (result.get("workflow_state") or {}).get("delivery_level")
        reports = [a["payload"] for a in repo.artifacts(trip["id"], "research") if a["run_id"] == result["id"]]
        quality = audit_result(result["status"], result["requirements"], delivered(result),
                               reports, [o["payload"] for o in repo.observations(trip["id"])],
                               base=base, preserve_dates=[str(req.start_date)] if case.get("followup") else [])
        results.append({"case_id": case["id"], "scenario": case["scenario"], "trip_id": trip["id"],
                        "run_id": result["id"], "initial_status": initial_status, "status": result["status"],
                        "delivery_level": level, "schedule_delivered": delivered(result) is not None,
                        "accepted": result["status"] in case["acceptable_statuses"] and quality["passed"],
                        "quality": quality, "counters": result["counters"], "error": result["error"]})
        Path(args.output).write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    normal = [r for r in results if r["scenario"] == "normal"]
    preservation = [r["quality"]["preservation_passed"] for r in results if r.get("quality", {}).get("preservation_passed") is not None]
    print(json.dumps({"evaluated": sum(r["status"] != "NOT_EVALUATED" for r in results), "accepted": sum(r["accepted"] for r in results),
                      "not_evaluated": sum(r["status"] == "NOT_EVALUATED" for r in results),
                      "false_completed_count": sum(r.get("quality", {}).get("false_completed", False) for r in results),
                      "unsupported_verified_count": sum(r.get("quality", {}).get("unsupported_verified_count", 0) for r in results),
                      "unchanged_day_preservation_rate": sum(preservation) / len(preservation) if preservation else None,
                      "normal_completion_rate": sum(r["accepted"] for r in normal) / len(normal) if normal else None,
                      "results": args.output}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--cases", default=str(Path(__file__).resolve().parents[2] / "tests" / "evals" / "scenarios.json"))
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--user-id")
    parser.add_argument("--limit", type=int, default=50)
    parser.add_argument("--output", default="agent_eval_results.json")
    args = parser.parse_args()
    if args.execute:
        asyncio.run(evaluate(args))
    else:
        cases = json.loads(Path(args.cases).read_text(encoding="utf-8"))[:args.limit]
        print(json.dumps({"cases": len(cases), "scenario_types": sorted({c['scenario'] for c in cases}), "model_calls": 0}, ensure_ascii=False, indent=2))

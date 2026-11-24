"""Account deletion is exercised only against isolated fixture databases."""
import pytest
from sqlalchemy import insert, select

from app.application.user_data_lifecycle import delete_user_data
from app.contracts.trips import CreateTrip
from app.db import models as legacy
from app.persistence.models import Artifact, PlanVersion, TaskEvent, TaskRun, ToolObservation, Trip, UserPreferences, ValidationRecord
from app.persistence.repository import Conflict, NotFound, Repository
from app.persistence.session_schema import session_metadata


def setup_accounts(repo, req):
    with repo.transaction() as session:
        for user_id in ("delete-me", "keep-me"):
            session.add(legacy.User(id=user_id, email=user_id + "@example.invalid"))
    strict = Repository(repo.engine, require_account=True)
    owned = strict.create("delete-me", CreateTrip(requirements=req))
    other = strict.create("keep-me", CreateTrip(requirements=req))
    return strict, owned, other


def test_delete_account_removes_v2_sdk_and_retired_data_without_other_users(repo, sample):
    strict, (trip, run), (other_trip, other_run) = setup_accounts(repo, sample[0])
    assert strict.claim(run["id"], "old-worker")
    observation = strict.observe(run["id"], "old-worker", "one", {"status": "OK"})
    artifact = strict.save_artifact(run["id"], "old-worker", "plan", "plan", {})
    sdk = session_metadata()
    sdk.create_all(repo.engine)
    with repo.transaction() as session:
        validation = ValidationRecord(run_id=run["id"], artifact_id=artifact["id"], payload={})
        session.add(validation)
        session.flush()
        session.add(PlanVersion(trip_id=trip["id"], run_id=run["id"], version=1,
                                artifact_id=artifact["id"], validation_id=validation.id, payload={}, diff={}))
        session.add(UserPreferences(user_id="delete-me", preferences=["轻松"]))
        session.add(legacy.UserProfile(user_id="delete-me"))
        session.add(legacy.CommunityPost(id="owned-post", user_id="delete-me", content="owned"))
        session.add(legacy.CommunityPost(id="other-post", user_id="keep-me", content="other"))
        session.add(legacy.CommunityPostLike(post_id="owned-post", user_id="keep-me"))
        session.add(legacy.CommunityPostLike(post_id="other-post", user_id="keep-me"))
        session.add(legacy.CollabTrip(id="owned-collab", owner_user_id="delete-me", title="owned"))
        session.add(legacy.CollabTripMember(trip_id="owned-collab", user_id="keep-me"))
        for tid in (trip["id"], other_trip["id"]):
            sid = "trip:" + tid
            session.execute(insert(sdk.tables["agent_sessions"]).values(session_id=sid))
            session.execute(insert(sdk.tables["agent_messages"]).values(session_id=sid, message_data='{"role":"user","content":"private"}'))
    with repo.transaction() as session:
        result = delete_user_data(session, "delete-me")
    assert result == {"trips_removed": 1, "runs_removed": 1, "sessions_removed": 1}
    with repo.transaction() as session:
        assert session.get(legacy.User, "delete-me") is None
        assert session.get(legacy.User, "keep-me") is not None
        assert session.get(Trip, trip["id"]) is None
        assert session.get(Trip, other_trip["id"]) is not None
        for model in (TaskRun, TaskEvent, Artifact, ValidationRecord, PlanVersion, ToolObservation):
            criterion = model.id == run["id"] if model is TaskRun else model.run_id == run["id"]
            assert session.scalar(select(model).where(criterion)) is None
        assert session.get(UserPreferences, "delete-me") is None
        assert session.scalar(select(legacy.UserProfile).where(legacy.UserProfile.user_id == "delete-me")) is None
        assert session.get(legacy.CommunityPost, "owned-post") is None
        assert session.get(legacy.CommunityPost, "other-post") is not None
        assert list(session.scalars(select(legacy.CommunityPostLike.post_id))) == ["other-post"]
        assert session.scalar(select(legacy.CollabTripMember)) is None
        assert list(session.scalars(select(sdk.tables["agent_sessions"].c.session_id))) == ["trip:" + other_trip["id"]]
        assert len(list(session.scalars(select(sdk.tables["agent_messages"].c.id)))) == 1
    with pytest.raises(Conflict):
        strict.observe(run["id"], "old-worker", "late", {})
    with pytest.raises(NotFound):
        strict.create("delete-me", CreateTrip(requirements=sample[0]))


def test_deletion_rolls_back_as_one_transaction(repo, sample):
    _, (trip, run), _ = setup_accounts(repo, sample[0])
    with pytest.raises(RuntimeError):
        with repo.transaction() as session:
            delete_user_data(session, "delete-me")
            raise RuntimeError("Injected failure before caller commit")
    with repo.transaction() as session:
        assert session.get(legacy.User, "delete-me").is_active
        assert session.get(Trip, trip["id"]) is not None
        assert session.get(TaskRun, run["id"]).status == "CREATED"


def test_production_repository_rejects_disabled_accounts(repo, sample):
    strict, _, _ = setup_accounts(repo, sample[0])
    with repo.transaction() as session:
        session.get(legacy.User, "delete-me").is_active = False
    with pytest.raises(NotFound):
        strict.create("delete-me", CreateTrip(requirements=sample[0]))

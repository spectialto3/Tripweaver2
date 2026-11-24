"""Transactional account data removal, including retired data and SDK memory.

The caller owns the transaction/commit. No network or file deletion is performed.
Production trip creation locks the same User row, preventing new orphan trips
from concurrent requests whose authentication was resolved before deletion.
"""
from sqlalchemy import delete, inspect, or_, select

from ..db import models as legacy
from ..persistence.models import Artifact, PlanVersion, TaskEvent, TaskRun, ToolObservation, Trip, UserPreferences, ValidationRecord
from ..persistence.session_schema import session_metadata


def delete_user_data(session, user_id):
    """Fence work and remove this user's database data in dependency order."""
    user = session.scalar(select(legacy.User).where(legacy.User.id == user_id).with_for_update())
    if user is None:
        raise ValueError("User not found")
    user.is_active = False
    session.flush()
    trip_ids = list(session.scalars(select(Trip.id).where(Trip.user_id == user_id)))
    run_ids = list(session.scalars(select(TaskRun.id).where(TaskRun.trip_id.in_(trip_ids)).order_by(TaskRun.id).with_for_update()))
    if run_ids:
        for run in session.scalars(select(TaskRun).where(TaskRun.id.in_(run_ids))):
            run.lease, run.status = None, "CANCELLED"
        session.flush()
    session_ids = [f"trip:{key}" for key in trip_ids]
    tables = set(inspect(session.connection()).get_table_names())
    sdk = session_metadata()
    if session_ids and {"agent_sessions", "agent_messages"}.issubset(tables):
        session.execute(delete(sdk.tables["agent_messages"]).where(sdk.tables["agent_messages"].c.session_id.in_(session_ids)))
        session.execute(delete(sdk.tables["agent_sessions"]).where(sdk.tables["agent_sessions"].c.session_id.in_(session_ids)))
    for model in (PlanVersion, ValidationRecord, ToolObservation, TaskEvent, Artifact):
        column = model.run_id
        session.execute(delete(model).where(column.in_(run_ids)))
    session.execute(delete(TaskRun).where(TaskRun.id.in_(run_ids)))
    session.execute(delete(Trip).where(Trip.id.in_(trip_ids)))
    session.execute(delete(UserPreferences).where(UserPreferences.user_id == user_id))

    # Retired modules are not imported by the planner, but existing account data
    # still has a lifecycle. Remove dependent interactions on owned content too.
    cards = list(session.scalars(select(legacy.CommunityTripCardRecord.id).where(legacy.CommunityTripCardRecord.author_user_id == user_id)))
    posts = list(session.scalars(select(legacy.CommunityPost.id).where(legacy.CommunityPost.user_id == user_id)))
    collab = list(session.scalars(select(legacy.CollabTrip.id).where(legacy.CollabTrip.owner_user_id == user_id)))
    for model in (legacy.CommunityInteraction, legacy.CommunityComment):
        session.execute(delete(model).where(or_(model.user_id == user_id, model.card_id.in_(cards))))
    for model in (legacy.CommunityPostLike, legacy.CommunityPostComment):
        session.execute(delete(model).where(or_(model.user_id == user_id, model.post_id.in_(posts))))
    session.execute(delete(legacy.CommunityFollow).where(or_(legacy.CommunityFollow.follower_user_id == user_id,
                                                            legacy.CommunityFollow.followed_user_id == user_id)))
    for model in (legacy.CollabTripVote, legacy.CollabTripComment, legacy.CollabTripChange, legacy.CollabTripMember):
        session.execute(delete(model).where(or_(model.user_id == user_id, model.trip_id.in_(collab))))
    session.execute(delete(legacy.CollabTripInvite).where(or_(legacy.CollabTripInvite.inviter_user_id == user_id,
                                                            legacy.CollabTripInvite.invitee_user_id == user_id,
                                                            legacy.CollabTripInvite.trip_id.in_(collab))))
    session.execute(delete(legacy.CollabTrip).where(legacy.CollabTrip.id.in_(collab)))
    session.execute(delete(legacy.CommunityPost).where(legacy.CommunityPost.id.in_(posts)))
    session.execute(delete(legacy.CommunityTripCardRecord).where(legacy.CommunityTripCardRecord.id.in_(cards)))
    for model in (legacy.UserProfile, legacy.TripHistory, legacy.UserFeedback, legacy.MemoryItem):
        session.execute(delete(model).where(model.user_id == user_id))
    session.execute(delete(legacy.User).where(legacy.User.id == user_id))
    return {"trips_removed": len(trip_ids), "runs_removed": len(run_ids), "sessions_removed": len(session_ids)}

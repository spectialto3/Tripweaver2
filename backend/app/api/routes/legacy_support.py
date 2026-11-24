"""Compatibility endpoints that do not depend on the legacy agent runtime."""
from fastapi import APIRouter, Depends, HTTPException
from ...db.models import User
from ...models.schemas import TripScoreRequest, TripScoreResponse
from ...services.security_service import get_current_user
from ...services.plan_score_service import get_plan_score_service

router = APIRouter(prefix="/trip", tags=["legacy compatibility"])


@router.post("/score", response_model=TripScoreResponse)
def score(payload: TripScoreRequest, user: User = Depends(get_current_user)):
    return TripScoreResponse(success=True, message="历史展示评分，不代表 v2 验证状态", data=get_plan_score_service().evaluate_trip_plan(payload.plan, payload.summary))


@router.post("/plan")
def retired_plan(user: User = Depends(get_current_user)):
    raise HTTPException(410, "旧同步规划接口已停用，请使用 POST /api/v2/trips")

from fastapi.testclient import TestClient

from app.api.main import app


def test_retired_features_have_no_callable_business_endpoints():
    client = TestClient(app)
    for path in ("/api/community/feed", "/api/collab/trips", "/api/tracks", "/api/user/profile/me", "/api/kb/stats"):
        assert client.get(path).status_code == 404
    # The retired synchronous planner has been removed, not merely disabled.
    assert client.post("/api/trip/plan", json={}).status_code == 404
    assert client.post("/api/trip/score", json={}).status_code == 404
    # Removing the old products must not remove the planning/authentication surfaces.
    assert client.get("/api/v2/trips").status_code == 401
    assert client.get("/api/auth/me").status_code == 401

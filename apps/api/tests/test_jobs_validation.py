from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app)


def test_rejects_too_short_claim():
    response = client.post("/jobs", json={"claim_text": "hi"})
    assert response.status_code == 422

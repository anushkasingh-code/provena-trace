from fastapi.testclient import TestClient

from app import main

client = TestClient(main.app)


def test_health_returns_ok():
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_home_serves_claim_form_and_safe_event_client():
    response = client.get("/")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    assert '<form id="claim-form">' in response.text
    assert "new EventSource" in response.text
    assert 'event.type === "complete"' in response.text
    assert 'typeof detail === "string"' in response.text
    assert response.text.index(
        "submitButton.disabled = false;",
        response.text.index('event.type === "complete"'),
    ) < response.text.index('source.addEventListener("error"')
    assert (
        "submitButton.disabled = false;"
        in response.text[response.text.index('source.addEventListener("error"') :]
    )
    assert (
        "submitButton.disabled = false;\n          source = new EventSource"
        not in response.text
    )
    assert 'addEventListener("error"' in response.text
    assert "Connection problem" in response.text
    assert "textContent" in response.text
    assert "innerHTML" not in response.text
    assert "<script src=" not in response.text

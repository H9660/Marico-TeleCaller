"""The voice HTTP surface that the call page relies on (M11). Needs Pipecat (CI, Docker)."""

import os

import pytest
from fastapi.testclient import TestClient

from app.agent.llm import FakeLLM
from app.core.config import Settings
from app.main import create_app


@pytest.fixture
def client():
    try:
        import pipecat.transports.smallwebrtc.transport  # noqa: F401
    except ImportError:
        if os.environ.get("REQUIRE_VOICE"):
            pytest.fail("REQUIRE_VOICE is set but Pipecat cannot be imported")
        pytest.skip("Pipecat not installed (pip install .[voice]; not on Windows)")
    settings = Settings(
        _env_file=None,
        voice_turn_url="turn:127.0.0.1:3478",
        voice_turn_username="u",
        voice_turn_password="p",
        voice_relay_only=True,
    )
    with TestClient(create_app(settings, llm=FakeLLM([]))) as c:
        yield c


def test_the_page_is_given_the_turn_relay_and_relay_only(client):
    """The call page sends its relay candidates with the offer (no trickle). UDP and TCP are both
    offered: from Chrome to Docker Desktop either path can stall while the other works."""
    body = client.get("/api/v1/voice/ice").json()
    assert body == {
        "iceServers": [
            {
                "urls": ["turn:127.0.0.1:3478", "turn:127.0.0.1:3478?transport=tcp"],
                "username": "u",
                "credential": "p",
            }
        ],
        "relayOnly": True,
    }

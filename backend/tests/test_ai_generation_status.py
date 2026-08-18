from datetime import datetime

from app.api.v1.ai import _set_generation_state
from app.models.ai import ChatSession


def test_generation_state_tracks_processing_and_failure():
    session = ChatSession(title="status test", generation_status="idle")

    _set_generation_state(session, "processing")
    assert session.generation_status == "processing"
    assert isinstance(session.generation_started_at, datetime)
    assert session.generation_error is None

    _set_generation_state(session, "failed", "x" * 2100)
    assert session.generation_status == "failed"
    assert len(session.generation_error or "") == 2000

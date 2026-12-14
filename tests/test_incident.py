"""Incident log contract: who typed the order, and notify-once bookkeeping."""

import json

import pytest

from src.services import incident


@pytest.fixture
def log_path(tmp_path, monkeypatch):
    path = tmp_path / "incidents.jsonl"
    monkeypatch.setattr(incident, "INCIDENT_LOG", path)
    return path


@pytest.mark.asyncio
async def test_report_incident_records_the_person_who_typed_the_order(log_path):
    await incident.report_incident(
        bot=None,
        chat_id=951666623,
        stage="text_extraction",
        title="boom",
        raw_text="khách A Vang 0913260179",
        user_chat_id=8798829578,
    )

    entry = json.loads(log_path.read_text(encoding="utf-8").splitlines()[0])
    assert entry["chat_id"] == 951666623
    assert entry["user_chat_id"] == 8798829578
    assert entry["resolved"] is False
    assert "0913260179" not in entry["raw_text"]  # redacted


def test_incident_chat_id_prefers_the_person_who_typed_it(log_path):
    """Staff enter orders for customers, so user_chat_id is who to tell to re-enter."""
    log_path.write_text(
        json.dumps({"stage": "text_extraction", "chat_id": 1, "user_chat_id": 2, "resolved": False})
        + "\n",
        encoding="utf-8",
    )
    assert incident.incident_chat_id() == 2


def test_incident_chat_id_falls_back_to_source_chat(log_path):
    log_path.write_text(
        json.dumps({"stage": "text_extraction", "chat_id": 1, "user_chat_id": None, "resolved": False})
        + "\n",
        encoding="utf-8",
    )
    assert incident.incident_chat_id() == 1


def test_mark_notified_stops_the_same_incident_being_reported_twice(log_path):
    log_path.write_text(
        json.dumps({"stage": "text_extraction", "chat_id": 1, "resolved": False}) + "\n",
        encoding="utf-8",
    )
    incident.mark_notified()

    entry = json.loads(log_path.read_text(encoding="utf-8").splitlines()[0])
    assert entry["notified"] is True
    assert incident.incident_chat_id() is None


def test_user_facing_copy_has_no_technical_jargon():
    """The reader is elderly and non-technical: plain Vietnamese only."""
    forbidden = ("LLM", "model", "timeout", "API", "lỗi 4", "traceback", "commit", "exception")
    for text in (
        incident.USER_RETRY_ORDER,
        incident.USER_RETRY_ACTION,
        incident.USER_ORDER_NOT_FIXED,
    ):
        assert "nhắn lại" in text or "bấm lại" in text
        for word in forbidden:
            assert word.lower() not in text.lower()

def test_missing_phone_reply_shows_a_filled_in_example():
    """A user who keeps re-sending the same text needs an example, not another error."""
    assert "Ví dụ" in incident.USER_RETRY_ORDER
    assert "0901234567" in incident.USER_RETRY_ORDER

def test_not_an_order_reply_is_plain_and_points_at_the_right_button():
    """Owner's rule: order lists come from the quick-action button or Tra cứu đơn —
    a typed label gets guidance, never an automatic action."""
    assert "Ví dụ" in incident.USER_NOT_AN_ORDER
    assert "Đơn chờ làm" in incident.USER_NOT_AN_ORDER
    assert "Tra cứu đơn" in incident.USER_NOT_AN_ORDER
    for word in ("LLM", "model", "timeout", "API", "traceback", "JSON"):
        assert word.lower() not in incident.USER_NOT_AN_ORDER.lower()

def test_missing_phone_copy_states_the_order_was_not_saved():
    """User sent "Đơn đã tạo" while nothing was saved; the reply must lead with that."""
    assert "ĐƠN CHƯA ĐƯỢC LƯU" in incident.USER_RETRY_ORDER
    assert "số điện thoại" in incident.USER_RETRY_ORDER

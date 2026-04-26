"""
Tests for GET /api/v1/cases/{id}/chat and POST /api/v1/cases/{id}/chat.

SSE event shape reference:
  Token:    {"type": "chat_token", "content": str}
  Complete: {"type": "chat_complete"}
  Saved:    {"type": "chat_saved", "message_id": str}
  Error:    {"type": "error", "detail": str}
"""

import json
from unittest.mock import patch

import pytest

from tests.conftest import ANALYZE_FORM_BODY, HEADERS_A, HEADERS_B, collect_sse, run_analyze

CHAT_QUESTION = "What is the limitation period for this contract claim?"

MOCK_REPLY_TOKENS = [
    "The limitation period ",
    "is 6 years ",
    "under the Limitation of Actions Act.",
]
MOCK_REPLY = "".join(MOCK_REPLY_TOKENS)


# ── Fixtures ──────────────────────────────────────────────────────────────────


async def _fake_chat_agent(user_message, steps, history):
    for token in MOCK_REPLY_TOKENS:
        yield f"data: {json.dumps({'type': 'chat_token', 'content': token})}\n\n"
    yield f"data: {json.dumps({'type': 'chat_complete'})}\n\n"


@pytest.fixture
def mock_chat_agent():
    with patch("src.api.routes_chat.run_chat_agent", side_effect=_fake_chat_agent):
        yield


# ── Helpers ───────────────────────────────────────────────────────────────────


async def _post_chat(client, case_id, content=CHAT_QUESTION, headers=HEADERS_A):
    """POST a chat message and return (status_code, events_list)."""
    async with client.stream(
        "POST",
        f"/api/v1/cases/{case_id}/chat",
        json={"content": content},
        headers=headers,
    ) as resp:
        status = resp.status_code
        events = await collect_sse(resp) if status == 200 else []
    return status, events


async def _get_chat(client, case_id, headers=HEADERS_A):
    return await client.get(f"/api/v1/cases/{case_id}/chat", headers=headers)


# ── GET — empty state ─────────────────────────────────────────────────────────


async def test_get_chat_empty_for_new_case(client, mock_agents):
    case_id = await run_analyze(client)
    r = await _get_chat(client, case_id)
    assert r.status_code == 200
    assert r.json() == []


async def test_get_chat_404_for_nonexistent_case(client):
    r = await _get_chat(client, "does-not-exist")
    assert r.status_code == 404


async def test_get_chat_404_cross_user(client, mock_agents):
    """User B cannot read User A's chat history."""
    case_id = await run_analyze(client, headers=HEADERS_A)
    r = await _get_chat(client, case_id, headers=HEADERS_B)
    assert r.status_code == 404


# ── POST — input validation ───────────────────────────────────────────────────


async def test_post_chat_422_blank_content(client, mock_agents):
    case_id = await run_analyze(client)
    r = await client.post(
        f"/api/v1/cases/{case_id}/chat",
        json={"content": "   "},
        headers=HEADERS_A,
    )
    assert r.status_code == 422


async def test_post_chat_422_content_too_long(client, mock_agents):
    case_id = await run_analyze(client)
    r = await client.post(
        f"/api/v1/cases/{case_id}/chat",
        json={"content": "x" * 8001},
        headers=HEADERS_A,
    )
    assert r.status_code == 422


async def test_post_chat_422_missing_content_field(client, mock_agents):
    case_id = await run_analyze(client)
    r = await client.post(
        f"/api/v1/cases/{case_id}/chat",
        json={},
        headers=HEADERS_A,
    )
    assert r.status_code == 422


# ── POST — access control ─────────────────────────────────────────────────────


async def test_post_chat_404_for_nonexistent_case(client, mock_chat_agent):
    status, _ = await _post_chat(client, "does-not-exist")
    assert status == 404


async def test_post_chat_404_cross_user(client, mock_agents, mock_chat_agent):
    """User B cannot send a chat message to User A's case."""
    case_id = await run_analyze(client, headers=HEADERS_A)
    status, _ = await _post_chat(client, case_id, headers=HEADERS_B)
    assert status == 404


async def test_post_chat_422_for_failed_case(client, mock_agents, mock_chat_agent):
    """Chat is only available for COMPLETED cases."""
    mock_agents["extraction"].side_effect = RuntimeError("boom")
    async with client.stream(
        "POST", "/api/v1/analyze", data=ANALYZE_FORM_BODY, headers=HEADERS_A
    ) as resp:
        await collect_sse(resp)
    history = (await client.get("/api/v1/cases", headers=HEADERS_A)).json()
    failed_case_id = history[0]["id"]

    r = await client.post(
        f"/api/v1/cases/{failed_case_id}/chat",
        json={"content": CHAT_QUESTION},
        headers=HEADERS_A,
    )
    assert r.status_code == 422


# ── POST — SSE streaming ──────────────────────────────────────────────────────


async def test_post_chat_streams_chat_token_events(client, mock_agents, mock_chat_agent):
    case_id = await run_analyze(client)
    _, events = await _post_chat(client, case_id)
    token_events = [e for e in events if e.get("type") == "chat_token"]
    assert len(token_events) == len(MOCK_REPLY_TOKENS)


async def test_post_chat_token_content_matches_mock(client, mock_agents, mock_chat_agent):
    case_id = await run_analyze(client)
    _, events = await _post_chat(client, case_id)
    tokens = [e["content"] for e in events if e.get("type") == "chat_token"]
    assert "".join(tokens) == MOCK_REPLY


async def test_post_chat_ends_with_chat_saved_event(client, mock_agents, mock_chat_agent):
    case_id = await run_analyze(client)
    _, events = await _post_chat(client, case_id)
    last = events[-1]
    assert last.get("type") == "chat_saved"
    assert "message_id" in last


async def test_post_chat_saved_message_id_is_non_empty_string(client, mock_agents, mock_chat_agent):
    case_id = await run_analyze(client)
    _, events = await _post_chat(client, case_id)
    saved_event = next(e for e in events if e.get("type") == "chat_saved")
    assert isinstance(saved_event["message_id"], str)
    assert saved_event["message_id"] != ""


# ── POST — persistence ────────────────────────────────────────────────────────


async def test_post_chat_persists_user_message(client, mock_agents, mock_chat_agent):
    case_id = await run_analyze(client)
    await _post_chat(client, case_id)
    messages = (await _get_chat(client, case_id)).json()
    user_msgs = [m for m in messages if m["role"] == "user"]
    assert len(user_msgs) == 1
    assert user_msgs[0]["content"] == CHAT_QUESTION


async def test_post_chat_persists_assistant_message(client, mock_agents, mock_chat_agent):
    case_id = await run_analyze(client)
    await _post_chat(client, case_id)
    messages = (await _get_chat(client, case_id)).json()
    assistant_msgs = [m for m in messages if m["role"] == "assistant"]
    assert len(assistant_msgs) == 1
    assert assistant_msgs[0]["content"] == MOCK_REPLY


async def test_post_chat_two_messages_saved_per_turn(client, mock_agents, mock_chat_agent):
    case_id = await run_analyze(client)
    await _post_chat(client, case_id)
    messages = (await _get_chat(client, case_id)).json()
    assert len(messages) == 2


async def test_post_chat_message_fields_present(client, mock_agents, mock_chat_agent):
    case_id = await run_analyze(client)
    await _post_chat(client, case_id)
    for msg in (await _get_chat(client, case_id)).json():
        for field in ["id", "role", "content", "created_at"]:
            assert field in msg, f"Missing field: {field}"


async def test_post_chat_message_roles_are_user_and_assistant(client, mock_agents, mock_chat_agent):
    case_id = await run_analyze(client)
    await _post_chat(client, case_id)
    roles = [m["role"] for m in (await _get_chat(client, case_id)).json()]
    assert set(roles) == {"user", "assistant"}


# ── Multi-turn conversation ───────────────────────────────────────────────────


async def test_multiple_turns_accumulate_messages(client, mock_agents, mock_chat_agent):
    case_id = await run_analyze(client)
    await _post_chat(client, case_id, content="First question?")
    await _post_chat(client, case_id, content="Second question?")
    messages = (await _get_chat(client, case_id)).json()
    assert len(messages) == 4


async def test_multiple_turns_messages_ordered_chronologically(
    client, mock_agents, mock_chat_agent
):
    case_id = await run_analyze(client)
    await _post_chat(client, case_id, content="First question?")
    await _post_chat(client, case_id, content="Second question?")
    messages = (await _get_chat(client, case_id)).json()
    contents = [m["content"] for m in messages if m["role"] == "user"]
    assert contents == ["First question?", "Second question?"]


# ── User isolation ────────────────────────────────────────────────────────────


async def test_chat_messages_are_user_isolated(client, mock_agents, mock_chat_agent):
    """User B's chat on their own case is invisible to User A."""
    case_a = await run_analyze(client, headers=HEADERS_A)
    case_b = await run_analyze(client, headers=HEADERS_B)

    await _post_chat(client, case_b, headers=HEADERS_B)

    messages_a = (await _get_chat(client, case_a, headers=HEADERS_A)).json()
    assert messages_a == []


# ── DELETE regression ─────────────────────────────────────────────────────────


async def test_delete_case_also_removes_chat_messages(client, mock_agents, mock_chat_agent):
    """Deleting a case must not leave orphaned chat_messages rows."""
    case_id = await run_analyze(client)
    await _post_chat(client, case_id)

    r = await client.delete(f"/api/v1/cases/{case_id}", headers=HEADERS_A)
    assert r.status_code == 204

    # Case is gone
    assert (await client.get(f"/api/v1/cases/{case_id}", headers=HEADERS_A)).status_code == 404

    # Chat endpoint also returns 404 (case no longer exists, not just empty messages)
    assert (await _get_chat(client, case_id)).status_code == 404

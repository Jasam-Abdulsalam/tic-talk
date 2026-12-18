import json

import pytest
from django.test import AsyncClient

from tutor import services
from tutor.models import Conversation, Correction, Message
from tutor.services import GrammarCheck, Issue

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture
def fake_llm(monkeypatch):
    calls = {}

    async def fake_stream(messages):
        calls["messages"] = messages
        for part in ["That sounds ", "fun! ", "What did you watch?"]:
            yield part

    async def fake_grammar(text, level):
        return GrammarCheck(
            has_errors=True,
            corrected="I went to the cinema yesterday.",
            issues=[Issue(original="go", fix="went", explanation="Use past tense for yesterday.")],
            tip="",
        )

    monkeypatch.setattr(services, "stream_reply", fake_stream)
    monkeypatch.setattr(services, "check_grammar", fake_grammar)
    return calls


def parse_sse(body: str) -> list[tuple[str, dict]]:
    events = []
    for block in body.strip().split("\n\n"):
        lines = dict(line.split(": ", 1) for line in block.splitlines())
        events.append((lines["event"], json.loads(lines["data"])))
    return events


async def stream(client, conversation_id, text):
    res = await client.post(
        f"/api/conversations/{conversation_id}/messages/",
        data=json.dumps({"text": text}),
        content_type="application/json",
    )
    body = b"".join([chunk async for chunk in res.streaming_content]).decode()
    return res, parse_sse(body)


def test_topics_listed(auth_api):
    res = auth_api.get("/api/topics/")
    ids = {t["id"] for t in res.json()}
    assert {"anything", "strangers", "movies", "hobbies"} <= ids
    assert "persona" not in res.json()[0]  # prompts are not exposed


def test_create_conversation_starts_with_opener(auth_api):
    res = auth_api.post("/api/conversations/", {"topic": "movies"}, format="json")
    assert res.status_code == 201
    messages = res.json()["messages"]
    assert len(messages) == 1 and messages[0]["role"] == "assistant"


def test_create_conversation_rejects_unknown_topic(auth_api):
    assert auth_api.post("/api/conversations/", {"topic": "nope"}, format="json").status_code == 400


async def test_send_message_streams_reply_and_correction(user, fake_llm):
    client = AsyncClient()
    await client.aforce_login(user)
    conv = await Conversation.objects.acreate(user=user, topic="movies")
    await Message.objects.acreate(
        conversation=conv, role="assistant", content="Hi! Favourite film?"
    )

    res, events = await stream(client, conv.id, "I go to the cinema yesterday.")
    assert res["Content-Type"] == "text/event-stream"
    names = [name for name, _ in events]
    assert names[0] == "user_message" and names[-1] == "done"
    assert "".join(d["text"] for n, d in events if n == "delta") == (
        "That sounds fun! What did you watch?"
    )
    correction = next(d for n, d in events if n == "correction")
    assert correction["has_errors"] and correction["issues"][0]["fix"] == "went"

    # history + system prompt went to the model
    assert fake_llm["messages"][0]["role"] == "system"
    assert fake_llm["messages"][1]["content"] == "Hi! Favourite film?"
    assert fake_llm["messages"][-1]["content"] == "I go to the cinema yesterday."

    # persisted
    assert await Message.objects.filter(conversation=conv).acount() == 3
    assert await Correction.objects.filter(message__conversation=conv).acount() == 1


async def test_send_message_llm_failure_returns_error_event(user, monkeypatch):
    from core.llm import LLMError

    async def broken_stream(messages):
        raise LLMError("401 invalid key")
        yield  # pragma: no cover

    async def fake_grammar(text, level):
        return GrammarCheck(has_errors=False, corrected=text)

    monkeypatch.setattr(services, "stream_reply", broken_stream)
    monkeypatch.setattr(services, "check_grammar", fake_grammar)
    client = AsyncClient()
    await client.aforce_login(user)
    conv = await Conversation.objects.acreate(user=user, topic="anything")

    _, events = await stream(client, conv.id, "Hello there my friend")
    assert events[-1][0] == "error"
    assert "401" not in json.dumps(events)  # internal details never leak
    assert await Message.objects.filter(conversation=conv).acount() == 0  # user msg rolled back


async def test_cannot_post_to_someone_elses_conversation(user, other_user, fake_llm):
    conv = await Conversation.objects.acreate(user=other_user, topic="anything")
    client = AsyncClient()
    await client.aforce_login(user)
    res = await client.post(
        f"/api/conversations/{conv.id}/messages/",
        data=json.dumps({"text": "hi"}),
        content_type="application/json",
    )
    assert res.status_code == 404


async def test_send_message_requires_login(fake_llm, user):
    conv = await Conversation.objects.acreate(user=user, topic="anything")
    res = await AsyncClient().post(
        f"/api/conversations/{conv.id}/messages/",
        data=json.dumps({"text": "hi"}),
        content_type="application/json",
    )
    assert res.status_code == 401


async def test_send_message_validates_length(user, fake_llm):
    client = AsyncClient()
    await client.aforce_login(user)
    conv = await Conversation.objects.acreate(user=user, topic="anything")
    res = await client.post(
        f"/api/conversations/{conv.id}/messages/",
        data=json.dumps({"text": "x" * 1001}),
        content_type="application/json",
    )
    assert res.status_code == 400


def test_conversation_isolation_in_api(auth_api, other_user):
    other = Conversation.objects.create(user=other_user, topic="anything")
    assert auth_api.get(f"/api/conversations/{other.id}/").status_code == 404
    assert auth_api.delete(f"/api/conversations/{other.id}/").status_code == 404
    assert auth_api.get("/api/conversations/").json() == []


def test_history_list_has_preview_and_mistakes(auth_api, user):
    conv = Conversation.objects.create(user=user, topic="hobbies")
    Message.objects.create(conversation=conv, role="assistant", content="Hi")
    msg = Message.objects.create(conversation=conv, role="user", content="I likes painting")
    Correction.objects.create(message=msg, has_errors=True, corrected="I like painting")
    item = auth_api.get("/api/conversations/").json()[0]
    assert item["preview"] == "I likes painting"
    assert item["message_count"] == 2 and item["mistakes"] == 1


def test_system_prompt_includes_level_and_guardrails():
    from tutor.topics import get_topic

    prompt = services.tutor_system_prompt(get_topic("strangers"), "advanced", "Lena")
    assert "advanced" in prompt and "Lena" in prompt and "Stay in that role" in prompt


@pytest.fixture
def fake_hints(monkeypatch):
    calls = {}

    def fake(system, user, schema, **kwargs):
        calls["user"] = user
        return services.Hints(
            suggestions=[
                services.HintSuggestion(text="I love Inception.", note="simple"),
                services.HintSuggestion(text="Inception, because the story is clever.", note=""),
                services.HintSuggestion(text="Inception! What about you?", note="ask back"),
            ]
        )

    monkeypatch.setattr(services.llm, "structured", fake)
    return calls


def test_hints_before_conversation_use_opener(auth_api, fake_hints):
    res = auth_api.post("/api/hints/", {"topic": "movies"}, format="json")
    assert res.status_code == 200
    assert len(res.json()["suggestions"]) == 3
    assert "What's your favourite film?" in fake_hints["user"]


def test_hints_use_conversation_history(auth_api, user, fake_hints):
    conv = Conversation.objects.create(user=user, topic="movies")
    Message.objects.create(conversation=conv, role="assistant", content="Seen any good films?")
    Message.objects.create(conversation=conv, role="user", content="Yes, Dune.")
    Message.objects.create(conversation=conv, role="assistant", content="Did you read the book?")
    res = auth_api.post(
        "/api/hints/", {"topic": "movies", "conversation_id": str(conv.id)}, format="json"
    )
    assert res.status_code == 200
    assert fake_hints["user"].strip().endswith("Tutor: Did you read the book?")
    assert "Learner: Yes, Dune." in fake_hints["user"]


def test_hints_cannot_read_other_users_conversation(auth_api, other_user, fake_hints):
    conv = Conversation.objects.create(user=other_user, topic="movies")
    res = auth_api.post(
        "/api/hints/", {"topic": "movies", "conversation_id": str(conv.id)}, format="json"
    )
    assert res.status_code == 404
    assert "user" not in fake_hints

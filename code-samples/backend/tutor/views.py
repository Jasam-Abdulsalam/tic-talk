"""Conversation API.

Regular CRUD uses DRF. Sending a message is a native async Django view so the tutor's reply
can be streamed token-by-token as Server-Sent Events (SSE) while the grammar check runs in
parallel.

SSE events (in order): `delta` (many) -> `correction` (whenever ready) -> `done`.
On failure: `error` {code, message}.
"""

from __future__ import annotations

import asyncio
import json
import logging

from asgiref.sync import sync_to_async
from django.db.models import Count, OuterRef, Q, Subquery
from django.http import JsonResponse, StreamingHttpResponse
from django.utils import timezone
from django.views.decorators.http import require_POST
from rest_framework import mixins, serializers, status, viewsets
from rest_framework.decorators import api_view
from rest_framework.response import Response
from rest_framework.views import APIView

from core.llm import LLMError
from core.throttles import AI_THROTTLES

from . import services
from .models import Conversation, Correction, Message
from .serializers import (
    ConversationDetailSerializer,
    ConversationListSerializer,
    CreateConversationSerializer,
    SendMessageSerializer,
)
from .topics import TOPICS, get_topic

logger = logging.getLogger(__name__)

CORRECTION_TIMEOUT_SECONDS = 20


@api_view(["GET"])
def topic_list(request):
    return Response([t.public() for t in TOPICS])


class ConversationViewSet(
    mixins.ListModelMixin,
    mixins.RetrieveModelMixin,
    mixins.DestroyModelMixin,
    viewsets.GenericViewSet,
):
    def get_queryset(self):
        qs = Conversation.objects.filter(user=self.request.user)
        if self.action == "retrieve":
            return qs.prefetch_related("messages__correction")
        first_user_msg = Message.objects.filter(
            conversation=OuterRef("pk"), role=Message.Role.USER
        ).order_by("created_at")
        qs = qs.annotate(
            preview=Subquery(first_user_msg.values("content")[:1]),
            message_count=Count("messages", distinct=True),
            mistakes=Count(
                "messages__correction",
                filter=Q(messages__correction__has_errors=True),
                distinct=True,
            ),
        )
        topic = self.request.query_params.get("topic")
        return qs.filter(topic=topic) if topic else qs

    def get_serializer_class(self):
        return (
            ConversationDetailSerializer
            if self.action == "retrieve"
            else ConversationListSerializer
        )

    def create(self, request):
        data = CreateConversationSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        topic = get_topic(data.validated_data["topic"])
        conversation = Conversation.objects.create(user=request.user, topic=topic.id)
        Message.objects.create(
            conversation=conversation, role=Message.Role.ASSISTANT, content=topic.opener
        )
        conversation = self.get_queryset().get(pk=conversation.pk)
        return Response(
            ConversationDetailSerializer(conversation).data, status=status.HTTP_201_CREATED
        )


class HintRequestSerializer(serializers.Serializer):
    topic = serializers.ChoiceField(choices=[t.id for t in TOPICS])
    conversation_id = serializers.UUIDField(required=False, allow_null=True)


class HintView(APIView):
    """POST {topic, conversation_id?} -> {"suggestions": [{text, note}]}.

    Works before the conversation exists (suggests replies to the topic's opener).
    """

    throttle_classes = AI_THROTTLES
    HISTORY = 6

    def post(self, request):
        data = HintRequestSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        topic = get_topic(data.validated_data["topic"])
        conversation_id = data.validated_data.get("conversation_id")
        recent: list[tuple[str, str]] = [("assistant", topic.opener)]
        if conversation_id:
            conversation = Conversation.objects.filter(
                id=conversation_id, user=request.user
            ).first()
            if conversation is None:
                return Response(
                    {"error": {"code": "not_found", "message": "Conversation not found."}},
                    status=status.HTTP_404_NOT_FOUND,
                )
            messages = conversation.messages.order_by("-created_at", "-id")[: self.HISTORY]
            recent = [(m.role, m.content) for m in reversed(messages)] or recent
        hints = services.suggest_replies(topic, request.user.level, recent)
        return Response(hints.model_dump())


# --------------------------------------------------------------------------- streaming


def _sse(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(data)}\n\n"


def _error(code: str, message: str, status_code: int) -> JsonResponse:
    return JsonResponse({"error": {"code": code, "message": message}}, status=status_code)


def _throttled(request) -> bool:
    for throttle_cls in AI_THROTTLES:
        if not throttle_cls().allow_request(request, None):
            return True
    return False


@require_POST
async def send_message(request, conversation_id):
    user = await request.auser()
    if not user.is_authenticated:
        return _error("not_authenticated", "Please log in.", 401)
    request.user = user  # DRF throttles read request.user

    if await sync_to_async(_throttled)(request):
        return _error(
            "throttled", "You're going a bit fast. Please wait a moment and try again.", 429
        )

    try:
        payload = json.loads(request.body or b"{}")
    except json.JSONDecodeError:
        return _error("invalid", "Invalid JSON body.", 400)
    data = SendMessageSerializer(data=payload)
    if not await sync_to_async(data.is_valid)():
        return _error("invalid", "Message must be 1-1000 characters.", 400)
    text: str = data.validated_data["text"]

    conversation = await Conversation.objects.filter(id=conversation_id, user=user).afirst()
    if conversation is None:
        return _error("not_found", "Conversation not found.", 404)
    topic = get_topic(conversation.topic)

    recent = [
        (m.role, m.content)
        async for m in conversation.messages.order_by("-created_at", "-id")[
            : services.HISTORY_TURNS
        ]
    ][::-1]
    user_message = await Message.objects.acreate(
        conversation=conversation, role=Message.Role.USER, content=text
    )
    prompt = services.build_history(
        services.tutor_system_prompt(topic, user.level, user.name), recent, text
    )

    async def save_correction(check: services.GrammarCheck) -> dict:
        correction = await Correction.objects.acreate(
            message=user_message,
            has_errors=check.has_errors,
            corrected=check.corrected,
            issues=[issue.model_dump() for issue in check.issues],
            tip=check.tip[:300],
        )
        return correction.as_dict()

    async def events():
        grammar_task = asyncio.create_task(services.check_grammar(text, user.level))
        correction_sent = False
        reply_parts: list[str] = []

        async def correction_event() -> str | None:
            try:
                check = await asyncio.wait_for(grammar_task, CORRECTION_TIMEOUT_SECONDS)
            except (LLMError, TimeoutError):
                logger.warning("Grammar check unavailable for message %s", user_message.id)
                return None
            data = await save_correction(check)
            return _sse("correction", {"message_id": user_message.id, **data})

        yield _sse("user_message", {"id": user_message.id})
        try:
            async for delta in services.stream_reply(prompt):
                reply_parts.append(delta)
                yield _sse("delta", {"text": delta})
                if not correction_sent and grammar_task.done():
                    event = await correction_event()
                    correction_sent = True
                    if event:
                        yield event
        except LLMError:
            grammar_task.cancel()
            await user_message.adelete()  # so a retry doesn't duplicate the message
            yield _sse(
                "error",
                {
                    "code": "ai_unavailable",
                    "message": "The tutor couldn't reply right now. Please try again.",
                },
            )
            return
        except asyncio.CancelledError:  # client disconnected
            grammar_task.cancel()
            raise

        reply = "".join(reply_parts).strip()
        assistant = await Message.objects.acreate(
            conversation=conversation, role=Message.Role.ASSISTANT, content=reply
        )
        await Conversation.objects.filter(pk=conversation.pk).aupdate(updated_at=timezone.now())

        if not correction_sent:
            event = await correction_event()
            if event:
                yield event
        yield _sse("done", {"id": assistant.id, "content": reply})

    response = StreamingHttpResponse(events(), content_type="text/event-stream")
    response["Cache-Control"] = "no-cache"
    response["X-Accel-Buffering"] = "no"  # disable proxy buffering (nginx/Render)
    return response

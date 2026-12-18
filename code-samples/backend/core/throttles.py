from rest_framework.throttling import UserRateThrottle


class AIBurstThrottle(UserRateThrottle):
    """Per-user limit on AI calls (protects API cost)."""

    scope = "ai"


class AIDailyThrottle(UserRateThrottle):
    scope = "ai_daily"


AI_THROTTLES = [AIBurstThrottle, AIDailyThrottle]


class TTSThrottle(UserRateThrottle):
    """TTS is requested per sentence, so it gets its own, higher limit."""

    scope = "tts"

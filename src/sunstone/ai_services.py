"""Which cloud services count as AI: the one list every Sunstone report uses.

FOCUS has a ServiceCategory "AI and Machine Learning", but providers do not use it
consistently, so the category alone misses real AI spend:

- AWS files Amazon Bedrock under ServiceCategory "Other" (seen in the November 2026 export).
- Google Cloud's FOCUS export leaves ServiceCategory empty on every row.

So a charge counts as AI when its ServiceCategory is "AI and Machine Learning", or when its
ServiceName contains one of AI_SERVICE_NAME_PARTS. Matching part of the name also catches
Anthropic models on Bedrock, which AWS can bill through AWS Marketplace under names such as
"Claude 3 Haiku (Amazon Bedrock Edition)". To count another service as AI, add a name part here.
"""

from __future__ import annotations

AI_SERVICE_CATEGORY = "AI and Machine Learning"  # the FOCUS ServiceCategory for AI services
AI_SERVICE_NAME_PARTS = (
    "Amazon Bedrock",  # AWS's managed foundation models, such as Claude and Kimi
    "Vertex AI",  # Google Cloud's managed AI platform, including Gemini
)


def is_ai_service(service_category: str | None, service_name: str | None) -> bool:
    """Whether a charge is for an AI service, by its FOCUS ServiceCategory and ServiceName."""
    if service_category == AI_SERVICE_CATEGORY:
        return True
    return any(part in (service_name or "") for part in AI_SERVICE_NAME_PARTS)

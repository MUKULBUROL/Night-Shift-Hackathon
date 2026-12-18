"""Factory selecting configured LLMGateway provider cleanly."""

from __future__ import annotations

from packages.agent_orchestrator.gemini_gateway import GeminiLLMGateway
from packages.agent_orchestrator.mock_llm import MockLLMGateway
from packages.domain.config import Settings
from packages.domain.errors import ValidationDomainError
from packages.domain.interfaces import LLMGateway


def create_llm_gateway(settings: Settings) -> LLMGateway:
    """Instantiate configured LLMGateway implementation without SDK coupling."""
    provider = settings.llm_provider.strip().lower()
    if provider == "mock":
        return MockLLMGateway()
    if provider == "gemini":
        return GeminiLLMGateway(settings)
    raise ValidationDomainError(
        f"Unsupported LLM provider '{settings.llm_provider}'.",
        details={"llm_provider": settings.llm_provider},
    )

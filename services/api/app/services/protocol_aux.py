"""Resolve fast auxiliary LLM credentials for internal protocol retrieval steps."""

from app.config import settings

AUX_LLM_TIMEOUT = 15.0


def resolve_aux_llm(
    *,
    model: str | None = None,
    api_base_url: str | None = None,
    api_key: str | None = None,
) -> dict[str, str | None]:
    """Prefer fast DashScope/aux model over slow OpenClaw gateway for internal rewrite/router/judge."""
    aux_key = (
        settings.protocol_aux_api_key.get_secret_value().strip()
        or settings.dashscope_api_key.get_secret_value().strip()
    )
    aux_base = (settings.protocol_aux_base_url or "").strip()
    aux_model = (settings.protocol_aux_model or "").strip()
    if aux_key and aux_base and aux_model:
        return {"model": aux_model, "api_base_url": aux_base, "api_key": aux_key}
    return {"model": model, "api_base_url": api_base_url, "api_key": api_key}

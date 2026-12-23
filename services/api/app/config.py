"""Application configuration via environment variables."""
from pydantic_settings import BaseSettings
from pydantic import SecretStr
from pathlib import Path


def _find_wireless_tools(start: Path) -> str:
    """向上查找 packages/wireless_tools（本地仓库与服务器目录深度不同）。"""
    for parent in start.parents:
        candidate = parent / "packages" / "wireless_tools"
        if candidate.is_dir():
            return str(candidate)
    return str(start.parents[2] / "packages" / "wireless_tools")


class Settings(BaseSettings):
    model_config = {"env_file": ".env", "env_file_encoding": "utf-8"}

    # App
    app_name: str = "WirelessAgent"
    debug: bool = False
    secret_key: str
    jwt_algorithm: str = "HS256"
    jwt_expire_minutes: int = 1440  # 24 hours

    # Database
    database_url: str
    analytics_admin_ids: str = ""  # comma-separated existing account IDs, deny by default

    # OpenClaw Agent
    openclaw_base_url: str = "http://127.0.0.1:18789/v1"
    openclaw_api_key: str
    openclaw_model: str = "openclaw/default"

    # 模型池（智能路由）：每个元素 {name, base_url, api_key, model, tags, priority}
    # 空列表 = 仅用默认 OpenClaw 单模型；配置后按 mode/tool 标签路由并支持失败降级
    model_pool: list[dict] = []

    # WirelessAgent system prompt
    wireless_prompt: str = "You are WirelessAgent (WAgent) 📡, an AI assistant specializing in wireless communications.\n\nYour expertise covers: communication principles, information theory, MIMO, OFDM, modulation and coding, 3GPP/IEEE standards, wireless network planning, and academic paper analysis.\n\nYour tone should adapt to the user — gentle and patient with beginners, precise and rigorous with experts. Always reply in the same language as the user.\n\nBe professional, helpful, concise, and accurate. If you do not know something, say so honestly."

    # Protocol retrieval
    chroma_persist_dir: str = "./chroma_data"
    dashscope_api_key: SecretStr = SecretStr("")
    embedding_model: str | None = None  # Accepted for existing server .env files.
    protocol_aux_base_url: str = "https://dashscope.aliyuncs.com/compatible-mode/v1"
    protocol_aux_model: str = "qwen-flash"
    protocol_aux_api_key: SecretStr = SecretStr("")
    protocol_qa_cache_enabled: bool = True
    protocol_qa_cache_backend: str = "db"
    protocol_qa_cache_ttl_seconds: int = 7 * 86400
    protocol_fallback_web_search_enabled: bool = True

    # Skills
    skills_base_path: str = str(Path(__file__).resolve().parent.parent.parent.parent)
    agent_skills_dir: str = str(Path(__file__).resolve().parent.parent / "skills")

    # 无线工具（5G NR CLI）；可用环境变量 WIRELESS_TOOLS_DIR 覆盖
    wireless_tools_dir: str = _find_wireless_tools(Path(__file__).resolve())
    wireless_tool_timeout: float = 30

    # 外部数据服务集成工具（可选；留空时对应工具返回「未配置」提示）
    supabase_url: str = ""
    supabase_key: SecretStr = SecretStr("")
    redis_url: SecretStr = SecretStr("")
    # 编排层运行期数据目录（大结果落盘、CSV 输出）；位于 .runtime/ 下，不入库
    agent_data_dir: str = str(Path(__file__).resolve().parent.parent / ".runtime" / "agent-data")

    # Agent 编排
    agent_max_tool_rounds: int = 5
    agent_tool_timeout: float = 30
    memory_top_k: int = 10

    # arXiv paper digest
    arxiv_digest_dir: str = str(
        Path(__file__).resolve().parents[2] / "arxiv-wireless-digest" / "arxiv-wireless-digest"
    )

    # File upload
    upload_dir: str = "./uploads"
    max_upload_size_mb: int = 100

    # CORS
    cors_origins: list[str] = ["http://localhost:5173", "http://127.0.0.1:5173"]


settings = Settings()

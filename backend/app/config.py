from typing import List
from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    """Application settings"""

    # Application
    APP_NAME: str = "DD2430 DSC Analyzer"
    APP_DESCRIPTION: str = (
        "Professional backend for DSC thermal analysis with agentic system"
    )
    APP_VERSION: str = "0.1.0"

    # Server
    HOST: str = "0.0.0.0"
    PORT: int = 8000
    DEBUG: bool = False

    # CORS
    CORS_ORIGINS: List[str] = [
        "http://localhost:5173",
        "http://localhost:3000",
        "http://127.0.0.1:5173",
        "http://127.0.0.1:3000",
    ]
    CORS_ALLOW_CREDENTIALS: bool = True
    CORS_ALLOW_METHODS: List[str] = ["*"]
    CORS_ALLOW_HEADERS: List[str] = ["*"]

    # Security
    ALLOWED_HOSTS: List[str] = ["localhost", "127.0.0.1"]

    # File Upload
    MAX_UPLOAD_SIZE: int = 10 * 1024 * 1024  # 10MB
    ALLOWED_FILE_EXTENSIONS: List[str] = [".csv", ".txt", ".xls", ".xlsx"]

    # LLM provider. Any LangChain `init_chat_model` provider works, e.g.
    # google_genai, openai, anthropic, ollama, azure_openai, bedrock_converse.
    # Providers need their package installed (langchain-<provider>).
    LLM_PROVIDER: str = "google_genai"
    # Chat agent and header metadata extraction.
    DEFAULT_MODEL: str = "gemini-2.5-flash"
    # Glass transition detection; must accept image input.
    VISION_MODEL: str = "gemini-2.5-pro"
    # Models offered in the UI. Empty: ask Google for its list, or offer only
    # DEFAULT_MODEL for other providers.
    LLM_MODELS: List[str] = []
    # For non-Google providers, e.g. http://localhost:11434 for a local Ollama or the
    # /v1 URL of an OpenAI-compatible server.
    LLM_BASE_URL: str = ""
    LLM_API_KEY: str = ""

    # GCP (only used when LLM_PROVIDER is google_genai or google_vertexai)
    GCP_PROJECT_ID: str = ""
    # Publisher Gemini models are available through the global endpoint.
    GCP_LOCATION: str = "global"

    class Config:
        env_file = ".env"
        case_sensitive = True
        extra = "ignore"


settings = Settings()

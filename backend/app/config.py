import os
from typing import List
from pydantic_settings import BaseSettings, SettingsConfigDict

class Settings(BaseSettings):
    PROJECT_NAME: str = "MediKiosk API"
    VERSION: str = "1.0.0"
    API_V1_STR: str = "/api/v1"
    
    # Environment & CORS
    ENVIRONMENT: str = os.getenv("ENVIRONMENT", "development")
    ALLOWED_ORIGINS: List[str] = [
        "http://localhost:5173",  # React Vite dev server
        "http://localhost:3000",
        "http://127.0.0.1:5173",
    ]
    
    # Security
    JWT_SECRET_KEY: str = os.getenv("JWT_SECRET_KEY", "medikiosk_super_secret_jwt_key_2026_change_in_production")
    ALGORITHM: str = "HS256"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 60 * 24  # 1 day
    
    # Supabase Settings
    SUPABASE_URL: str = os.getenv("SUPABASE_URL", "https://your-project.supabase.co")
    SUPABASE_ANON_KEY: str = os.getenv("SUPABASE_ANON_KEY", "your-anon-key")
    SUPABASE_SERVICE_ROLE_KEY: str = os.getenv("SUPABASE_SERVICE_ROLE_KEY", "your-service-role-key")
    SUPABASE_JWT_SECRET: str = os.getenv("SUPABASE_JWT_SECRET", "your-supabase-jwt-secret")
    
    # FreeLLMAPI is the single LLM gateway for interview and OCR.
    FREELLMAPI_BASE_URL: str = os.getenv("FREELLMAPI_BASE_URL", "http://127.0.0.1:31415")
    FREELLMAPI_API_KEY: str = os.getenv("FREELLMAPI_API_KEY", "")
    FREELLMAPI_INTERVIEW_MODEL: str = os.getenv("FREELLMAPI_INTERVIEW_MODEL", "auto:interview-json")
    FREELLMAPI_OCR_MODEL: str = os.getenv("FREELLMAPI_OCR_MODEL", "auto:vision")
    FREELLMAPI_TIMEOUT_SECONDS: float = float(os.getenv("FREELLMAPI_TIMEOUT_SECONDS", "60"))
    DIALOGUE_MAX_TOKENS: int = 4096
    DIALOGUE_TIMEOUT_SECONDS: float = 30.0
    RAG_TIMEOUT_SECONDS: float = 5.0
    # Enable only for development using consented/test patient data.
    DIALOGUE_LOG_CONTENT: bool = False
    DIALOGUE_LOG_FORMAT: str = "pretty"
    # Document Storage Settings
    STORAGE_BUCKET_DOCUMENTS: str = os.getenv("STORAGE_BUCKET_DOCUMENTS", "patient-medical-records")
    STORE_RAW_ORIGINAL: bool = os.getenv("STORE_RAW_ORIGINAL", "true").lower() in ("true", "1", "yes")

    # Sarvam AI STT & ASR Safety Settings
    SARVAM_API_KEY: str = os.getenv("SARVAM_API_KEY", "")
    SARVAM_STT_MODEL: str = os.getenv("SARVAM_STT_MODEL", "saaras:v3")
    ASR_CONFIDENCE_THRESHOLD: float = float(os.getenv("ASR_CONFIDENCE_THRESHOLD", "0.65"))


    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore"
    )

settings = Settings()

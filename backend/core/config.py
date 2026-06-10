import os
from pydantic_settings import BaseSettings
from functools import lru_cache


class Settings(BaseSettings):
    # Qwen Cloud
    qwen_api_key: str = ""
    qwen_base_url: str = "https://dashscope-intl.aliyuncs.com/compatible-mode/v1"
    qwen_model: str = "qwen-max"

    # Alibaba Cloud
    alibaba_access_key_id: str = ""
    alibaba_access_key_secret: str = ""
    alibaba_region: str = "cn-hangzhou"

    # Database
    database_url: str = "postgresql+asyncpg://postgres:postgres@localhost:5432/cloud_autopilot"

    # App
    app_env: str = "development"
    secret_key: str = "change_this_in_production"
    frontend_url: str = "http://localhost:3000"

    # Polling intervals (seconds)
    monitor_poll_interval: int = 30
    cost_check_interval: int = 3600
    security_check_interval: int = 1800

    class Config:
        env_file = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".env")
        extra = "ignore"


@lru_cache()
def get_settings() -> Settings:
    return Settings()


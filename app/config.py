from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    app_name: str = "Sales Intel Agent"
    debug: bool = False
    base_url: str = ""
    upload_dir: str = "uploads"
    max_file_size_mb: int = 5
    max_file_upload_count: int = 1
    file_url_expiry_seconds: int = 3600

    default_model: str = "gpt-5 mini"
    supported_models: list[dict] = [
        {
            "modelName": "gpt-5 mini",
            "modes": ["quick_search"],
            "defaultMode": "quick_search",
        }
    ]

    datarobot_api_token: str = ""
    chat_api_url: str = ""
    aws_access_key_id: str = ""
    aws_secret_access_key: str = ""
    region_name: str = ""

    class Config:
        env_file = ".env"


settings = Settings()

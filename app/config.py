from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    app_name: str = "Sales Intel Agent"
    debug: bool = False
    base_url: str = ""

    upload_dir: str = "uploads"
    max_file_size_mb: int = 5
    max_file_upload_count: int = 1
    file_url_expiry_seconds: int = 3600

    default_model: str = "gpt-5"
    supported_models: list[dict] = [
        {
            "modelName": "gpt-5",
            "modes": ["quick_search"],
            "defaultMode": "quick_search",
        }
    ]

    datarobot_api_token: str = "NmExOTA5M2FkMjBiMzg3NTBmNWQzZTkwOmhCdnFFb1NxVFFEbmMzTW5yMHpmUDFrRHRoQm82aUR0WXM0ZVlTbGlIMXc9"
    chat_api_url: str = "https://app.datarobot.com/api/v2/deployments/6a191e31960fa11f0555c14c/"

    class Config:
        env_file = ".env"


settings = Settings()

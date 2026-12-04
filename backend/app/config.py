"""Load .env once into a typed object so no other file interacts with os.environ"""

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Runtime settings loaded from environment variables and ``.env``."""

    database_url: str
    app_public_url: str
    session_secret: str
    cookie_secure: bool = False
    
    model_config = SettingsConfigDict(
        env_file=("../.env", ".env"),
        env_file_encoding="utf-8",
        extra="ignore"
    )

settings = Settings() # type: ignore
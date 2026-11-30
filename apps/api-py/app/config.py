import os

from dotenv import load_dotenv

load_dotenv()


class Settings:
    def __init__(self) -> None:
        self.port = int(os.getenv("PORT", "4000"))
        self.mongodb_uri = os.getenv("MONGODB_URI", "mongodb://127.0.0.1:27017/trao-interview-kit")
        self.jwt_secret = os.getenv("JWT_SECRET", "dev-only-secret-change-me")
        self.cors_origin = os.getenv("CORS_ORIGIN", "http://localhost:3000")
        self.app_env = os.getenv("APP_ENV") or os.getenv("NODE_ENV") or "development"

    @property
    def is_prod(self) -> bool:
        return self.app_env == "production"


settings = Settings()

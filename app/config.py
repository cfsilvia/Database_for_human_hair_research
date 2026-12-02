from pydantic_settings import BaseSettings, SettingsConfigDict

class Settings(BaseSettings):
    database_url: str
    login_username: str = ""
    login_password_hash: str = ""
    smartsurvey_mailbox: str = ""
    smartsurvey_api_token: str = ""
    smartsurvey_api_secret: str = ""
    
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
    )


settings = Settings()

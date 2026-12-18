from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")
    tavily_api_key: str

    database_url: str
    run_worker_in_api: bool = True


settings = Settings()

from zoneinfo import ZoneInfo

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

NAMES = {
    "hh": "HeadHunter",
    "telegram": "Telegram",
    "habr": "Хабр Карьера",
    "superjob": "SuperJob",
    "rabota": "Работа.ру",
    "rss": "RSS",
}


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", env_ignore_empty=True)
    bot_token: str = ""
    admin_ids: str = ""
    telegram_api_id: int = 0
    telegram_api_hash: str = ""
    telegram_session: str = "data/telegram"
    hh_access_token: str = ""
    hh_user_agent: str = ""
    hh_mail_owner_id: int = 0
    hh_imap_host: str = ""
    hh_imap_user: str = ""
    hh_imap_password: str = ""
    hh_imap_folder: str = "HH"
    superjob_api_key: str = ""
    habr_feed: str = ""
    rabota_url: str = ""
    rabota_auth: str = ""
    rabota_items: str = "items"
    rabota_fields: dict[str, str] = {}
    rss_urls: str = ""
    database_url: str = "sqlite+aiosqlite:///data/vacancies.db"
    check_interval_seconds: int = Field(300, ge=30)
    enable_telegram_monitoring: bool = True
    telegram_only: bool = False
    enable_hh: bool = True
    hh_html: bool = False
    enable_habr: bool = False
    enable_superjob: bool = False
    enable_rabota: bool = False
    enable_rss: bool = False
    timezone: str = "Europe/Moscow"
    log_level: str = "INFO"
    max_pages: int = Field(3, ge=1, le=20)
    request_gap: float = Field(1.1, ge=0.25)

    @field_validator("timezone")
    @classmethod
    def valid_zone(cls, v: str) -> str:
        try:
            ZoneInfo(v)
        except KeyError:
            raise ValueError("TIMEZONE") from None
        return v

    @property
    def admins(self) -> set[int]:
        return {int(i.strip()) for i in self.admin_ids.split(",") if i.strip()}

    def available(self) -> dict[str, bool]:
        if self.telegram_only:
            return {
                key: bool(
                    key == "telegram"
                    and self.enable_telegram_monitoring
                    and self.telegram_api_id
                    and self.telegram_api_hash
                )
                for key in NAMES
            }
        return {
            "hh": bool(
                self.enable_hh
                and (
                    self.hh_html
                    or (self.hh_user_agent and self.hh_access_token)
                    or (
                        not self.hh_access_token
                        and self.hh_mail_owner_id > 0
                        and self.hh_imap_host
                        and self.hh_imap_user
                        and self.hh_imap_password
                        and self.hh_imap_folder
                    )
                )
            ),
            "superjob": bool(self.enable_superjob and self.superjob_api_key),
            "habr": self.enable_habr and self.habr_feed.startswith("https://"),
            "rabota": self.enable_rabota and self.rabota_url.startswith("https://"),
            "rss": bool(self.enable_rss and self.rss_urls),
            "telegram": bool(
                self.enable_telegram_monitoring and self.telegram_api_id and self.telegram_api_hash
            ),
        }

"""Settings: environment variables prefixed with ``EP_``, over the settings file named by
``EP_CONFIG`` (TOML, same names without the prefix), over the defaults.

The repositories (``ep.repositories``) are a table per repository in the file::

    [repositories.library]
    path = "/library"
    managed = true

    [repositories.music]
    path = "/watch/Library"
    watched = true

or JSON in ``EP_REPOSITORIES`` (``{"library": {"path": "/library", "managed": true}}``),
which is merged with the file's repositories by name.
"""

import os
from functools import lru_cache
from pathlib import Path

from pydantic import Field, model_validator
from pydantic_settings import (
    BaseSettings,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
    TomlConfigSettingsSource,
)

from ep.repositories import Repository, check_repositories


def _default_repositories() -> dict[str, Repository]:
    return {"library": Repository(path=Path("/library"), managed=True)}


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="EP_")

    database_url: str = "postgresql+psycopg://ep:ep@localhost:5432/ep"
    # Where EP's files are: name -> repository (``ep.repositories``). Exactly one is
    # managed (read-write: downloads, covers); the others are only read.
    repositories: dict[str, Repository] = Field(default_factory=_default_repositories)
    # Run the import worker and the watcher (``ep.jobs.worker``) inside the API process:
    # the standard setup (compose sets it), with only one such process. When off, run
    # ``python -m ep.jobs.worker`` next to the API.
    run_worker: bool = False
    # Watcher (``ep.jobs.watcher``): whether to poll the watched repositories instead of
    # taking file system events (for mounts that drop them: Docker bind mounts on macOS),
    # seconds between polls, quiet time before a changed folder is imported, and seconds
    # between full rescans.
    watch_polling: bool = False
    watch_poll_seconds: float = 30.0
    watch_settle_seconds: float = 60.0
    watch_rescan_seconds: float = 900.0
    # Extra yt-dlp arguments (``ep.metadata.ytdlp``), for every call (metadata and
    # downloads): e.g. ``["--cookies", "/cookies/youtube.txt"]`` for YouTube's bot check.
    # A JSON list in ``EP_YTDLP_ARGS``.
    ytdlp_args: list[str] = Field(default_factory=list)
    # Send Bandcamp and YouTube requests (pages, yt-dlp, covers) through a connected EP
    # client's internet connection (``ep.relay``); their jobs are waiting for proxy until
    # one connects. Needs the worker in the API process (``run_worker``): the relay
    # lives there.
    relay: bool = False
    # AcoustID (``ep.metadata.acoustid``): the application's API key, to identify radio
    # entries also by a fingerprint of their slice, and YouTube videos and folder albums
    # that text and tags leave open by theirs (``ep.importers.fingerprints``); None
    # turns it off. The user's API key is sent with lookups when set (AcoustID announces
    # it as required from 2027).
    acoustid_api_key: str | None = None
    acoustid_user_key: str | None = None
    # Discogs (``ep.metadata.discogs``): a personal access token, to ask how many users
    # have each release of a release group in their collection (``ep.metadata.popularity``);
    # None turns it off (Discogs answers nothing without one).
    discogs_token: str | None = None
    # HTTP Basic authentication (``ep.auth``): on when both are set, for the API, the
    # relay and the Subsonic API (``/health`` stays open). Clients put them in the
    # server URL (``https://user:password@host``).
    auth_username: str | None = None
    auth_password: str | None = None
    # Sharing (``ep.api.share``): the address the server is reached at from outside
    # (``https://ep.example.org``), which share links start with. Unset: no share links.
    public_url: str | None = None
    # The share page's files (the static build of ``server/share``): served at
    # ``/share``. In the image they are at ``/app/share/out``.
    share_dir: Path = Path(__file__).resolve().parent.parent / "share" / "out"

    @model_validator(mode="after")
    def _check_repositories(self) -> Settings:
        check_repositories(self.repositories)
        return self

    @model_validator(mode="after")
    def _check_auth(self) -> Settings:
        if (self.auth_username is None) != (self.auth_password is None):
            raise ValueError("set both EP_AUTH_USERNAME and EP_AUTH_PASSWORD, or neither")
        if self.auth_username is not None and (":" in self.auth_username or not self.auth_password):
            raise ValueError("EP_AUTH_USERNAME must not contain ':', EP_AUTH_PASSWORD not be empty")
        return self

    @model_validator(mode="after")
    def _check_public_url(self) -> Settings:
        if self.public_url is not None:
            if not self.public_url.startswith(("http://", "https://")):
                raise ValueError("EP_PUBLIC_URL must be an http:// or https:// address")
            self.public_url = self.public_url.rstrip("/")
        return self

    @property
    def auth_enabled(self) -> bool:
        return self.auth_username is not None

    @property
    def library_dir(self) -> Path:
        """The managed repository's directory."""
        return next(r.path for r in self.repositories.values() if r.managed)

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        sources = [init_settings, env_settings]
        if config := os.environ.get("EP_CONFIG"):
            if not Path(config).is_file():
                raise FileNotFoundError(f"EP_CONFIG: no such file: {config}")
            sources.append(TomlConfigSettingsSource(settings_cls, toml_file=config))
        return tuple(sources)


@lru_cache
def get_settings() -> Settings:
    return Settings()

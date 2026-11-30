from pathlib import Path, PurePosixPath

import pytest
from pydantic import ValidationError

from ep.repositories import (
    InvalidUri,
    NotInRepository,
    Repository,
    confined_path,
    local_path,
    make_uri,
    parse_uri,
    uri_of,
)
from ep.settings import Settings


def test_uris_round_trip() -> None:
    for relative in ("Björk/Homogenic/01 Hunter.flac", "a b/50% #1?.mp3", "x/ä̈", "."):
        uri = make_uri("music", relative)
        assert parse_uri(uri) == ("music", PurePosixPath(relative))
    assert make_uri("music", "a b/50% #1?.mp3") == "ep://music/a%20b/50%25%20%231%3F.mp3"
    assert make_uri("music") == "ep://music/"
    # A directory's URI and "/" is a prefix of its files' URIs.
    assert make_uri("music", "a b/c.flac").startswith(make_uri("music", "a b") + "/")
    for bad in (
        "ep://music",
        "ep://Music/a",
        "ep://music/a/../b",
        "ep://music/a//b",
        "ep://music/a/",
        "ep://music/a%2Fb",
        "ep://music/a b",
        "ep://music/a?b",
        "file:///music/a",
        "/music/a",
    ):
        with pytest.raises(InvalidUri):
            parse_uri(bad)
    with pytest.raises(InvalidUri):
        make_uri("music", "../a")


def test_paths_and_uris(tmp_path: Path) -> None:
    library, music = tmp_path / "library", tmp_path / "music"
    library.mkdir()
    music.mkdir()
    (music / "link").symlink_to(tmp_path)
    settings = Settings(
        repositories={
            "library": Repository(path=library, managed=True),
            "music": Repository(path=music),
        }
    )
    assert settings.library_dir == library
    assert uri_of(music / "A" / "b.flac", settings) == "ep://music/A/b.flac"
    assert local_path("ep://music/A/b.flac", settings) == music / "A" / "b.flac"
    with pytest.raises(NotInRepository):
        uri_of(tmp_path / "elsewhere.flac", settings)
    with pytest.raises(NotInRepository):
        local_path("ep://gone/b.flac", settings)
    with pytest.raises(NotInRepository):  # out of the repository through a symlink
        confined_path("ep://music/link/library", settings)


def test_settings_check_the_repositories(tmp_path: Path) -> None:
    def settings(**repositories: dict) -> Settings:
        return Settings(repositories=repositories)

    library = {"path": str(tmp_path / "library"), "managed": True}
    assert settings(library=library).repositories["library"].managed
    for bad in (
        {},  # none managed
        {"library": library, "other": {**library, "path": str(tmp_path / "x")}},  # two
        {"library": library, "nested": {"path": str(tmp_path / "library" / "x")}},
        {"Library": library},
        {"library": {**library, "path": "relative"}},
        {"library": {**library, "unknown": 1}},
    ):
        with pytest.raises(ValidationError):
            settings(**bad)


def test_settings_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    config = tmp_path / "ep.toml"
    config.write_text(
        "[repositories.library]\n"
        f'path = "{tmp_path / "library"}"\n'
        "managed = true\n\n"
        "[repositories.music]\n"
        f'path = "{tmp_path / "music"}"\n'
        "watched = true\n"
    )
    monkeypatch.setenv("EP_CONFIG", str(config))
    monkeypatch.setenv("EP_WATCH_POLL_SECONDS", "5")
    settings = Settings()
    assert settings.repositories["music"] == Repository(path=tmp_path / "music", watched=True)
    assert settings.watch_poll_seconds == 5  # the environment over the file
    # The environment's repositories are merged with the file's, by name.
    monkeypatch.setenv("EP_REPOSITORIES", f'{{"x": {{"path": "{tmp_path / "x"}"}}}}')
    assert sorted(Settings().repositories) == ["library", "music", "x"]

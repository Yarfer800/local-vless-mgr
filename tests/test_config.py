from __future__ import annotations

import importlib

import pytest

from local_vless_mgr import config as config_module
from local_vless_mgr import config_lite, config_pydantic
from local_vless_mgr.config_common import DEFAULT_SOURCE, parse_sources


@pytest.fixture
def clean_env(monkeypatch):
    """Remove settings-related environment variables for hermetic defaults."""
    for name in config_lite.SPEC:
        monkeypatch.delenv(name.upper(), raising=False)
    monkeypatch.delenv("VLESS_MGR_CONFIG", raising=False)


def test_pydantic_is_used_when_available():
    assert config_module.Settings is config_pydantic.Settings


def test_lite_exposes_the_same_fields_as_pydantic():
    assert set(config_lite.SPEC) == set(config_pydantic.Settings.model_fields)


def test_lite_defaults_match_pydantic(clean_env):
    lite = config_lite.Settings(_env_file=None)
    for name, field in config_pydantic.Settings.model_fields.items():
        assert getattr(lite, name) == field.default, f"default mismatch for {name}"


def test_lite_reads_env_file_and_coerces_types(tmp_path, clean_env):
    env_file = tmp_path / ".env"
    env_file.write_text(
        "\n".join(
            [
                "BACKEND=marzban",
                "PROBE_SAMPLE=7",
                "PROBE_TIMEOUT=2.5",
                "SUB_INSECURE=false",
                "SUB_HOST=127.0.0.1",
                "DATA_DIR=/data/vless",
                "# a comment",
                "SOURCES=https://a.example/feed.txt,https://b.example/feed.txt",
            ]
        )
    )

    settings = config_lite.Settings(_env_file=env_file)

    assert settings.backend == "marzban"
    assert settings.probe_sample == 7
    assert settings.probe_timeout == 2.5
    assert settings.sub_insecure is False
    assert settings.sub_host == "127.0.0.1"
    assert settings.data_dir == "/data/vless"
    assert settings.source_urls == [
        "https://a.example/feed.txt",
        "https://b.example/feed.txt",
    ]


def test_env_vars_override_the_file(tmp_path, monkeypatch, clean_env):
    env_file = tmp_path / ".env"
    env_file.write_text("SUB_PORT=1111\nLOG_LEVEL=INFO\n")
    monkeypatch.setenv("SUB_PORT", "2222")

    settings = config_lite.Settings(_env_file=env_file)

    assert settings.sub_port == 2222
    assert settings.log_level == "INFO"


def test_overrides_win_over_env(tmp_path, monkeypatch, clean_env):
    monkeypatch.setenv("SUB_PORT", "2222")
    settings = config_lite.Settings(_env_file=None, sub_port=3333)
    assert settings.sub_port == 3333


def test_empty_env_file_values_are_ignored(tmp_path, clean_env):
    env_file = tmp_path / ".env"
    env_file.write_text("BACKEND=\nSUB_PORT=\n")
    settings = config_lite.Settings(_env_file=env_file)
    assert settings.backend == "json"
    assert settings.sub_port == 8080


def test_missing_env_file_uses_defaults(tmp_path, clean_env):
    settings = config_lite.Settings(_env_file=tmp_path / "nope.env")
    assert settings.sources == DEFAULT_SOURCE


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("true", True),
        ("TRUE", True),
        ("1", True),
        ("yes", True),
        ("on", True),
        ("false", False),
        ("0", False),
        ("no", False),
        ("off", False),
    ],
)
def test_bool_coercion(tmp_path, clean_env, raw, expected):
    env_file = tmp_path / ".env"
    env_file.write_text(f"GEOIP_ENABLED={raw}\n")
    assert config_lite.Settings(_env_file=env_file).geoip_enabled is expected


def test_invalid_values_raise_with_the_field_name(tmp_path, clean_env):
    env_file = tmp_path / ".env"
    env_file.write_text("PROBE_SAMPLE=lots\n")
    with pytest.raises(ValueError, match="expected an integer"):
        config_lite.Settings(_env_file=env_file)


def test_manual_env_file_parser(tmp_path, clean_env):
    env_file = tmp_path / ".env"
    env_file.write_text('SUB_PORT="9090"\n# comment\n\nBACKEND=xray\n')
    values = config_lite._read_env_file_manually(env_file)
    assert values == {"SUB_PORT": "9090", "BACKEND": "xray"}


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("", []),
        (" https://a ", ["https://a"]),
        ('["https://a", "https://b"]', ["https://a", "https://b"]),
        ("https://a,https://b", ["https://a", "https://b"]),
        ('["https://a", ""]', ["https://a"]),
    ],
)
def test_parse_sources(raw, expected):
    assert parse_sources(raw) == expected


def test_source_urls_parity(clean_env, tmp_path):
    env_file = tmp_path / ".env"
    env_file.write_text('SOURCES=["https://a.example/x", "https://b.example/y"]\n')
    pydantic_settings = config_pydantic.Settings(_env_file=env_file)
    lite_settings = config_lite.Settings(_env_file=env_file)
    assert pydantic_settings.source_urls == lite_settings.source_urls


def test_lite_can_be_forced_by_env(monkeypatch):
    monkeypatch.setenv("VLESS_MGR_CONFIG", "lite")
    try:
        reloaded = importlib.reload(config_module)
        assert reloaded.Settings is config_lite.Settings
    finally:
        monkeypatch.delenv("VLESS_MGR_CONFIG")
        importlib.reload(config_module)

    assert config_module.Settings is config_pydantic.Settings

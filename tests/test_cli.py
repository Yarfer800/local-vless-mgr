from __future__ import annotations

import re

import pytest

from local_vless_mgr import __version__, cli
from local_vless_mgr.cli import _strip_ansi, build_parser, show_banner
from local_vless_mgr.config import Settings


def test_default_mode_is_the_web_panel():
    args = build_parser().parse_args([])
    assert args.daemon is False
    assert args.once is False
    assert args.web is False  # implied: web is the default when no mode is given
    assert args.no_open is False
    assert args.env == ".env"


def test_web_flag_and_exclusivity():
    assert build_parser().parse_args(["--web"]).web is True
    assert build_parser().parse_args(["-w"]).web is True
    with pytest.raises(SystemExit):
        build_parser().parse_args(["--web", "--once"])


def test_daemon_flag():
    assert build_parser().parse_args(["-d"]).daemon is True
    assert build_parser().parse_args(["--daemon"]).daemon is True


def test_daemon_and_once_are_mutually_exclusive():
    with pytest.raises(SystemExit):
        build_parser().parse_args(["--daemon", "--once"])


def test_version_flag(capsys):
    with pytest.raises(SystemExit):
        build_parser().parse_args(["--version"])
    assert __version__ in capsys.readouterr().out


def test_banner_renders_box_and_links(capsys):
    settings = Settings(_env_file=None, sub_port=8080)
    show_banner(settings)
    err = capsys.readouterr().err

    assert "╭" in err
    assert "╰" in err
    assert "/sub " in err or "/sub" in err
    assert "/sub.txt" in err
    assert "/best" in err
    assert "Backend:" in err

    # every box line has the same visible width
    widths = {
        len(_strip_ansi(line))
        for line in err.splitlines()
        if line.startswith("\033[32m│")
    }
    assert len(widths) == 1


def test_strip_ansi():
    assert _strip_ansi("\033[1;32mok\033[0m") == "ok"


def test_main_runs_once(monkeypatch):
    calls: list[Settings] = []

    async def fake_run_once(settings: Settings) -> None:
        calls.append(settings)

    monkeypatch.setattr(cli, "run_once", fake_run_once)
    monkeypatch.setattr(cli, "show_banner", lambda settings, panel=None: None)

    cli.main(["--once"])
    assert len(calls) == 1
    assert calls[0].backend


def test_main_starts_panel_by_default(monkeypatch):
    from local_vless_mgr import webapp

    opened: list[bool] = []
    seen: list[Settings] = []

    async def fake_serve(
        settings: Settings, *, open: bool = True, env_file: str = ".env"
    ) -> None:
        opened.append(open)
        seen.append(settings)

    monkeypatch.setattr(webapp, "serve", fake_serve)
    monkeypatch.setattr(webapp, "panel_url", lambda settings: "http://127.0.0.1:8080/")
    monkeypatch.setattr(cli, "show_banner", lambda settings, panel=None: None)

    cli.main([])
    assert opened == [True]
    assert seen[0].sub_port == 8080

    cli.main(["--no-open"])
    assert opened == [True, False]


def test_host_and_port_override_settings(monkeypatch):
    from local_vless_mgr import webapp

    seen: list[Settings] = []

    async def fake_serve(
        settings: Settings, *, open: bool = True, env_file: str = ".env"
    ) -> None:
        seen.append(settings)

    monkeypatch.setattr(webapp, "serve", fake_serve)
    monkeypatch.setattr(cli, "show_banner", lambda settings, panel=None: None)

    cli.main(["--host", "127.0.0.1", "--port", "9000"])

    assert seen[0].sub_host == "127.0.0.1"
    assert seen[0].sub_port == 9000


def test_banner_shows_the_panel(capsys):
    settings = Settings(_env_file=None, sub_port=8080)
    show_banner(settings, "http://127.0.0.1:8080/")
    err = capsys.readouterr().err

    assert "Web panel:" in err
    assert "http://127.0.0.1:8080/" in err
    assert "vless-mgr — panel" in err


def test_main_daemon(monkeypatch):
    calls: list[str] = []

    async def fake_run_daemon(settings: Settings) -> None:
        calls.append("daemon")

    async def fake_run_once(settings: Settings) -> None:  # pragma: no cover
        calls.append("once")

    monkeypatch.setattr(cli, "run_daemon", fake_run_daemon)
    monkeypatch.setattr(cli, "run_once", fake_run_once)
    monkeypatch.setattr(cli, "show_banner", lambda settings, panel=None: None)

    cli.main(["--daemon"])
    assert calls == ["daemon"]


def test_logging_level_is_applied(monkeypatch):
    import logging

    applied: list[int] = []
    monkeypatch.setattr(cli.logging, "basicConfig", lambda **kw: applied.append(kw["level"]))
    cli.setup_logging("debug")
    assert applied == [logging.DEBUG]


def test_logging_unknown_level_falls_back_to_info(monkeypatch):
    import logging

    applied: list[int] = []
    monkeypatch.setattr(cli.logging, "basicConfig", lambda **kw: applied.append(kw["level"]))
    cli.setup_logging("nonsense")
    assert applied == [logging.INFO]


def test_local_ips_are_valid():
    for ip in cli._get_local_ips():
        assert re.fullmatch(r"\d+\.\d+\.\d+\.\d+", ip)
        assert not ip.startswith("127.")

def test_banner_respects_no_color(monkeypatch, capsys):
    monkeypatch.setenv("NO_COLOR", "1")
    settings = Settings(_env_file=None, sub_port=8080)
    show_banner(settings, "http://127.0.0.1:8080/")
    err = capsys.readouterr().err

    assert "\033[" not in err
    assert "vless-mgr — panel" in err
    assert "Web panel:" in err
    assert "http://127.0.0.1:8080/" in err
    assert "Subscriptions:" in err
    assert "http://localhost:8080/sub" in err
    assert "Backend:" in err
    # line breaks and the box survive as plain text
    lines = err.splitlines()
    assert any(line.startswith("╭") for line in lines)
    assert any(line.startswith("╰") for line in lines)
    assert len({len(line) for line in lines if line.startswith("│")}) == 1


def test_banner_empty_no_color_keeps_ansi(monkeypatch, capsys):
    monkeypatch.setenv("NO_COLOR", "")
    settings = Settings(_env_file=None, sub_port=8080)
    show_banner(settings)
    err = capsys.readouterr().err

    assert "\033[" in err

from __future__ import annotations

import re

import pytest

from local_vless_mgr import __version__, cli
from local_vless_mgr.cli import _strip_ansi, build_parser, show_banner
from local_vless_mgr.config import Settings


def test_default_mode_is_once():
    args = build_parser().parse_args([])
    assert args.daemon is False
    assert args.env == ".env"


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
    monkeypatch.setattr(cli, "show_banner", lambda settings: None)

    cli.main(["--once"])
    assert len(calls) == 1
    assert calls[0].backend


def test_main_daemon(monkeypatch):
    calls: list[str] = []

    async def fake_run_daemon(settings: Settings) -> None:
        calls.append("daemon")

    async def fake_run_once(settings: Settings) -> None:  # pragma: no cover
        calls.append("once")

    monkeypatch.setattr(cli, "run_daemon", fake_run_daemon)
    monkeypatch.setattr(cli, "run_once", fake_run_once)
    monkeypatch.setattr(cli, "show_banner", lambda settings: None)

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

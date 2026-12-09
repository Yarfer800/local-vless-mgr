from __future__ import annotations

import json
import random

from local_vless_mgr.models import ProbeResult
from local_vless_mgr.state import State, load_state, save_state, select_sample
from tests.conftest import make_config


def test_select_sample_returns_all_when_under_limit():
    configs = [make_config(uuid=f"uuid-{i}", address=f"h{i}.example") for i in range(5)]
    assert select_sample(configs, State(), 0) == configs
    assert select_sample(configs, State(), 10) == configs


def test_select_sample_prefers_previously_alive():
    configs = [make_config(uuid=f"uuid-{i}", address=f"h{i}.example") for i in range(200)]
    preferred = configs[-3:]
    state = State(alive={cfg.key: 10.0 for cfg in preferred})

    sample = select_sample(configs, state, 10, rng=random.Random(0))
    assert len(sample) == 10
    sample_keys = {cfg.key for cfg in sample}
    assert {cfg.key for cfg in preferred}.issubset(sample_keys)
    assert len({cfg.key for cfg in sample}) == 10


def test_select_sample_caps_preferred():
    configs = [make_config(uuid=f"uuid-{i}", address=f"h{i}.example") for i in range(20)]
    state = State(alive={cfg.key: 1.0 for cfg in configs})
    sample = select_sample(configs, state, 5, rng=random.Random(0))
    assert len(sample) == 5


async def test_state_roundtrip(tmp_path):
    path = tmp_path / "state.json"
    assert load_state(path) == State()

    cfg = make_config()
    await save_state(path, {cfg.key: (cfg, ProbeResult(True, 42.5))})

    state = load_state(path)
    assert state.last_run
    assert state.alive == {cfg.key: 42.5}
    assert state.alive_keys == {cfg.key}
    assert not list(tmp_path.glob(".*.tmp"))


def test_state_corrupted_file_is_empty(tmp_path):
    path = tmp_path / "state.json"
    path.write_text("{not json")
    assert load_state(path) == State()


def test_state_ignores_bad_payload(tmp_path):
    path = tmp_path / "state.json"
    path.write_text(json.dumps({"last_run": 1, "alive": "nope"}))
    state = load_state(path)
    assert state.alive == {}

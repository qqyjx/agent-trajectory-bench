"""Converters on real trajectories (skipped when a source is not downloaded)."""
import itertools
import os

import pytest

from harness.ingest.common import (StepBuilder, clean, command_of_ai_text, openai_messages_to_steps, text_of)
from harness.ingest.sources import DATA_ROOT, SOURCES, iter_source, list_keys

REAL = {
    "nebius_sweagent": f"{DATA_ROOT}/nebius__SWE-agent-trajectories",
    "swegym_openhands": f"{DATA_ROOT}/SWE-Gym__OpenHands-Sampled-Trajectories",
    "rebench_openhands": f"{DATA_ROOT}/nebius__SWE-rebench-openhands-trajectories",
    "tau_agentsuite": f"{DATA_ROOT}/AgentSuite__tau-bench-trajectories",
    "tau_sierra": f"{DATA_ROOT}/sierra__tau-bench",
    "webarena_infinity": f"{DATA_ROOT}/git/webarena-infinity-trajectories",
    "gelato_osworld": f"{DATA_ROOT}/git/gelato-osworld-agent-trajectories",
    "sweagent_s3": f"{DATA_ROOT}/swebench_s3",
    "sql_react": f"{DATA_ROOT}/sql_traces",
}


def check_run(r, source):
    assert r["source"] == source and r["run_id"].startswith(source + ":")
    assert (r["agent_type"], r["framework"]) == SOURCES[source]
    assert r["resolved"] in (None, 0, 1)
    assert r["steps"], "empty run"
    for i, s in enumerate(r["steps"]):
        assert s["step_idx"] == i
        assert s["role"] in ("system", "user", "assistant", "tool")
        assert s["kind"] in ("message", "tool_call", "observation")
        if s["kind"] == "tool_call":
            assert s["role"] == "assistant"
        for k in ("text", "tool_name", "tool_args"):
            assert s[k] is None or isinstance(s[k], str)
            assert s[k] is None or "\x00" not in s[k]


@pytest.mark.parametrize("source", sorted(REAL))
def test_real_trajectories(source):
    if not os.path.exists(REAL[source]):
        pytest.skip("source not downloaded")
    runs = list(itertools.islice(iter_source(source), 4))
    assert runs
    for r in runs:
        check_run(r, source)
    # at least one run of every source has a tool call and an observation
    kinds = {s["kind"] for r in runs for s in r["steps"]}
    assert {"message", "tool_call", "observation"} <= kinds


@pytest.mark.parametrize("source", ["tau_sierra", "webarena_infinity", "gelato_osworld", "sql_react"])
def test_key_listing_matches_conversion(source):
    if not os.path.exists(REAL[source]):
        pytest.skip("source not downloaded")
    keys = list_keys(source)
    got = [r["run_id"] for r in iter_source(source)]
    assert sorted(keys) == sorted(got)


def test_known_counts():
    if os.path.exists(REAL["tau_agentsuite"]):
        assert len(list_keys("tau_agentsuite")) == 4950
    if os.path.exists(REAL["tau_sierra"]):
        assert len(list_keys("tau_sierra")) == 1980
    if os.path.exists(REAL["nebius_sweagent"]):
        assert len(list_keys("nebius_sweagent")) == 80036


def test_keys_filter_reads_only_selected():
    if not os.path.exists(REAL["tau_sierra"]):
        pytest.skip("source not downloaded")
    want = {"tau_sierra:gpt-4o-airline:003", "tau_sierra:gpt-4o-retail:010"}
    got = {r["run_id"] for r in iter_source("tau_sierra", want)}
    assert got == want


def test_openai_converter_synthetic():
    msgs = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": [{"type": "text", "text": "hi"}, {"type": "image_url"}]},
        {"role": "assistant", "content": "thinking", "tool_calls": [
            {"function": {"name": "f", "arguments": '{"a":1}'}}, {"function": {"name": "g", "arguments": {"b": 2}}}]},
        {"role": "tool", "name": "f", "content": "result"},
        {"role": "assistant", "content": None, "tool_calls": None},
    ]
    st = openai_messages_to_steps(msgs)
    assert [(s["role"], s["kind"], s["tool_name"]) for s in st] == [
        ("system", "message", None), ("user", "message", None), ("assistant", "message", None),
        ("assistant", "tool_call", "f"), ("assistant", "tool_call", "g"), ("tool", "observation", "f"),
        ("assistant", "message", None)]
    assert st[1]["text"] == "hi\n[image_url]"
    assert st[4]["tool_args"] == '{"b":2}'


def test_command_extraction():
    assert command_of_ai_text("DISCUSSION\nlook\n```\nopen foo.py 10\n```") == ("open", "foo.py 10")
    assert command_of_ai_text("no block") == (None, None)
    assert command_of_ai_text("```\n\n```") == (None, None)


def test_clean_removes_nul_and_surrogates():
    assert clean("a\x00b") == "ab"
    assert "\ud800" not in clean("x\ud800y")
    assert clean(None) is None
    assert text_of(None) is None
    sb = StepBuilder()
    with pytest.raises(AssertionError):
        sb.add("robot", "message")

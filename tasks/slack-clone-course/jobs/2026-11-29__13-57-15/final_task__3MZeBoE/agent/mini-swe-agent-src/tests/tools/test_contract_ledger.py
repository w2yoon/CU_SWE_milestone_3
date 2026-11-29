import json
import re
import sys

import pytest
import yaml

from minisweagent.agents.default import DefaultAgent
from minisweagent.environments.local import LocalEnvironment
from minisweagent.models.test_models import DeterministicModel, make_output
from minisweagent.tools import contract_ledger as ledger


@pytest.fixture
def state(tmp_path, monkeypatch):
    monkeypatch.setenv("MSWEA_LEDGER_STATE", str(tmp_path / "ledger.json"))
    monkeypatch.setenv("MSWEA_CONTRACT_LEDGER", "1")
    return tmp_path / "ledger.json"


def run_cli(monkeypatch, capsys, *args):
    monkeypatch.setattr(sys, "argv", ["contract-ledger", *args])
    ledger.main()
    return capsys.readouterr().out


def test_rule_ids_are_unique():
    assert len(ledger.IDS) == len(ledger.RULES)


@pytest.mark.parametrize(
    ("output", "closed"),
    [
        ("pins non-member -> 403", True),
        ("pins non-member -> 200\nsome user id 403", False),
        ("403", False),
    ],
)
def test_status_code_must_share_a_line_with_the_subject(output, closed):
    assert (ledger.judge("CH12", "curl http://x/api/channels/1/pins", output) == []) is closed


def test_script_file_content_counts_as_command_text(tmp_path):
    script = tmp_path / "t.py"
    script.write_text("get('/api/channels/1/pins')")
    assert ledger.judge("CH12", f"python3 {script}", "pins -> 403") == []


def test_check_closes_only_on_real_output_and_skip_closes(state, monkeypatch, capsys):
    out = run_cli(monkeypatch, capsys, "check", "CH12", "--", "echo 'GET /pins as outsider -> 200'")
    assert "stays OPEN" in out and not state.exists()
    out = run_cli(monkeypatch, capsys, "check", "CH12", "--", "python3 -c \"print('GET /pins as outsider -> %d' % (400 + 3))\"")
    assert "CH12 closed" in out
    run_cli(monkeypatch, capsys, "skip", "FE5", "no browser in the image")
    assert {k: v["status"] for k, v in json.loads(state.read_text()).items()} == {"CH12": "verified", "FE5": "skipped"}
    assert ledger.summary() == f"ledger 1/{len(ledger.RULES)} verified, 1 skipped, {len(ledger.RULES) - 2} open"


def test_echoing_the_expected_line_is_not_evidence(state, monkeypatch, capsys):
    out = run_cli(monkeypatch, capsys, "check", "CH12", "--", "echo 'GET /pins as outsider -> 403'")
    assert "stays OPEN" in out and not state.exists()


def test_one_command_can_close_several_rules(state, monkeypatch, capsys):
    script = "print('GET /pins newest-first ' + 'pinned' + '_at'); print('pins page cursor next_cursor %d' % (100 + 100))"
    out = run_cli(monkeypatch, capsys, "check", "CH10,CH11", "--", f"python3 -c \"{script}\"")
    assert sorted(json.loads(state.read_text())) == ["CH10", "CH11"] and "stays OPEN" not in out


def test_a_command_that_hangs_is_stopped_and_leaves_the_rule_open(state, monkeypatch, capsys):
    monkeypatch.setattr(ledger.subprocess, "run", lambda *a, **k: (_ for _ in ()).throw(ledger.subprocess.TimeoutExpired(a, 25)))
    out = run_cli(monkeypatch, capsys, "check", "CH12", "--", "curl /pins")
    assert "did not finish in 25 s" in out and "stays OPEN" in out and not state.exists()


def test_skips_are_capped(state, monkeypatch, capsys):
    for rule_id in list(ledger.IDS)[: ledger.MAX_SKIPS]:
        run_cli(monkeypatch, capsys, "skip", rule_id, "not built")
    with pytest.raises(SystemExit):
        run_cli(monkeypatch, capsys, "skip", "DE1", "not built")


def test_hold_examples_cover_every_area(state):
    counts, examples = ledger.open_by_area(per_area=2)
    assert sum(counts.values()) == len(ledger.RULES) and {re.match(r"[A-Z]+", i)[0] for i, _ in examples} == set(counts)


def test_tool_is_off_unless_enabled(monkeypatch, capsys):
    monkeypatch.delenv("MSWEA_CONTRACT_LEDGER", raising=False)
    monkeypatch.setattr(sys, "argv", ["contract-ledger"])
    with pytest.raises(SystemExit) as exc:
        ledger.main()
    assert exc.value.code == 127


def test_submit_is_held_twice_while_rules_are_open_then_goes_through(state):
    config = yaml.safe_load(open("src/minisweagent/config/default.yaml"))["agent"]
    submit = {"command": "echo 'COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT'\necho done"}
    agent = DefaultAgent(
        model=DeterministicModel(outputs=[make_output("submit", [submit], cost=0.0) for _ in range(3)]),
        env=LocalEnvironment(),
        **config | {"contract_ledger": True, "cost_limit": 0.0},
    )
    info = agent.run("task")
    assert (info["exit_status"], agent.n_calls) == ("Submitted", 3)
    assert sum("held back" in str(m.get("content")) and "contract ledger" in str(m.get("content")) for m in agent.messages) == 2


def test_submit_is_not_held_when_the_flag_is_off(state):
    config = yaml.safe_load(open("src/minisweagent/config/default.yaml"))["agent"]
    agent = DefaultAgent(
        model=DeterministicModel(outputs=[make_output("submit", [{"command": "echo 'COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT'"}], cost=0.0)]),
        env=LocalEnvironment(),
        **config,
    )
    assert (agent.run("task")["exit_status"], agent.n_calls) == ("Submitted", 1)


@pytest.mark.parametrize(
    ("rule", "command", "output", "closed"),
    [
        ("MS3", "curl http://x/api/channels/1/messages?cursor=1", "GET messages -> 401 next_cursor=absent", False),
        ("MS3", "curl http://x/api/channels/1/messages?cursor=1", "GET messages -> 200 next_cursor=5", True),
        ("SE1", "curl http://x/api/search?q=a", "GET /search -> 401 results=absent", False),
        ("SE1", "curl http://x/api/search?q=a", "GET /search -> 200 results=3", True),
        ("CH12", "curl http://x/api/channels/1/pins", "FAIL pins non-member -> 403 wrong", False),
    ],
)
def test_failure_output_does_not_close_a_rule(rule, command, output, closed):
    assert (ledger.judge(rule, command, output) == []) is closed


def make_agent(**over):
    config = yaml.safe_load(open("src/minisweagent/config/default.yaml"))["agent"]
    agent = DefaultAgent(model=DeterministicModel(outputs=[]), env=LocalEnvironment(), **config | {"contract_ledger": True} | over)
    agent.messages = [{"role": "user", "content": "x"}]
    return agent


def test_gap_note_fires_once_per_threshold_and_names_only_untouched_areas(state):
    agent = make_agent(cost_limit=10.0)
    state.write_text(json.dumps({"AU1": {"status": "verified"}, "CH1": {"status": "skipped"}}))
    seen = []
    for cost in (1.0, 4.0, 4.5, 6.0, 7.0):
        agent.cost = cost
        seen.append(agent.ledger_gap_note())
    assert [bool(n) for n in seen] == [False, True, False, True, False]
    rule_lines = [ln.split()[0] for ln in seen[1].splitlines()[1:]]
    assert "AU1" not in rule_lines and "CH1" not in rule_lines and "HE1" in rule_lines and "40%" in seen[1]


def test_gap_note_is_silent_when_every_area_was_touched_or_the_flag_is_off(state):
    state.write_text(json.dumps({r[0]: {"status": "verified"} for r in ledger.RULES}))
    agent = make_agent(cost_limit=10.0)
    agent.cost = 9.0
    assert agent.ledger_gap_note() == ""
    state.write_text("{}")
    agent = make_agent(cost_limit=10.0, contract_ledger=False)
    agent.cost = 9.0
    assert agent.ledger_gap_note() == ""


def test_gap_note_reaches_the_prompt_and_is_recorded_in_the_trajectory(state):
    config = yaml.safe_load(open("src/minisweagent/config/default.yaml"))["agent"]
    echo = {"command": "echo hi"}
    submit = {"command": "echo 'COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT'"}
    agent = DefaultAgent(
        model=DeterministicModel(outputs=[make_output("a", [echo], cost=5.0), make_output("b", [submit], cost=0.0)] + [make_output("c", [submit], cost=0.0)] * 3),
        env=LocalEnvironment(),
        **config | {"contract_ledger": True, "cost_limit": 10.0},
    )
    agent.run("task")
    notes = [m["extra"]["ledger_gap_note"] for m in agent.messages if "ledger_gap_note" in m.get("extra", {})]
    assert len(notes) == 1 and "WK1" in notes[0] and "IR1" in notes[0]

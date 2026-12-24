import json
import sys
from unittest.mock import Mock

import pytest

from feedback_agent import model_server_guard
from feedback_agent.config import DEFAULT_CONFIG
from feedback_agent.model_profiles import MODEL_PROFILES
from paranoid_ai import host
from paranoid_ai.catalog import DRAFT_FILES, PRESETS
from paranoid_ai.runtime import Llama
from scripts import review_results
from scripts import run_benchmarks as bench
from scripts.review_results import submissions


def test_matrix_requires_a_running_model_server(monkeypatch):
    monkeypatch.setenv("BENCHMARK_PRIVATE_NETWORK", "isolated")
    monkeypatch.setattr(model_server_guard, "list_running_model_servers", lambda _: [])
    with pytest.raises(RuntimeError, match="interrupted task"):
        model_server_guard.assert_benchmark_server_matches("qwen4-swift-quasar")


def test_default_inference_settings_match_the_measured_profile():
    defaults = DEFAULT_CONFIG["implementation_model"]
    model = MODEL_PROFILES[defaults["name"]]
    assert model.name == "qwen4-swift-quasar"
    assert model.model_file == PRESETS["48"]["file"]
    assert (
        model.context_window == PRESETS["48"]["context"] == defaults["context_window"]
    )
    assert (
        model.reasoning_budget_tokens
        == PRESETS["48"]["budget"]
        == defaults["reasoning_budget_tokens"]
    )
    assert model.temperature == PRESETS["48"]["temperature"] == defaults["temperature"]
    assert model.top_k == defaults["top_k"] == 20
    assert model.top_p == defaults["top_p"] == 0.95
    assert model.spec_type == "draft-mtp" and PRESETS["48"]["mtp"]


@pytest.fixture
def terminal(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["host"])
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True)
    monkeypatch.setattr(host.os, "geteuid", lambda: 1000)
    monkeypatch.setattr(host, "assert_no_model_server_running", Mock())
    llama = Mock()
    monkeypatch.setattr(host, "Llama", llama)
    return llama


def test_host_refuses_piped_prompts(monkeypatch, terminal):
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False)
    with pytest.raises(SystemExit):
        host.main()
    terminal.assert_not_called()


def test_host_rejects_casual_confirmation(monkeypatch, terminal):
    monkeypatch.setattr("builtins.input", lambda _: "yes")
    assert host.main() == 1
    terminal.assert_not_called()


@pytest.mark.parametrize("unattended", [False, True])
def test_browser_handoff_is_scoped_to_one_terminal_task(
    terminal, tmp_path, monkeypatch, unattended
):
    from paranoid_ai.handoff import prepare, review

    monkeypatch.setenv("PARANOID_DATA", str(tmp_path))
    settings = dict(
        PRESETS["48"],
        budget=2048,
        top_k=7,
        endpoint="untrusted",
        workspace="/",
        token="private",
    )
    prompt = "Inspect the local workspace\nCheck the changes."
    request = prepare(tmp_path, prompt, settings, unattended=unattended)
    with pytest.raises(ValueError, match="Approval mode"):
        review(tmp_path, request, unattended=not unattended)
    path, task, selected = review(tmp_path, request, unattended=unattended)
    assert path.stat().st_mode & 0o777 == 0o600
    assert task == prompt
    assert not {"endpoint", "token", "workspace"}.intersection(selected)
    assert selected["budget"] == 2048 and selected["top_k"] == 7
    monkeypatch.setattr(
        sys,
        "argv",
        ["host", "--request", request, "--workspace", str(tmp_path / "local")]
        + (["--unattended"] if unattended else []),
    )
    monkeypatch.setattr("builtins.input", lambda _: "no")
    assert host.main() == 1
    terminal.assert_not_called()
    monkeypatch.setattr("builtins.input", lambda _: "RUN ON HOST")
    agent = Mock()
    agent.return_value.run.return_value = {"final_status": "resolved"}
    monkeypatch.setattr(host, "host_agent", agent)
    assert host.main() == 0
    assert agent.call_args.args[:3] == (prompt, tmp_path / "local", selected)
    assert agent.call_args.kwargs["unattended"] is unattended
    terminal.return_value.close.assert_called_once()
    with pytest.raises(ValueError, match="already used"):
        host.main()
    agent.assert_called_once()


def test_host_rejects_tampered_or_expired_tasks(tmp_path, monkeypatch):
    from paranoid_ai import handoff

    request = handoff.prepare(tmp_path, "Example", PRESETS["8"])
    path, *_ = handoff.review(tmp_path, request)
    path.write_text("{}")
    with pytest.raises(ValueError, match="changed"):
        handoff.review(tmp_path, request)
    request = handoff.prepare(tmp_path, "Example", PRESETS["8"])
    now = handoff.time.time()
    monkeypatch.setattr(handoff.time, "time", lambda: now + 601)
    with pytest.raises(ValueError, match="expired"):
        handoff.review(tmp_path, request)
    with pytest.raises(ValueError, match="Invalid"):
        handoff.review(tmp_path, "../task")


def test_host_unloads_even_if_workflow_fails(monkeypatch, terminal):
    prompts = iter(["Inspect this file", "RUN ON HOST"])
    monkeypatch.setattr("builtins.input", lambda _: next(prompts))
    client = Mock()
    client.return_value.run.side_effect = RuntimeError("failed model")
    monkeypatch.setattr(host, "host_agent", client)
    with pytest.raises(RuntimeError, match="failed model"):
        host.main()
    terminal.return_value.start.assert_called_once()
    terminal.return_value.close.assert_called_once()


def test_host_is_not_a_web_mode():
    from paranoid_ai.runtime import configure

    with pytest.raises(ValueError, match="Unknown mode"):
        configure({**PRESETS["48"], "prompt": "test", "mode": "host"}, "local")


def test_host_never_promotes_worker_history_or_overwrites_project_plan(tmp_path):
    state = tmp_path / ".agent_state"
    state.mkdir()
    (state / "conversation.jsonl").write_text('{"role":"system","content":"worker"}\n')
    (tmp_path / "PLAN.md").write_text("project plan")
    first, second = [
        host.host_agent(
            "example", tmp_path, PRESETS["8"], "http://localhost:1/v1", "key"
        )
        for _ in range(2)
    ]
    assert not first.conversation.turns and not second.conversation.turns
    assert first.state_dir != second.state_dir
    first.initialize()
    assert "Host commands" in first.conversation.turns[0].content
    assert (tmp_path / "PLAN.md").read_text() == "project plan"


@pytest.mark.parametrize("filename", [".agent_state", ".paranoid-host-plan.md"])
def test_host_rejects_redirected_state(tmp_path, filename):
    (tmp_path / filename).symlink_to(tmp_path / "missing")
    with pytest.raises(ValueError, match="symlink"):
        host.host_agent(
            "example", tmp_path, PRESETS["8"], "http://localhost:1/v1", "key"
        )


@pytest.mark.parametrize("key", PRESETS)
def test_container_limits_and_no_browser_publication(monkeypatch, tmp_path, key):
    preset = PRESETS[key]
    seen = Mock(return_value="id")
    monkeypatch.setattr("paranoid_ai.runtime.docker", seen)
    monkeypatch.setattr("paranoid_ai.runtime.check", Mock())
    engine = Llama(tmp_path, tmp_path)
    cancel = Mock()
    cancel.is_set.return_value = False
    engine.start({**preset, "local_api_key": "ignored"}, print, cancel)
    args = seen.call_args_list[0].args
    assert args[0] == "create" and seen.call_args.args == ("start", "id")
    assert (
        float(args[args.index("--min-p") + 1])
        == (0.005 if key == "Nano" else 0.0)
    )
    assert f"--memory={min(46, preset.get('memory', 48))}g" in args
    assert f"--memory-swap={min(46, preset.get('memory', 48))}g" in args
    assert "--publish" not in args
    assert ("draft-mtp" in args) == preset["mtp"]


@pytest.mark.parametrize(
    "key,name,spec",
    [
        ("ultra-small-simple", "gemma4-e4b-qat-mtp", "draft-mtp"),
        ("Gemma12", "gemma4-12b-qat-mtp", "draft-mtp"),
        ("Glimmer", "muse-glimmer-1.5-30b-qad", "draft-dflash"),
    ],
)
def test_additional_solvers_match_app_weights_and_speculation(key, name, spec):
    preset, solver = PRESETS[key], MODEL_PROFILES[name]
    assert solver.repo_id == preset["repo"] and solver.model_file == preset["file"]
    assert solver.draft_file == DRAFT_FILES[preset["file"]]
    assert solver.spec_type == spec and solver.spec_draft_n_max > 0
    assert solver.temperature == preset["temperature"]
    assert solver.top_k == preset["top_k"] and solver.top_p == preset["top_p"]


def test_judge_requires_both_modes_and_solver_identity(tmp_path):
    for mode in ("single-shot", "harness"):
        with pytest.raises(FileNotFoundError):
            list(submissions(tmp_path, ["model"], ["task"]))
        path = tmp_path / "model" / mode / "results.json"
        path.parent.mkdir(parents=True)
        row = {"task_id": "task", "implementation_profile": "model", "run_mode": mode}
        path.write_text(json.dumps({"results": [row]}))
    assert len(list(submissions(tmp_path, ["model"], ["task"]))) == 2
    row["implementation_profile"] = "other"
    path.write_text(json.dumps({"results": [row]}))
    with pytest.raises(ValueError, match="mixed"):
        list(submissions(tmp_path, ["model"], ["task"]))


@pytest.mark.parametrize("field,bad", [
    ("reviewer", "qwen4-original"), ("reviewer", " MODEL "), ("reviewer", ""),
    ("evidence", [""]), ("evidence", []), ("criteria", [True]), ("criteria", [.99]),
])
def test_reviewer_cannot_self_grade_or_skip_evidence(field, bad):
    row = dict(implementation_profile="model", post_validation=[])
    review = dict(reviewer="independent", criteria=[1], evidence=["App runs locally"])
    review[field] = bad
    with pytest.raises(ValueError):
        review_results.apply_review(row, {"manual_pass_criteria": ["runs"]}, review)


@pytest.mark.parametrize("data", ["{", "{}", '{"results": [null]}'])
def test_invalid_checkpoint_never_silently_retries_measured_tasks(data, tmp_path):
    (tmp_path / "results.json").write_text(data)
    with pytest.raises(ValueError):
        bench.load_resume_results(
            tmp_path,
            run_mode="harness",
            selected_tasks=[],
            implementation_profile="demo",
            feedback_profile=None,
            reasoning_budget_tokens=None,
            max_tokens=8192,
            feedback_response_max_tokens=2048,
        )


def test_stale_automatic_pass_cannot_bypass_a_missing_or_failed_check():
    command = ["test", "-s", "output"]
    task = dict(grading="automatic", post_validation_commands=[command])
    row = dict(grade="pass", score=1, returncode=0, post_validation=[])
    with pytest.raises(ValueError, match="Missing"):
        review_results.validate_raw(row, task)
    check = dict(command=command, returncode=1, returncode_matches_expected=True, timed_out=False)
    row["post_validation"].append(check)
    with pytest.raises(ValueError, match="evidence"):
        review_results.validate_raw(row, task)
    check["returncode_matches_expected"] = False
    with pytest.raises(ValueError, match="automatic grade"):
        review_results.validate_raw(row, task)
    row.update(grade="fail", score=0)
    review_results.validate_raw(row, task)


def test_grading_resume_retains_evidence_and_detects_changed_submissions(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(bench, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(bench, "load_tasks", lambda _: [dict(id="open", prompt="Explain", manual_pass_criteria=["honest", "specific"])])
    monkeypatch.setattr(bench, "load_suite_ids", lambda *_: ["open"])
    workspace = tmp_path / "workspaces/benchmarks/work"
    workspace.mkdir(parents=True)
    (workspace / "PLAN.md").write_text("internal")
    (workspace / "README.md").write_text("partial")
    for mode in ["single-shot", "harness"]:
        folder = tmp_path / "model" / mode
        folder.mkdir(parents=True)
        row = dict(
            task_id="open",
            category="example",
            implementation_profile="model",
            post_validation=[],
            workspace=str(workspace),
            run_mode=mode,
            grade="manual_review",
            returncode=0,
            score=None,
            elapsed_seconds=10,
        )
        (folder / "results.json").write_text(json.dumps({"results": [row]}))
    review_results.review_results(tmp_path, ["model"])
    keys = json.loads((tmp_path / "pending.json").read_text())
    assert len(keys) == 2
    target = tmp_path / "review" / keys[0]
    assert "model" not in (target / "card.json").read_text()
    assert [f.name for f in (target / "files").iterdir()] == ["README.md"]
    review = dict(reviewer="independent", criteria=[1, .5], evidence=["Truthful", "Missing a step"])
    (tmp_path / "reviews.json").write_text(json.dumps({
        keys[0]: review, keys[1]: dict(review, reviewer="different"),
    }))
    with pytest.raises(ValueError, match="same independent reviewer"):
        review_results.review_results(tmp_path, ["model"])
    (tmp_path / "reviews.json").write_text(json.dumps({keys[0]: review}))
    review_results.review_results(tmp_path, ["model"])
    rows = json.loads((tmp_path / "graded.json").read_text())["results"]
    assert sum(r["score"] or 0 for r in rows) == .75
    assert "1 pending" in (tmp_path / "grades.md").read_text()
    assert json.loads((tmp_path / "model/harness/results.json").read_text())["results"][0]["grade"] == "manual_review"
    (workspace / "README.md").write_text("changed")
    with pytest.raises(ValueError, match="stale"):
        review_results.review_results(tmp_path, ["model"])
    row.update(grade="manual_pass", score=1)
    (folder / "results.json").write_text(json.dumps({"results": [row]}))
    with pytest.raises(ValueError, match="ungraded"):
        review_results.review_results(tmp_path, ["model"])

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
from scripts import judge_matrix
from scripts import run_benchmarks as bench
from scripts.judge_matrix import JUDGE, submissions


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
        == DEFAULT_CONFIG["implementation_model"]["min_p"]
    )
    assert f"--memory={min(46, preset.get('memory', 48))}g" in args
    assert f"--memory-swap={min(46, preset.get('memory', 48))}g" in args
    assert "--publish" not in args
    assert ("draft-mtp" in args) == preset["mtp"]


@pytest.mark.parametrize(
    "key,name,spec",
    [
        ("ultra-small-simple", "gemma4-e4b-qat-mtp", "draft-mtp"),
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
    assert solver.name != JUDGE


def test_judge_requires_both_modes_and_solver_identity(tmp_path):
    with pytest.raises(ValueError, match="own results"):
        list(submissions(tmp_path, [JUDGE], ["task"]))
    for mode in ("single-shot", "harness"):
        with pytest.raises(FileNotFoundError):
            list(submissions(tmp_path, ["model"], ["task"]))
        path = tmp_path / "model" / mode / "results.json"
        path.parent.mkdir(parents=True)
        row = {"task_id": "task", "implementation_profile": "model", "run_mode": mode}
        path.write_text(json.dumps({"results": [row]}))
    assert len(list(submissions(tmp_path, ["model"], ["task"]))) == 2
    row["implementation_profile"] = JUDGE
    path.write_text(json.dumps({"results": [row]}))
    with pytest.raises(ValueError, match="mixed"):
        list(submissions(tmp_path, ["model"], ["task"]))


def test_judge_uses_deliverables_and_retries_unsupported_verdict(tmp_path, monkeypatch):
    for filename in ("PLAN.md", "REQUIREMENTS.md", "RESEARCH.md"):
        (tmp_path / filename).write_text("internal workflow")
    (tmp_path / "README.md").write_text("deliverable")
    chat = Mock(
        side_effect=[
            ('{"grade":"manual_pass","evidence":[]}', []),
            ('{"grade":"manual_fail","evidence":["missing part"]}', []),
        ]
    )
    monkeypatch.setenv("BENCHMARK_PRIVATE_NETWORK", "isolated")
    monkeypatch.setattr(bench, "isolated_chat", chat)
    result = bench.manual_grade_task(
        tmp_path,
        {"title": "Example", "prompt": "Document the project"},
        grader_profile=JUDGE,
        reasoning_budget_tokens=4096,
        max_tokens=8192,
        validation_results=[{"docker_command": ["private-mount"], "returncode": 0}],
    )
    assert result["grade"] == "manual_fail"
    assert chat.call_count == 2
    prompt = chat.call_args.args[1][1]["content"]
    assert "deliverable" in prompt and "returncode" in prompt
    assert "private-mount" not in prompt and "internal workflow" not in prompt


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


def test_grading_resume_retains_evidence_and_detects_changed_submissions(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(bench, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(bench, "load_tasks", lambda _: [{"id": "open"}])
    monkeypatch.setattr(bench, "load_suite_ids", lambda *_: ["open"])
    monkeypatch.setenv("MODEL_PROFILE", JUDGE)
    monkeypatch.setenv("BENCHMARK_PRIVATE_NETWORK", "test")
    monkeypatch.setattr(judge_matrix, "assert_benchmark_server_matches", Mock())
    workspace = tmp_path / "workspaces/benchmarks/work"
    workspace.mkdir(parents=True)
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
            elapsed_seconds=10,
        )
        (folder / "results.json").write_text(json.dumps({"results": [row]}))
    review = dict(
        grade="manual_pass", evidence=["observed artifact"], grader_profile=JUDGE
    )
    grader = Mock(side_effect=[review, RuntimeError("interrupted"), review])
    monkeypatch.setattr(bench, "manual_grade_task", grader)
    with pytest.raises(RuntimeError, match="interrupted"):
        judge_matrix.judge(tmp_path, ["model"])
    assert not (tmp_path / "grades.md").exists()
    judge_matrix.judge(tmp_path, ["model"])
    assert grader.call_count == 3
    assert (tmp_path / "grades.md").read_text().count("manual pass") == 2
    assert "| zero-shot | model | none |" in (tmp_path / "grades.md").read_text()
    assert "| harness | model | same |" in (tmp_path / "grades.md").read_text()
    source = tmp_path / "model/single-shot/results.json"
    raw = json.loads(source.read_text())
    assert raw["results"][0]["grade"] == "manual_review"
    raw["results"][0]["elapsed_seconds"] += 1
    source.write_text(json.dumps(raw))
    with pytest.raises(ValueError, match="Stale grade"):
        judge_matrix.judge(tmp_path, ["model"])

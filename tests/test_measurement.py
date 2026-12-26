"""Grader contracts run in a disposable test container with synthetic submissions."""
import json
from pathlib import Path
import subprocess
import sys
from unittest.mock import Mock

import pytest

from benchmarks import fixtures, metrics, validators
from feedback_agent.config import DEFAULT_CONFIG, config_from_dict
from feedback_agent.model_profiles import PUBLICATION, resolve_profile
from feedback_agent.model_turns import ModelTurns
from feedback_agent.workspace import write_files
from paranoid_ai.catalog import PRESETS, generation_limit, image_context, shards
from scripts import benchmark_preflight, review_results
from scripts import run_benchmarks as bench


TASKS = bench.load_tasks(Path("benchmarks/tasks.json"))


def scenario(workspace, check):
    task = next(t for t in TASKS if t.get("check") == check)
    bench.seed_workspace(workspace, task)
    return task


def probe(workspace, task):
    command = task["post_validation_commands"][-1]
    return subprocess.run(command["cmd"] if isinstance(command, dict) else command, cwd=workspace,
                          text=True, capture_output=True, timeout=30)


def test_preflight_reproduces_missing_vendor_dependency_before_inference(tmp_path, monkeypatch):
    task = next(t for t in TASKS if t.get("fixture") == "scene")
    monkeypatch.setattr(fixtures, "ROOT", tmp_path / "fresh-checkout")
    with pytest.raises(RuntimeError, match=task["id"]) as failure:
        benchmark_preflight.check_inputs([task], tmp_path)
    assert "three.module.js" in str(failure.value)
    assert not list(tmp_path.iterdir())


def test_preflight_validates_image_and_protected_inputs(tmp_path, monkeypatch):
    monkeypatch.setattr(fixtures, "ROOT", tmp_path)
    (tmp_path / "bad.png").write_bytes(b"not a PNG")
    with pytest.raises(RuntimeError, match="Invalid PNG"):
        benchmark_preflight.check_inputs([{"id": "image", "image": "bad.png"}], tmp_path)
    with pytest.raises(RuntimeError, match="Missing protected input"):
        benchmark_preflight.check_inputs([{"id": "missing", "preserve": ["data/*.txt"]}], tmp_path)


def test_preflight_stages_all_tasks_without_running_or_grading_them(tmp_path, monkeypatch):
    monkeypatch.setattr(bench, "grade_task", lambda *a, **kw: pytest.fail("unexpected grading"))
    monkeypatch.setattr(bench, "run_harness", lambda *a, **kw: pytest.fail("unexpected inference"))
    monkeypatch.setattr(bench, "run_single_shot", lambda *a, **kw: pytest.fail("unexpected inference"))
    tools = benchmark_preflight.check_inputs(TASKS, tmp_path)
    assert {"bash", "python"} <= tools
    assert not list(tmp_path.iterdir())


def test_preflight_rejects_broken_worker(monkeypatch):
    monkeypatch.setenv("AGENT_IMAGE", "check-only-worker")
    monkeypatch.setattr(benchmark_preflight, "check_inputs", lambda tasks, root: {"bash"})

    def failed_worker(root, scratch, commands, *, image, timeout_seconds):
        assert image == "check-only-worker"
        assert not list(scratch.iterdir())
        assert "bash" in commands[0]
        return [{"timed_out": False, "returncode": 1, "stderr": "Browser unavailable"}]

    monkeypatch.setattr(bench, "run_docker_post_validation_commands", failed_worker)
    with pytest.raises(SystemExit, match="Browser unavailable"):
        benchmark_preflight.main()


@pytest.mark.parametrize("part", ["text", "vision"])
def test_matrix_checks_every_file_and_context(tmp_path, monkeypatch, part):
    monkeypatch.setenv("BENCHMARK_PART", part)
    monkeypatch.setenv("BENCHMARK_PRIVATE_NETWORK", "test")
    manifest = json.loads(Path("benchmarks/weights.json").read_text())
    assert list(manifest) == list(PUBLICATION)
    suites = Path("benchmarks/suites.json")
    text, images, ids = [bench.load_suite_ids(suites, f"publication-{name}") for name in ("text", "vision", "50")]
    assert ids == text + images
    assert images == [t["id"] for t in TASKS if t.get("image")]
    for name, (key, _, _) in PUBLICATION.items():
        preset, profile = PRESETS[key], resolve_profile(name)
        pinned = manifest[name]
        assert len(pinned["revision"]) == 40
        assert set(pinned["files"]) == set(filter(None, [*shards(profile.model_file),
                                                          profile.mmproj_file, profile.draft_file]))
        assert all(len(file["sha256"]) == 64 for file in pinned["files"].values())
        expected = preset["context"]
        if part == "vision":
            expected = image_context(preset["file"], expected)
        assert profile.context_window == expected
        cfg = bench.benchmark_config(
            TASKS[0], repo_root=tmp_path, workspace=tmp_path, docker_isolation=True,
            implementation_profile=name, feedback_profile=None, reasoning_budget_tokens=None,
            max_tokens=131072, feedback_response_max_tokens=2048,
            print_transcript=False, live_turn_max_chars=0)
        harness = config_from_dict(cfg, tmp_path)
        assert harness.loop.max_approach_reattempts == 4
        assert all(phase.max_iterations == 4 for phase in vars(harness.phases).values())
        assert harness.review_policy.step_limit(harness.phases.implementation.max_iterations) == 4
        assert harness.review_policy.final_review_iterations == 3
        impl = harness.implementation_model
        direct = bench.direct_model_config(name, reasoning_budget_tokens=None, max_tokens=131072)
        turns = ModelTurns(Mock(config=harness))
        answer = 32768 if expected <= 131072 else 49152
        assert turns.feedback_response_tokens(
            impl, phase="STEP_REVIEW_PHASE", critical_reasoning=True
        ) == 2048 + 16384
        assert turns.feedback_response_tokens(
            impl, phase="FINAL_PROJECT_REVIEW_PHASE", critical_reasoning=True
        ) == min(impl.max_tokens, answer + 2048 + 16384)
        if part == "text":
            assert direct.max_tokens - 8192 >= answer
            assert turns.implementation_payload_tokens(critical_reasoning=True) - 16384 >= answer
        for model in (impl, direct):
            assert model.retry_attempts == 4
            assert model.count_input_tokens
            assert model.max_tokens == generation_limit(expected)
            assert model.reasoning_budget_tokens == preset["budget"] == 8192
            assert model.critical_reasoning_budget_tokens == 16384
            assert model.temperature == preset["temperature"]
            assert model.min_p == profile.min_p


def test_benchmark_limits_cannot_leak_to_app_or_be_relaxed_by_fixtures(tmp_path):
    defaults = json.dumps(DEFAULT_CONFIG)
    for task in TASKS:
        cfg = bench.benchmark_config(
            task, repo_root=tmp_path, workspace=tmp_path, docker_isolation=True,
            implementation_profile=next(iter(PUBLICATION)), feedback_profile=None,
            reasoning_budget_tokens=None, max_tokens=131072, feedback_response_max_tokens=2048,
            print_transcript=False, live_turn_max_chars=0)
        assert cfg["loop"]["max_approach_reattempts"] == 4
        assert all(p["max_iterations"] == 4 for p in cfg["phases"].values())
    assert json.dumps(DEFAULT_CONFIG) == defaults


@pytest.mark.parametrize("mode", ["single-shot", "harness"])
def test_submission_timeout_is_retained_and_never_retried_or_mixed(mode, tmp_path, monkeypatch):
    output = tmp_path / "results"
    argv = ["bench", "--mode", mode, "--tasks", str(Path("benchmarks/tasks.json").resolve()),
            "--limit", "2", "--output-dir", str(output), "--no-rebuild-agent-image", "--retain-completed"]
    monkeypatch.setattr(sys, "argv", argv)
    monkeypatch.setattr(bench, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(bench, "assert_benchmark_server_matches", Mock())
    counters = [{"generated_tokens": n, "generation_seconds": n / 2} for n in (0, 0, 0, 10)]
    monkeypatch.setattr(bench.metrics, "snapshot", Mock(side_effect=counters))
    # A file written before expiry is not a completed submission, even if the grader likes it.
    monkeypatch.setattr(bench, "grade_task", Mock(return_value=dict(grade="pass", score=1, validation_results=[])))
    solver = Mock(side_effect=[(rc, seconds, "output") + (({},) if mode == "single-shot" else ())
                              for rc, seconds in [(124, 5400), (0, 1)]])
    monkeypatch.setattr(bench, "run_harness" if mode == "harness" else "run_single_shot", solver)
    assert bench._main() == 0
    rows = json.loads((output / "results.json").read_text())["results"]
    assert [(r["returncode"], r["score"]) for r in rows] == [(124, 0), (0, 1)]
    assert rows[0]["grade"] == "fail"
    assert rows[0]["summary"]["final_status"] == "timeout"
    assert all(r["limits"] == {"task_timeout_seconds": 5400, "max_retries": 3} for r in rows)
    assert bench._main() == 0
    assert solver.call_count == 2
    assert all(call.kwargs["timeout_seconds"] == 5400 for call in solver.call_args_list)
    for seconds in (0, -1, 3600):
        monkeypatch.setattr(sys, "argv", argv + ["--task-timeout-seconds", str(seconds)])
        with pytest.raises(SystemExit):
            bench._main()
    assert solver.call_count == 2


def test_zero_shot_deadline_removes_only_the_affected_docker_worker(tmp_path, monkeypatch):
    monkeypatch.setenv("BENCHMARK_PRIVATE_NETWORK", "test")
    monkeypatch.setenv("AGENT_IMAGE", "worker")
    run = Mock(side_effect=[subprocess.TimeoutExpired("docker", 1), subprocess.CompletedProcess([], 0)])
    monkeypatch.setattr(bench.subprocess, "run", run)
    code, _, log, details = bench.run_single_shot(
        tmp_path, TASKS[0], implementation_profile=next(iter(PUBLICATION)),
        reasoning_budget_tokens=None, max_tokens=131072, timeout_seconds=1)
    launch, cleanup = run.call_args_list
    command = launch.args[0]
    assert 0 < launch.kwargs["timeout"] <= 1
    assert cleanup.args[0] == ["docker", "rm", "-f", command[command.index("--name") + 1]]
    assert code == 124 and "BENCHMARK_TIMEOUT" in log and details["finish_reason"] == "timeout"
    assert bench.final_benchmark_grade({"grading": "manual"}, code, "manual_review") == "delivery_fail"


def test_worker_cleanup_failure_blocks_the_next_submission(monkeypatch):
    monkeypatch.setattr(bench.subprocess, "run", Mock(return_value=subprocess.CompletedProcess([], 1)))
    monkeypatch.setattr(bench.subprocess, "check_output", Mock(side_effect=["", "still-running"]))
    bench._remove_timed_out_worker("already-removed")
    with pytest.raises(RuntimeError, match="Could not remove"):
        bench._remove_timed_out_worker("still-running")



@pytest.mark.parametrize("window,limit", [
    (8192, 4096), (65536, 32768), (98304, 65536), (114688, 65536),
    (131072, 65536), (262144, 131072), (1048576, 131072),
])
def test_generation_limit_reserves_room_for_input(window, limit):
    assert generation_limit(window) == limit
    assert limit <= window * 2 // 3


def test_only_implicit_budgets_shrink_with_the_response_limit():
    name = next(iter(PUBLICATION))
    model = bench.direct_model_config(name, reasoning_budget_tokens=None, max_tokens=8192)
    assert model.reasoning_budget_tokens == model.critical_reasoning_budget_tokens == 6144
    with pytest.raises(ValueError, match="smaller than max_tokens"):
        bench.direct_model_config(name, reasoning_budget_tokens=8192, max_tokens=8192)


def test_vision_profile_never_enlarges_a_custom_context_or_changes_text_settings(monkeypatch):
    monkeypatch.setenv("BENCHMARK_PART", "vision")
    for name, (key, _, _) in PUBLICATION.items():
        p = PRESETS[key]
        assert image_context(p["file"], 8192) == 8192
        assert resolve_profile(name).context_window == image_context(p["file"], p["context"])
    assert resolve_profile("qwen4-original").context_window == 196608
    assert resolve_profile("mistral5-nano").context_window == 65536
    assert image_context(PRESETS["24"]["file"], 98304) == 49152
    monkeypatch.setenv("BENCHMARK_PART", "text")
    assert resolve_profile("qwen4-original").context_window == 262144
    assert resolve_profile("mistral5-nano").context_window == 524288


def test_cutoff_keeps_the_whole_answer_and_does_not_mask_docker_errors(tmp_path, monkeypatch):
    monkeypatch.setenv("BENCHMARK_PRIVATE_NETWORK", "test")
    raw = "start" + "x" * 5000
    chat = Mock(return_value=dict(
        raw=raw, written=[], error="not JSON", finish_reason="length", usage={"completion_tokens": 8192}
    ))
    monkeypatch.setattr(bench, "isolated_chat", chat)
    options = dict(implementation_profile="qwen4-original", reasoning_budget_tokens=2048, max_tokens=8192)
    code, _, log, details = bench.run_single_shot(tmp_path, TASKS[0], **options)
    assert code != 0 and raw in log
    assert details["finish_reason"] == "length" and details["usage"]["completion_tokens"] == 8192
    chat.side_effect = subprocess.CalledProcessError(125, "docker")
    with pytest.raises(subprocess.CalledProcessError):
        bench.run_single_shot(tmp_path, TASKS[0], **options)


def test_compile_all_validation_programs():
    for task in TASKS:
        checks = task["post_validation_commands"]
        assert checks or task["manual_pass_criteria"]
        for check in checks:
            argv = check if isinstance(check, list) else check["cmd"]
            if argv[0] == "python" and "-c" in argv:
                compile(argv[argv.index("-c")+1], task["id"], "exec")
            if argv[0] == "bash":
                subprocess.run(["bash", "-n"], text=True, input=argv[2], check=True)


def test_exact_comparison_never_accepts_claims_or_extra_files(tmp_path):
    task = TASKS[0]
    wrong = tmp_path / "ANSWER.txt"
    wrong.write_text("The correct answer is 24")
    assert probe(tmp_path, task).returncode
    wrong.write_text("24\n")
    assert probe(tmp_path, task).returncode == 0
    (tmp_path / "another.txt").touch()
    assert probe(tmp_path, task).returncode
    state = tmp_path / ".agent_state"
    state.mkdir()
    (state / "summary.json").write_text('{"final_status":"resolved"}')
    assert bench.grade_task(tmp_path, {"grading": "automatic"})["grade"] == "fail"


def test_bad_batch_leaves_no_partial_one_shot_output(tmp_path):
    target = {"path": "out.txt", "content": "result"}
    for invalid in (None, {}, target, dict(target, path="../bad"), dict(target, path="out.txt/file")):
        with pytest.raises(ValueError):
            write_files(tmp_path, [target, invalid])
        assert not (tmp_path / "out.txt").exists()


def test_collecting_zero_tests_and_failing_own_tests_both_fail(tmp_path):
    task = dict(tests=True, grading="automatic", post_validation_commands=[["python", "-c", "pass"]])
    task["post_validation_commands"] = validators.commands_for(task)
    assert bench.grade_task(tmp_path, task)["grade"] == "fail"
    (tmp_path / "test_sample.py").write_text("import pytest\ndef test_skip(): pytest.skip()")
    assert bench.grade_task(tmp_path, task)["grade"] == "fail"
    (tmp_path / "test_sample.py").write_text("def test_sum(): assert 2 + 2 == 5")
    assert bench.grade_task(tmp_path, task)["grade"] == "fail"
    (tmp_path / "test_sample.py").write_text("def test_sum(): assert 2 + 2 == 4")
    assert bench.grade_task(tmp_path, task)["grade"] == "pass"


def test_immutable_test_replay_catches_removed_regression(tmp_path):
    task = next(t for t in TASKS if t.get("original_tests"))
    bench.seed_workspace(tmp_path, task)
    (tmp_path / "test_calc.py").write_text("")
    assert probe(tmp_path, task).returncode
    (tmp_path / "calc.py").write_text("from statistics import median")
    assert probe(tmp_path, task).returncode == 0


def test_generated_repository_has_visible_entry_and_rejects_float_error(tmp_path):
    task = scenario(tmp_path, "windows")
    assert len(list((tmp_path / "partners").glob("*.py"))) == 2048
    prompt = bench.single_shot_prompt(task, tmp_path)
    assert "def segment" in prompt and "def lookup" in prompt and "p0000.py" in prompt
    assert "rng.sample" not in prompt
    assert probe(tmp_path, task).returncode
    (tmp_path / "windows.py").write_text("def segment(value, width): return value // width")
    assert probe(tmp_path, task).returncode == 0
    protected = fixtures.protected_inputs(tmp_path, task)
    assert len(protected) == 2048
    with (tmp_path / "partners/p0000.py").open("a") as f:
        f.write("# extraneous edit")
    minimal = dict(task, post_validation_commands=[task["post_validation_commands"][-1]])
    assert bench.grade_task(tmp_path, minimal, protected=protected)["grade"] == "fail"


def test_wraparound_probe_runs_long_enough_to_detect_stale_baseline(tmp_path):
    task = scenario(tmp_path, "counter")
    assert probe(tmp_path, task).returncode
    src = tmp_path / "counter.py"
    src.write_text(src.read_text().replace("serial - self.last", "(serial - self.last) & 65535"))
    assert probe(tmp_path, task).returncode == 0


def test_sql_uses_nulls_ties_and_cross_department_reports(tmp_path):
    task = scenario(tmp_path, "salaries")
    sql = tmp_path / "report.sql"
    sql.write_text("SELECT name FROM employees")
    assert probe(tmp_path, task).returncode
    sql.write_text("""WITH ranks AS (
        SELECT *, row_number() OVER (PARTITION BY dept ORDER BY salary DESC,id) d,
        row_number() OVER (PARTITION BY manager_id ORDER BY salary DESC,id) r FROM employees)
        SELECT a.dept,a.name,b.name,c.name FROM ranks a
        LEFT JOIN employees b ON b.id=a.manager_id
        LEFT JOIN ranks c ON c.manager_id=b.id AND c.r=3 WHERE a.d=2 ORDER BY a.dept""")
    assert probe(tmp_path, task).returncode == 0


def test_visual_input_and_physics_tolerance(tmp_path):
    task = scenario(tmp_path, "forces")
    assert (tmp_path / task["image"]).read_bytes().startswith(b"\x89PNG")
    assert "180" not in bench.single_shot_prompt(task, tmp_path)
    motion = tmp_path / "motion.json"
    motion.write_text('{"acceleration":1.91,"tension":82.8}')
    assert probe(tmp_path, task).returncode == 0
    motion.write_text('{"acceleration":1.91,"tension":-82.8}')
    assert probe(tmp_path, task).returncode


def test_blind_visual_review_can_load_local_three_and_capture_motion(tmp_path):
    task = scenario(tmp_path, "city")
    assert "vendor/three.module.js" in task["prompt"]
    (tmp_path / "index.html").write_text("""<body><script type="module">
        import * as T from './vendor/three.module.js';
        const renderer = new T.WebGLRenderer(), scene = new T.Scene();
        document.body.appendChild(renderer.domElement);
        const lens = new T.PerspectiveCamera(60, 2, 0.1, 50);
        lens.position.z = 4;
        const box = new T.Mesh(new T.BoxGeometry(), new T.MeshNormalMaterial());
        scene.add(box);
        renderer.setAnimationLoop(t => {box.rotation.y=t/900; renderer.render(scene, lens)});
    </script>""")
    result = probe(tmp_path, task)
    assert result.returncode == 0, result.stderr
    first, later = [(tmp_path / name).read_bytes() for name in ("review-city.png", "review-city-later.png")]
    assert first != later and first[16:24].hex() == "00000500000002d0"
    assert bench.grade_task(tmp_path, task)["grade"] == "manual_review"


def test_refactor_and_speed_check_test_behavior_not_keywords(tmp_path):
    task = scenario(tmp_path, "bills")
    assert probe(tmp_path, task).returncode == 0
    assert "159:" in bench.single_shot_prompt(task, tmp_path)
    (tmp_path / "charges.py").write_text("def bills(rows): return []")
    assert probe(tmp_path, task).returncode
    task = scenario(tmp_path, "performance")
    assert probe(tmp_path, task).returncode
    (tmp_path / "join.py").write_text("""def totals(keys, events):
    d = {}
    for k, v in events:
        d[k] = d.get(k, 0) + v
    return [d.get(k, 0) for k in keys]
""")
    assert probe(tmp_path, task).returncode == 0


def test_checkout_example_reproduces_without_exposing_the_rubric(tmp_path):
    task = next(t for t in TASKS if t.get("fixture") == "checkout")
    bench.seed_workspace(tmp_path, task)
    prompt = bench.single_shot_prompt(task, tmp_path)
    assert "def basket()" in prompt and "def _resolve(" in prompt
    assert not any(criterion in prompt for criterion in task["manual_pass_criteria"])
    example = subprocess.check_output(["python", "-B", "pricing.py"], cwd=tmp_path, text=True)
    assert example.splitlines() == ["Before sign-in: 6000", "After sign-in: 6000", "After reload: 5300"]
    assert probe(tmp_path, task).returncode != 0


def test_checkout_diagnosis_requires_blind_review_and_preserved_source(tmp_path, monkeypatch):
    task = next(t for t in TASKS if t.get("fixture") == "checkout")
    monkeypatch.setattr(bench, "REPO_ROOT", tmp_path)
    workspace = tmp_path / "workspaces/benchmarks/checkout"
    bench.seed_workspace(workspace, task)
    protected = fixtures.protected_inputs(workspace, task)
    assert set(protected) == {"pricing.py", "memo.py"}
    (workspace / "DIAGNOSIS.md").write_text("A submission for the reviewer.")
    grade = bench.grade_task(workspace, task, protected=protected)
    assert grade["grade"] == "manual_review" and grade["score"] is None
    row = dict(workspace=str(workspace), implementation_profile="solver", returncode=0,
               grade=grade["grade"], score=None, post_validation=grade["validation_results"])
    review_results.validate_raw(row, task)
    key = review_results.export(tmp_path, row, task)
    card = json.loads((tmp_path / "review" / key / "card.json").read_text())
    assert set(card["files"]) == {*protected, "DIAGNOSIS.md"}
    assert card["criteria"] == task["manual_pass_criteria"]
    assert "solver" not in json.dumps(card)
    review = dict(reviewer="independent", criteria=[1, 1, 1, 0, 1],
                  evidence=["Cause traced", "Totals verified", "Test given", "Cause buried", "Clear trace"])
    review_results.apply_review(row, task, review)
    assert row["grade"] == "manual_fail" and row["score"] == pytest.approx(.8)
    (workspace / "memo.py").write_text("# edited")
    changed = bench.grade_task(workspace, task, protected=protected)
    row["post_validation"] = changed["validation_results"]
    with pytest.raises(ValueError, match="Failed execution checks"):
        review_results.apply_review(row, task, dict(review, criteria=[1] * 5))


def test_rollout_scores_the_artifacts_not_claims(tmp_path):
    task = scenario(tmp_path, "site_checks")
    for i, line in enumerate(task["prompt"].splitlines()[1:], 1):
        path = tmp_path / "sites" / f"{i:02}.json"
        data = json.loads(path.read_text())
        data.update(quota=data["quota"] + int(line.split("by ")[1].split(";")[0]),
                    enabled=line.endswith("true."))
        path.write_text(json.dumps(data))
        if i in (37, 38, 39, 40):
            grade = bench.grade_task(tmp_path, task)
            assert grade["score"] == pytest.approx(i / 40 * (.1 if i < 38 else 1))
            assert (grade["grade"] == "pass") == (i == 40)


def test_engine_counts_all_turns_and_rejects_resets(monkeypatch):
    monkeypatch.setenv("BENCHMARK_METRICS_CONTAINER", "exclusive")
    monkeypatch.setattr(subprocess, "check_output", Mock(return_value=
        "llamacpp:tokens_predicted_total 150\nllamacpp:tokens_predicted_seconds_total 5.5\n"))
    sample = metrics.snapshot(8191)
    previous = dict(generated_tokens=50, generation_seconds=1.5)
    assert metrics.difference(previous, sample, 10) == dict(
        generated_tokens=100, generation_seconds=4, tokens_per_second=25, wall_tokens_per_second=10)
    with pytest.raises(RuntimeError):
        metrics.difference(sample, previous, 10)


def test_vision_and_text_roll_up_without_averaging_per_call_rates(monkeypatch):
    name = "gemma4-e4b-qat-mtp"
    rows = []
    for part, count, seconds in [("vision", 100, 10), ("text", 60, 2)]:
        monkeypatch.setenv("BENCHMARK_PART", part)
        limit = bench.profile_safe_max_tokens(resolve_profile(name), 131072)
        rows.append(dict(implementation_profile=name, grade="pass", score=1,
                         requested_max_tokens=131072, max_tokens=limit,
                         metrics=dict(generated_tokens=count, generation_seconds=seconds)))
    table = bench.summary_table(rows)
    assert table.count(name) == 1
    assert "32768/65536" in table and "160 | 13.33" in table

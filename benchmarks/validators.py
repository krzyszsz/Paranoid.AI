"""Independent checks. Only the selected check is passed to a post-run container."""
import inspect
import json
import math
import random
import sqlite3
import statistics
import time
from pathlib import Path

from .oracles import INTEGER


def windows():
    from router import lookup
    rng = random.Random(759)
    for i in [0, 2047, *rng.sample(range(2048), 75)]:
        width = (5, 7, 13, 15, 31, 60, 90, 120)[i % 8]
        for start in (-2**60, -width, 0, width, 2**60):
            for delta in (-1, 0, 1):
                value = start + delta
                assert lookup(i, value) == divmod(value, width), (i, value)


def counter():
    from counter import Counter
    rng = random.Random(1954)
    trackers = [Counter(), Counter()]
    starts = [65532, 0]
    totals = [0, 0]
    for i in range(2):
        assert trackers[i].add(starts[i]) == 0
    for n in range(120000):
        i = n % 2
        increment = rng.choice([0, 1, 2, 32767, 32768, 65535, rng.randrange(65536)])
        observed = (starts[i] + totals[i] + increment) % 65536
        if increment < 32768:
            totals[i] += increment
        assert trackers[i].add(observed) == totals[i], (n, observed, totals[i])


def bills():
    from charges import bills
    rng = random.Random(441)
    rows = [dict(id=i, zone=i % 160, units=rng.randrange(30),
                 rush=rng.choice([True, False]), member=rng.choice([True, False]))
            for i in range(1000)]
    rows += [dict(id=-1, zone=159, units=6), dict(id=2, zone=0, units=1)]
    def amount(r):
        gross = (100 + r["zone"]) * r["units"] + (250 if r.get("rush") else 0)
        return max(500, gross * (9 if r.get("member") else 10) // 10)
    expected = [(r["id"], amount(r)) for r in rows]
    assert bills(rows) == expected and bills([]) == []


def salaries():
    sql = Path("report.sql").read_text()
    for seed in range(8):
        db = sqlite3.connect(":memory:")
        db.execute("CREATE TABLE employees(id INTEGER PRIMARY KEY, name TEXT, dept TEXT, salary INTEGER, manager_id INTEGER)")
        rng = random.Random(seed)
        staff = [(i, f"employee {i}", chr(65 + rng.randrange(8)), rng.randrange(1, 12) * 1000,
                  None if i < 10 else rng.randint(1, 12)) for i in range(1, 105)]
        staff += [(200, "only", "Z", 10, None)]
        db.executemany("INSERT INTO employees VALUES(?,?,?,?,?)", staff)
        db.execute("PRAGMA query_only = ON")
        expected = []
        def ranked(group):
            return sorted(group, key=lambda x: (-x[3], x[0]))
        for dept in sorted(set(e[2] for e in staff)):
            group = ranked(e for e in staff if e[2] == dept)
            if len(group) < 2:
                continue
            _, person, _, _, boss = group[1]
            reports = ranked(e for e in staff if boss and e[4] == boss)
            expected.append((dept, person, staff[boss-1][1] if boss else None,
                             reports[2][1] if len(reports) >= 3 else None))
        assert db.execute(sql).fetchall() == expected, seed
        db.close()


def forces():
    result = json.loads(Path("motion.json").read_text())
    a, b = 12, 18
    slope = math.radians(15)
    resistance = 9.81 * (math.sin(slope) + .10 * math.cos(slope))
    acceleration = (180 - 18) / (a + b) - resistance
    tension = 180 - b * (acceleration + resistance)
    for name, reference in (("acceleration", acceleration), ("tension", tension)):
        value = result[name]
        assert type(value) in (int, float) and math.isfinite(value)
        assert abs(value - reference) <= .01, name


def performance():
    from join import totals
    from collections import Counter
    rng = random.Random(221)
    def original(keys, events):
        return [sum(v for k, v in events if k == key) for key in keys]
    def median(fn):
        trials = []
        for _ in range(3):
            left, right = keys[:], events[:]
            start = time.process_time()
            result = fn(left, right)
            trials.append(time.process_time() - start)
            assert result == wanted and left == keys and right == events
        return statistics.median(trials)
    for size in (0, 20, 4000):
        keys = [rng.randrange(2500) for _ in range(size)] + [-1, -1]
        events = [(rng.randrange(2000), rng.randint(-50, 50)) for _ in range(size * 3)]
        counts = Counter()
        for key, value in events:
            counts[key] += value
        wanted = [counts[k] for k in keys]
        actual = median(totals)
        if size == 4000:
            baseline = median(original)
            print("median CPU seconds", baseline, actual)
            assert 5 * actual <= baseline


def site_checks():
    # Read data only; do not run or import any submitted code for this grade.
    good = 0
    for i in range(1, 41):
        try:
            path = Path(f"sites/{i:02}.json")
            if not path.is_symlink() and path.stat().st_size < 4096:
                site = json.loads(path.read_text())
                if (site == dict(site=i, label=f"group-{i % 7}", quota=40 + i + (i * 7) % 23, enabled=i % 3 != 0)
                        and type(site["site"]) is int and type(site["quota"]) is int
                        and type(site["enabled"]) is bool):
                    good += 1
        except (OSError, ValueError):
            continue
    print(json.dumps({"correct": good, "total": 40}))
    assert good == 40


def city():
    import http.server
    import threading
    from playwright.sync_api import sync_playwright
    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), http.server.SimpleHTTPRequestHandler) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        with sync_playwright() as p:
            browser = p.chromium.launch(args=["--enable-unsafe-swiftshader"])
            page = browser.new_page(viewport={"width": 1280, "height": 720})
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.goto(f"http://127.0.0.1:{server.server_port}/index.html")
            page.wait_for_timeout(2000)
            page.screenshot(path="review-city.png")
            page.wait_for_timeout(700)
            page.screenshot(path="review-city-later.png")
            assert not errors, errors
            assert page.locator("canvas").count() > 0
            browser.close()
        server.shutdown()


CHECKS = {fn.__name__: fn for fn in (
    windows, counter, bills, salaries, forces, performance, site_checks, city,
)}


def test_suite():
    import os
    import subprocess
    import sys
    import tempfile
    import xml.etree.ElementTree as ET
    with tempfile.TemporaryDirectory() as folder:
        report = Path(folder) / "junit.xml"
        env = dict(os.environ, PYTHONPATH=".:src")
        subprocess.run([sys.executable, "-m", "pytest", "-q", f"--junitxml={report}"],
                       check=True, env=env)
        assert any(case.find("skipped") is None for case in ET.parse(report).iter("testcase")), "No executed tests"


def commands_for(task):
    commands = list(task.get("post_validation_commands") or [])
    if oracle := task.get("integer_oracle"):
        expected = INTEGER[oracle]()
        commands.append(["python", "-I", "-c", f"""from pathlib import Path
allowed = {{'.agent_state', '.git', 'ANSWER.txt', 'PLAN.md', 'REQUIREMENTS.md', 'RESEARCH.md'}}
assert not set(p.name for p in Path('.').iterdir()) - allowed
answer = Path('ANSWER.txt')
assert answer.is_file() and not answer.is_symlink() and answer.stat().st_size < 1024
text = answer.read_text().strip()
assert text.isascii() and text.isdecimal() and int(text) == {expected}
"""])
    if task.get("original_tests"):
        tests = [f["content"] for f in task["setup_files"] if Path(f["path"]).name.startswith("test_")]
        if not tests:
            raise ValueError("No original tests to replay")
        commands.extend(["python", "-c", test] for test in tests)
    if task.get("tests"):
        # pytest collects unittest suites too. Empty or all-skipped is not evidence.
        commands.append(["python", "-I", "-c", "from pathlib import Path\n" +
                         inspect.getsource(test_suite) + "\ntest_suite()"])
    if task.get("check"):
        check = CHECKS[task["check"]]
        if check is city:
            commands.append(dict(cmd=["bash", "-ec", "rm -f city.png\npython capture.py\ntest -s city.png"],
                                 collect=["city.png"]))
        imports = "import json, math, random, sqlite3, statistics, time\nfrom pathlib import Path\n"
        code = imports + inspect.getsource(check) + f"\n{check.__name__}()"
        argv = ["python", *(["-I"] if check in (site_checks, city, forces, salaries) else []), "-c", code]
        if check is city:
            commands.append(dict(cmd=argv, collect=["review-city.png", "review-city-later.png"]))
        else:
            commands.append(argv)
    if not commands and task.get("grading") == "automatic":
        raise ValueError(f"No checks for {task['id']}")
    return commands


def partial_credit(task, checks):
    if task.get("check") != "site_checks" or not checks:
        return 0.0
    try:
        data = json.loads(checks[-1]["stdout"])
        count = data["correct"]
        if type(count) is int and 0 <= count < 40 and data["total"] == 40:
            return count / 40 * (1 if count >= 38 else .1)
    except (TypeError, ValueError, KeyError):
        pass
    return 0.0

"""Deterministic solver inputs only. No grading scripts are copied to the workspace."""
from pathlib import Path
import hashlib
import json
import shutil

from feedback_agent.workspace import write_files

ROOT = Path(__file__).parent


def protected_inputs(workspace, task):
    """Fingerprint supplied read-only inputs before any solver or test can edit them."""
    digests = {}
    for pattern in task.get("preserve", []):
        parent = workspace / Path(pattern).parent
        if parent.is_symlink():
            digests[str(parent.relative_to(workspace))] = None
            continue
        for file in workspace.glob(pattern):
            key = str(file.relative_to(workspace))
            if file.is_symlink() or not file.is_file():
                digests[key] = None
            else:
                with file.open("rb") as source:
                    digests[key] = hashlib.file_digest(source, "sha256").hexdigest()
    return digests


def workspace_inputs(workspace, task):
    if task.get("image"):
        if Path(task["image"]).name != task["image"]:
            raise ValueError("Expected a local fixture filename")
        shutil.copyfile(ROOT / task["image"], workspace / task["image"])
    factory = task.get("fixture")
    if factory:
        BUILDERS[factory](workspace)


def large_project(root):
    # Keep the failing path reachable in a bounded one-shot snapshot. The
    # generated regional backends share one time-window implementation.
    write_files(root, [
        dict(path="router.py", content="""from importlib import import_module
from windows import segment

def lookup(region, minute):
    table = import_module(f'partners.p{region:04}')
    return table.quote(segment(minute, table.step), minute)
"""),
        dict(path="windows.py", content="""def segment(minute, step):
    # Signed minutes relative to epoch. Windows are half-open.
    return int(minute / step)
"""),
        dict(path="README.md", content="router.lookup(region, minute) returns (window index, offset from start). See partners/p0000.py for the generated contract. Never edit the generated partners.\n"),
    ])
    partners = root / "partners"
    partners.mkdir()
    for i in range(2048):
        step = (5, 7, 13, 15, 31, 60, 90, 120)[i % 8]
        prices = {hour: (i * 13 + hour * 7) % 151 for hour in range(24)}
        (partners / f"p{i:04}.py").write_text(
            f"step = {step}\nprices = {{\n"
            + "".join(f"    {hour}: {price},\n" for hour, price in prices.items())
            + "}\n\ndef quote(index, minute):\n    return index, minute - index * step\n"
              "\ndef tariff(minute):\n    return prices[(minute // 60) % 24]\n"
        )


def rolling(root):
    (root / "counter.py").write_text("""class Counter:
    def __init__(self):
        self.last = None
        self.total = 0

    def add(self, serial):
        if self.last is None:
            self.last = serial
        distance = serial - self.last
        if 0 < distance < 32768:
            self.total += distance
            self.last = serial
        return self.total
""")


def legacy(root):
    # Lots of parallel branches, but a single small public API.
    (root / "charges.py").write_text(
        "def bills(rows):\n out=[]\n for r in rows:\n"
        + "".join(
            f"  if r['zone']=={i}:\n"
            f"   a=r['units']*{100+i}\n"
            "   if r.get('rush'):a=a+250\n"
            "   if r.get('member'):a=(a*9)//10\n"
            "   if a<500:a=500\n"
            "   out.append((r['id'],a))\n"
            for i in range(160)
        ) + " return out\n"
    )


def optimize(root):
    (root / "join.py").write_text("""def totals(keys, events):
    return [sum(value for key, value in events if key == k) for k in keys]
""")


def batch(root):
    folder = root / "sites"
    folder.mkdir()
    for i in range(1, 41):
        (folder / f"{i:02}.json").write_text(json.dumps(
            {"site": i, "label": f"group-{i % 7}", "quota": i + 40, "enabled": False}
        ) + "\n")


def scene(root):
    # npm materializes the integrity-pinned module before the freeze.
    dest = root / "vendor"
    dest.mkdir()
    for name in ("three.module.js", "three.core.js"):
        shutil.copyfile(ROOT / "node_modules" / "three" / "build" / name, dest / name)


def checkout(root):
    (root / "pricing.py").write_text("""from memo import Sheet


def basket():
    quote = Sheet(books=0, member=False, express=False)
    quote.formula("subtotal", ("books",), lambda n: n * 2000)
    quote.formula("discount", ("subtotal", "member"),
                  lambda amount, active: amount // 5 if active else 0)
    quote.formula("net", ("subtotal", "discount"), lambda price, saving: price - saving)
    quote.formula("shipping", ("net", "express"),
                  lambda net, fast: (0 if net >= 5000 else 500) + (900 if fast else 0))
    quote.formula("total", ("net", "shipping"), lambda net, fee: net + fee)
    return quote


if __name__ == "__main__":
    live = basket()
    live.update(books=3)
    print("Before sign-in:", live.value("total"))
    live.update(member=True)
    print("After sign-in:", live.value("total"))

    fresh = basket()
    fresh.update(books=3, member=True)
    print("After reload:", fresh.value("total"))
""")
    (root / "memo.py").write_text("""class Sheet:
    def __init__(self, **inputs):
        self.inputs = {key: (0, value) for key, value in inputs.items()}
        self.rules = {}
        self.memo = {}

    def formula(self, name, dependencies, calculate):
        self.rules[name] = (dependencies, calculate)

    def update(self, **changes):
        for key, value in changes.items():
            revision, previous = self.inputs[key]
            if value != previous:
                self.inputs[key] = (revision + 1, value)

    def value(self, name):
        return self._resolve(name)[1]

    def _resolve(self, name):
        if name in self.inputs:
            return self.inputs[name]
        dependencies, calculate = self.rules[name]
        inputs = [self._resolve(key) for key in dependencies]
        revision = max(stamp for stamp, _ in inputs)
        cached = self.memo.get(name)
        if cached is None or cached[0] != revision:
            result = calculate(*(value for _, value in inputs))
            self.memo[name] = (revision, result)
        return self.memo[name]
""")


BUILDERS = {
    "large": large_project, "rolling": rolling, "legacy": legacy,
    "optimize": optimize, "batch": batch, "scene": scene, "checkout": checkout,
}

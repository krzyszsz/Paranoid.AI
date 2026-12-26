from __future__ import annotations

from dataclasses import dataclass, asdict, replace
import argparse
import json
import os
from pathlib import Path
import shlex

from feedback_agent.config import DEFAULT_REASONING_BUDGET
from paranoid_ai.catalog import (
    DRAFT_FILES, PRESETS, cache_type, drafts, effort_args, image_context, min_p, projector, thinking_level,
)


@dataclass(frozen=True)
class ModelProfile:
    name: str
    role: str
    repo_id: str
    local_dir: str
    model_file: str
    draft_file: str | None
    mmproj_file: str | None
    container_name: str
    port: int
    context_window: int
    memory_limit: str
    memory_reservation: str
    temperature: float
    top_p: float | None
    top_k: int | None
    reasoning_mode: str
    reasoning_format: str
    reasoning_budget_tokens: int
    spec_type: str
    spec_draft_n_max: int
    notes: str
    server_extra_args: str = ""
    min_p: float | None = 0.0
    presence_penalty: float | None = 0.0
    repeat_penalty: float | None = 1.0
    system_prompt_as_user: bool = False

    @property
    def model_path(self) -> str:
        return str(Path(self.local_dir) / self.model_file)

    @property
    def draft_path(self) -> str:
        if not self.draft_file:
            return ""
        return str(Path(self.local_dir) / self.draft_file)

    @property
    def mmproj_path(self) -> str:
        if not self.mmproj_file:
            return ""
        return str(Path(self.local_dir) / self.mmproj_file)


# Only these models participate in publication. Use the same preset source as
# the UI, including the quant, temperature, per-request budget and draft head.
PUBLICATION = {
    "gemma4-e4b-qat-mtp": ("ultra-small-simple", 8196, "agentic-gemma4-e4b-server"),
    "gemma4-12b-qat-mtp": ("Gemma12", 8198, "agentic-gemma4-12b-mtp-server"),
    "gemma4-31b-qat-mtp": ("Gemma", 8162, "agentic-gemma4-31b-mtp-server"),
    "muse-glimmer-1.5-30b-qad": ("Glimmer", 8195, "agentic-glimmer-15-server"),
    "qwen4-swift-quasar": ("48", 8192, "agentic-qwen4-swift-quasar-server"),
    "qwen4-original": ("Original", 8191, "agentic-qwen4-original-server"),
    "qwen4-heretic-v3": ("Heretic", 8189, "agentic-qwen4-heretic-server"),
    "qwen3.8-27b": ("Qwen38", 8177, "agentic-qwen38-27b-server"),
    "mistral5-nano": ("Nano", 8197, "agentic-mistral5-nano-server"),
}


def from_preset(name: str, key: str, port: int, container: str) -> ModelProfile:
    p = PRESETS[key]
    file = p["file"]
    spec = "draft-dflash" if p.get("dflash") else "draft-mtp" if p["mtp"] else ""
    precision = cache_type(file)
    args = shlex.join(["--cache-type-k", precision, "--cache-type-v", precision, *effort_args(thinking_level(p))])
    if p.get("lazy"):
        args += " --load-mode mmap --lazy-mode on --ctx-checkpoints 2"
    if p.get("dflash"):
        args += " --spec-draft-ngl 999"
    limit = min(46, p.get("memory", 48))
    return ModelProfile(
        name=name, role="solver", repo_id=p["repo"],
        local_dir=str(Path.home() / "models" / name),
        model_file=file, draft_file=DRAFT_FILES.get(file), mmproj_file=projector(file)[1],
        container_name=container, port=port, context_window=p["context"],
        memory_limit=f"{limit}g", memory_reservation=f"{limit}g",
        temperature=p["temperature"], top_p=p.get("top_p", 0.95),
        top_k=p.get("top_k", 20), min_p=min_p(file),
        reasoning_mode="on", reasoning_format="deepseek",
        reasoning_budget_tokens=p["budget"], spec_type=spec,
        spec_draft_n_max=drafts(p) if spec else 0,
        server_extra_args=args, notes=p["label"],
    )


MODEL_PROFILES = {
    name: from_preset(name, *entry) for name, entry in PUBLICATION.items()
}

# Non-publication profiles remain addressable by existing developer tools.
MODEL_PROFILES.update({
    "gemma4-26b-qat-xl": ModelProfile(
        name="gemma4-26b-qat-xl",
        role="weak_fast",
        repo_id="unsloth/gemma-4-26B-A4B-it-qat-GGUF",
        local_dir=str(Path.home() / "models" / "gemma4-26b-qat-xl"),
        model_file="gemma-4-26B-A4B-it-qat-UD-Q4_K_XL.gguf",
        draft_file="MTP/mtp-gemma-4-26B-A4B-it-Q4_0.gguf",
        mmproj_file=None,
        container_name="agentic-gemma4-26b-qat-xl",
        port=8194,
        context_window=131072,
        memory_limit="46g",
        memory_reservation="36g",
        temperature=1.0,
        top_p=0.95,
        top_k=64,
        reasoning_mode="on",
        reasoning_format="deepseek",
        reasoning_budget_tokens=DEFAULT_REASONING_BUDGET,
        spec_type="draft-mtp",
        spec_draft_n_max=4,
        notes="Fast MoE Gemma 4 QAT target with local MTP draft head.",
    ),
})
MODEL_PROFILES["qwen4-original-quasar"] = replace(
    MODEL_PROFILES["qwen4-swift-quasar"],
    name="qwen4-original-quasar", port=8193, container_name="agentic-qwen4-original-quasar-server",
    repo_id="QUASAR-QAT/Qwen4-35B-A3B-GGUF",
    local_dir=str(Path.home() / "models/qwen4-original-quasar"),
    model_file="Qwen4-35B-A3B-QUASAR-Q4_K_XL-00001-of-00002.gguf",
    mmproj_file=None, notes="Original QUASAR Q4",
)
MODEL_PROFILES["huihui-qwen3.8-27b-abliterated"] = replace(
    MODEL_PROFILES["qwen3.8-27b"],
    name="huihui-qwen3.8-27b-abliterated", port=8178, container_name="agentic-huihui-qwen38-27b-server",
    repo_id="huihui-ai/Huihui-Qwen3.8-27B-abliterated-GGUF",
    local_dir="/mnt/hf/models/huihui-qwen3.8-27b-abliterated-gguf",
    model_file="Huihui-Qwen3.8-27B-abliterated-UD-Q4_K_XL.gguf",
    mmproj_file=None, notes="Huihui Qwen3.8",
)


def resolve_profile(name: str) -> ModelProfile:
    key = name
    try:
        profile = MODEL_PROFILES[key]
        if os.getenv("BENCHMARK_PART") == "vision":
            return replace(profile, context_window=image_context(profile.model_file, profile.context_window))
        return profile
    except KeyError as exc:
        known = ", ".join(sorted(MODEL_PROFILES))
        raise SystemExit(
            f"Unknown model profile '{name}'. Known profiles: {known}"
        ) from exc


def profile_to_env(profile: ModelProfile) -> dict[str, str]:
    preset = PRESETS[PUBLICATION[profile.name][0]] if profile.name in PUBLICATION else {}
    return {
        "PROFILE_UBATCH": str(preset.get("batch", 256)),
        "PROFILE_CACHE_MIB": str(preset.get("cache", 1024)),
        "PROFILE_MIN_P": str(profile.min_p),
        "PROFILE_TOP_K": str(profile.top_k),
        "PROFILE_TOP_P": str(profile.top_p),
        "PROFILE_TEMP": str(profile.temperature),
        "MODEL_PROFILE": profile.name,
        "MODEL_REPO_ID": profile.repo_id,
        "MODEL_LOCAL_DIR": profile.local_dir,
        "MODEL_FILE": profile.model_file,
        "MODEL_DRAFT_FILE": profile.draft_file or "",
        "MMPROJ_FILE": profile.mmproj_file or "",
        "MODEL_PATH": profile.model_path,
        "MODEL_DRAFT_PATH": profile.draft_path,
        "MMPROJ_PATH": profile.mmproj_path,
        "CONTAINER": profile.container_name,
        "PORT": str(profile.port),
        "PUBLISH_PORT": str(profile.port),
        "CTX_SIZE": str(profile.context_window),
        "MEM_LIMIT": profile.memory_limit,
        "MEMORY_SWAP": profile.memory_limit,
        "MEM_RESERVATION": profile.memory_reservation,
        "REASONING_MODE": profile.reasoning_mode,
        "REASONING_FORMAT": profile.reasoning_format,
        "REASONING_BUDGET": str(profile.reasoning_budget_tokens),
        "SPEC_TYPE": profile.spec_type,
        "SPEC_DRAFT_N_MAX": str(profile.spec_draft_n_max),
        "PROFILE_LLAMA_EXTRA_ARGS": profile.server_extra_args,
    }


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Inspect or export local model profile metadata."
    )
    parser.add_argument("command", choices=["list", "json", "env"])
    parser.add_argument("profile", nargs="?", default="qwen4-swift-quasar")
    args = parser.parse_args()

    if args.command == "list":
        print(
            json.dumps(
                {name: asdict(profile) for name, profile in MODEL_PROFILES.items()},
                indent=2,
            )
        )
        return 0

    profile = resolve_profile(args.profile)
    if args.command == "json":
        print(json.dumps(asdict(profile), indent=2))
        return 0

    for key, value in profile_to_env(profile).items():
        print(f"export {key}={shlex.quote(value)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

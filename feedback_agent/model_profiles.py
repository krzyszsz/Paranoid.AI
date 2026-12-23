from __future__ import annotations

from dataclasses import dataclass, asdict, replace
import argparse
import json
from pathlib import Path
import shlex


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


MODEL_PROFILES: dict[str, ModelProfile] = {
    "qwen4-heretic-v3": ModelProfile(
        name="qwen4-heretic-v3",
        role="moe",
        repo_id="OS-Software/Qwen4-35B-A3B-Uncensored-Heretic-v3-GGUF",
        local_dir=str(Path.home() / "models/qwen4-heretic-v3"),
        model_file="Qwen4-35B-A3B-Uncensored-Heretic-v3-UD-Q4_K_XL-00001-of-00002.gguf",
        draft_file=None,
        mmproj_file=None,
        container_name="agentic-qwen4-heretic-server",
        port=8189,
        context_window=65536,
        memory_limit="46g",
        memory_reservation="36g",
        temperature=1.0,
        top_p=0.95,
        top_k=20,
        reasoning_mode="on",
        reasoning_format="deepseek",
        reasoning_budget_tokens=4096,
        spec_type="",
        spec_draft_n_max=0,
        notes="UD-Q4_K_XL with matching n-gram shard. Use the isolated Qwen4 launcher.",
    ),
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
        reasoning_budget_tokens=4096,
        spec_type="draft-mtp",
        spec_draft_n_max=4,
        notes="Fast MoE Gemma 4 QAT target with local MTP draft head.",
    ),
    "gemma4-31b-qat-mtp": ModelProfile(
        name="gemma4-31b-qat-mtp",
        role="strong_dense",
        repo_id="unsloth/gemma-4-31B-it-qat-GGUF",
        local_dir="/mnt/hf/models/gemma4-31b-it-qat-gguf",
        model_file="gemma-4-31B-it-qat-UD-Q4_K_XL.gguf",
        draft_file="MTP/gemma-4-31B-it-Q4_0-MTP.gguf",
        mmproj_file=None,
        container_name="agentic-gemma4-31b-mtp-server",
        port=8162,
        context_window=131072,
        memory_limit="46g",
        memory_reservation="36g",
        temperature=1.0,
        top_p=0.95,
        top_k=64,
        reasoning_mode="on",
        reasoning_format="deepseek",
        reasoning_budget_tokens=4096,
        spec_type="draft-mtp",
        spec_draft_n_max=4,
        notes="Stronger dense Gemma 4 QAT target with local MTP draft head.",
    ),
    "qwen3.8-27b": ModelProfile(
        name="qwen3.8-27b",
        role="strong_dense",
        repo_id="unsloth/Qwen3.8-27B-GGUF",
        local_dir="/mnt/hf/models/qwen3.8-27b-gguf",
        model_file="Qwen3.8-27B-UD-Q4_K_XL.gguf",
        draft_file=None,
        mmproj_file=None,
        container_name="agentic-qwen38-27b-server",
        port=8177,
        context_window=262144,
        memory_limit="46g",
        memory_reservation="36g",
        temperature=1.0,
        top_p=0.95,
        top_k=20,
        reasoning_mode="on",
        reasoning_format="deepseek",
        reasoning_budget_tokens=8192,
        spec_type="draft-mtp",
        spec_draft_n_max=2,
        notes=(
            "Qwen3.8 27B Unsloth Dynamic V3.0 UD-Q4_K_XL GGUF profile with "
            "native 262K context, preserved thinking, and a larger reasoning budget."
        ),
        server_extra_args="--reasoning-preserve",
        min_p=0.0,
        presence_penalty=0.0,
        repeat_penalty=1.0,
    ),
    "huihui-qwen3.8-27b-abliterated": ModelProfile(
        name="huihui-qwen3.8-27b-abliterated",
        role="strong_dense",
        repo_id="huihui-ai/Huihui-Qwen3.8-27B-abliterated-GGUF",
        local_dir="/mnt/hf/models/huihui-qwen3.8-27b-abliterated-gguf",
        model_file="Huihui-Qwen3.8-27B-abliterated-UD-Q4_K_XL.gguf",
        draft_file=None,
        mmproj_file=None,
        container_name="agentic-huihui-qwen38-27b-server",
        port=8178,
        context_window=262144,
        memory_limit="46g",
        memory_reservation="36g",
        temperature=1.0,
        top_p=0.95,
        top_k=20,
        reasoning_mode="on",
        reasoning_format="deepseek",
        reasoning_budget_tokens=8192,
        spec_type="draft-mtp",
        spec_draft_n_max=2,
        notes=(
            "Huihui Qwen3.8 27B abliterated UD-Q4_K_XL using the base "
            "Qwen3.8 high-thinking generation profile."
        ),
        server_extra_args="--reasoning-preserve",
        min_p=0.0,
        presence_penalty=0.0,
        repeat_penalty=1.0,
    ),
}

for name, repo, filename, port in (
    (
        "qwen4-original-quasar",
        "QUASAR-QAT/Qwen4-35B-A3B-GGUF",
        "Qwen4-35B-A3B-QUASAR-Q4_K_XL-00001-of-00002.gguf",
        8193,
    ),
    (
        "qwen4-swift-quasar",
        "QUASAR-QAT/Swift-Qwen4-35B-A3B-GGUF",
        "Swift-Qwen4-35B-A3B-QUASAR-Q4_K_XL-00001-of-00002.gguf",
        8192,
    ),
    (
        "qwen4-original",
        "unsloth/Qwen4-35B-A3B-GGUF",
        "Qwen4-35B-A3B-UD-Q4_K_XL-00001-of-00002.gguf",
        8191,
    ),
):
    MODEL_PROFILES[name] = replace(
        MODEL_PROFILES["qwen4-heretic-v3"],
        name=name,
        repo_id=repo,
        local_dir=str(Path.home() / "models" / name),
        model_file=filename,
        container_name=f"agentic-{name}-server",
        port=port,
        spec_type="draft-mtp" if name.endswith(("-original", "-quasar")) else "",
        spec_draft_n_max=3 if name.endswith(("-original", "-quasar")) else 0,
        notes=f"{filename.split('-00001')[0]} with matching n-gram shard.",
    )


MODEL_PROFILES["muse-glimmer-1.5-30b-qad"] = replace(
    MODEL_PROFILES["gemma4-31b-qat-mtp"],
    name="muse-glimmer-1.5-30b-qad",
    repo_id="meta-models/Muse-Glimmer-1.5-30B-GGUF",
    local_dir=str(Path.home() / "models" / "muse-glimmer-1.5-30b-qad"),
    model_file="Muse-Glimmer-1.5-30B-INT4-Q4_K.gguf",
    draft_file="dflash-Muse-Glimmer-1.5-30B-INT4-Q4_K.gguf",
    container_name="agentic-glimmer-15-server",
    port=8195,
    context_window=65536,
    spec_type="draft-dflash",
    spec_draft_n_max=15,
    server_extra_args="--reasoning-effort high --spec-draft-ngl 999",
    notes="Meta INT4 quantization-aware distillation with the matching DFlash2 drafter.",
)
MODEL_PROFILES["gemma4-e4b-qat-mtp"] = replace(
    MODEL_PROFILES["gemma4-31b-qat-mtp"],
    name="gemma4-e4b-qat-mtp",
    role="small",
    repo_id="unsloth/gemma-4-E4B-it-qat-GGUF",
    local_dir=str(Path.home() / "models" / "gemma4-e4b-qat-mtp"),
    model_file="gemma-4-E4B-it-qat-UD-Q4_K_XL.gguf",
    draft_file="MTP/mtp-gemma-4-E4B-it-Q4_0.gguf",
    container_name="agentic-gemma4-e4b-server",
    port=8196,
    context_window=65536,
    memory_reservation="8g",
    spec_draft_n_max=3,
    notes="Simple-task model evaluated on the same full suite with benchmark budgets.",
)


def resolve_profile(name: str) -> ModelProfile:
    key = name
    try:
        return MODEL_PROFILES[key]
    except KeyError as exc:
        known = ", ".join(sorted(MODEL_PROFILES))
        raise SystemExit(
            f"Unknown model profile '{name}'. Known profiles: {known}"
        ) from exc


def profile_to_env(profile: ModelProfile) -> dict[str, str]:
    return {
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

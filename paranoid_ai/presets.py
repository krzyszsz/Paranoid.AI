"""Trusted model definitions shared by the UI, CLI, runtime and measurements."""

DEFAULT_PRESET = "48"
SWIFT = "Swift-Qwen4-35B-A3B-QUASAR-Q4_K_XL-00001-of-00002.gguf"
ORIGINAL = "Qwen4-35B-A3B-UD-Q4_K_XL-00001-of-00002.gguf"
HYBRID = "Qwen4-35B-A3B-UD-IQ4_XS-00001-of-00002.gguf"
HERETIC = "Qwen4-35B-A3B-Uncensored-Heretic-v3-UD-Q4_K_XL-00001-of-00002.gguf"
GEMMA = "gemma-4-31B-it-qat-UD-Q4_K_XL.gguf"
GEMMA12 = "gemma-4-12B-it-qat-UD-Q4_K_XL.gguf"
E4B = "gemma-4-E4B-it-qat-UD-Q4_K_XL.gguf"
GLIMMER = "Muse-Glimmer-1.5-30B-INT4-Q4_K.gguf"
QWEN38 = "Qwen3.8-27B-UD-Q4_K_XL.gguf"
NANO = "NemoChonk-Nano-95B-A7B-Preview-UD-Q2_K_XL.gguf"
# GPU targets, not Docker RAM limits. All three use the same two files.
# CUDA caches experts in VRAM; Vulkan keeps the first N layers' experts on CPU.
HYBRID_TIERS = {
    8: dict(cache_mib=3072, cpu_moe=36, drafts=1),
    12: dict(cache_mib=5120, cpu_moe=28, drafts=1),
    16: dict(cache_mib=8704, cpu_moe=20, drafts=2),
}

# Keys are portable settings. Values are the exact levels understood by
# the GGUF chat template; "on" and "off" use llama.cpp's boolean switch.
QWEN4_LEVELS = {"off": "off", "low": "low", "high": "high", "xhigh": "xhigh"}
PRESETS = {
    "48": dict(
        label="Swift 35B",
        thinking_levels=QWEN4_LEVELS,
        file=SWIFT,
        description="Swift Q4 for coding and review, with native token drafting.",
        projector="mmproj-Swift-Qwen4-35B-A3B-Q8_0.gguf",
        image_context=196608,
        repo="QUASAR-QAT/Swift-Qwen4-35B-A3B-GGUF",
        context=262144,
        lazy=True,
        budget=4096,
        mtp=True,
        temperature=1,
        cache=1024,
        batch=2048,
    ),
    "Original": dict(
        label="Original 35B",
        thinking_levels=QWEN4_LEVELS,
        file=ORIGINAL,
        description="Original Qwen4 for general work and coding.",
        image_context=196608,
        repo="unsloth/Qwen4-35B-A3B-GGUF",
        folder="UD-Q4_K_XL/",
        context=262144,
        lazy=True,
        budget=4096,
        mtp=True,
        temperature=1,
        cache=1024,
        batch=512,
    ),
}
PRESETS.update(
    {
        "Heretic": dict(
            PRESETS["48"],
            label="Heretic v3 35B",
            file=HERETIC,
            description="Reduced safeguards. Avoid host access.",
            projector="mmproj-Qwen4-35B-A3B-BF16.gguf",
            batch=512,
            isolated=True,
            repo="OS-Software/Qwen4-35B-A3B-Uncensored-Heretic-v3-GGUF",
        ),
        "Gemma": dict(
            label="Gemma 4 31B QAT",
            thinking_levels={"off": "off", "high": "on"},
            memory=40,
            file=GEMMA,
            description="Google’s Gemma for writing, analysis and coding.",
            draft_file="MTP/mtp-gemma-4-31B-it-Q4_0.gguf",
            repo="unsloth/gemma-4-31B-it-qat-GGUF",
            context=262144,
            budget=4096,
            mtp=True,
            temperature=1,
            top_k=64,
            cache=1024,
            batch=512,
        ),
        "24": dict(
            PRESETS["48"],
            label="Swift 35B Q3 · SSD",
            memory=24,
            description="Swift Q3 trades speed for lower memory use. An SSD is recommended.",
            image_context=49152,
            file=SWIFT.replace("Q4_K_XL", "Q3_K_XL"),
            lazy=True,
            context=98304,
            budget=2048,
            cache=256,
            batch=256,
        ),
        "Glimmer": dict(
            label="Muse Glimmer 1.5 30B",
            thinking_levels={"low": "low", "medium": "medium", "high": "high", "xhigh": "xhigh"},
            memory=40,
            file=GLIMMER,
            description="Meta’s 4-bit Glimmer for coding and reasoning, with a DFlash2 drafter.",
            projector="mmproj-Muse-Glimmer-1.5-30B-INT4.gguf",
            draft_file="dflash-Muse-Glimmer-1.5-30B-INT4-Q4_K.gguf",
            drafts=15,
            repo="meta-models/Muse-Glimmer-1.5-30B-GGUF",
            context=1048576,
            budget=4096,
            mtp=False,
            dflash=True,
            temperature=1,
            top_p=0.95,
            top_k=64,
            cache=1024,
            batch=256,
        ),
        "Qwen38": dict(
            label="Qwen3.8 27B",
            thinking_levels={"off": "off", "low": "low", "medium": "medium", "high": "xhigh"},
            memory=40,
            file=QWEN38,
            description="Dense Qwen3.8 with a larger thinking budget for complex tasks.",
            drafts=2,
            repo="unsloth/Qwen3.8-27B-GGUF",
            context=262144,
            budget=8192,
            mtp=True,
            temperature=1,
            cache=1024,
            batch=512,
        ),
        "Nano": dict(
            label="Mistral 5 Nano Preview 95B Q2",
            thinking_levels={"low": "low", "high": "high", "max": "max"},
            memory=48,
            file=NANO,
            description="Mistral 5 Nano Preview. A 2-bit model for 48 GiB systems, with a quality trade-off.",
            min_p=0.005,
            image_context=65536,
            repo="unsloth/NemoChonk-Nano-95B-A7B-Preview-GGUF",
            context=524288,
            budget=8192,
            mtp=False,
            temperature=1,
            top_p=1,
            top_k=0,
            cache=256,
            batch=256,
        ),
    }
)
for vram in HYBRID_TIERS:
    PRESETS[str(vram)] = dict(
        PRESETS["Original"],
        label="Qwen4 35B",
        file=HYBRID,
        description="Hybrid Q4: allow 32 GiB system RAM and 33 GB on SSD. The GPU tiers share one download.",
        placement=HYBRID_TIERS[vram],
        tensor_override="per_layer_token_embd=CPU",
        folder="UD-IQ4_XS/",
        vram=vram,
        memory=28,
        lazy=True,
        context=114688 if vram == 8 else 131072,
        budget=2048,
        cache=512,
        batch=256,
    )

PRESETS["Gemma12"] = dict(
    PRESETS["Gemma"],
    label="Gemma 4 12B QAT",
    memory=16,
    file=GEMMA12,
    description="Long context and a larger thinking budget for coding and analysis on 16 GiB systems.",
    draft_file="MTP/mtp-gemma-4-12B-it-Q4_0.gguf",
    drafts=4,
    repo="unsloth/gemma-4-12B-it-qat-GGUF",
    budget=8192,
    top_p=0.95,
    cache=512,
    batch=256,
)

PRESETS["ultra-small-simple"] = dict(
    PRESETS["Gemma"],
    label="Gemma 4 E4B · Simple tasks",
    memory=8,
    file=E4B,
    description="Fast and the least demanding. Use Gemma 4 E4B for simple tasks only.",
    draft_file="MTP/mtp-gemma-4-E4B-it-Q4_0.gguf",
    image_context=65536,
    repo="unsloth/gemma-4-E4B-it-qat-GGUF",
    context=131072,
    budget=1024,
    top_p=0.95,
    cache=256,
    batch=256,
)

# Optional skills

In **Harness > Advanced > Harness skills**, choose which notes the model can
consult. The switches grant no tools or permissions. Use **None** to turn
skills off, or **Save preset** to keep a selection. Both Direct modes skip this step.

For CLI jobs, omit `skills` for the full catalogue, set it to `[]` for none,
or supply an allowlist. For example:

```json
{"mode":"harness","skills":["debug-rust","test-rust","git"]}
```

## What reaches the model

1. The model drafts an analysis without advice. A separate, one-time prompt
   then offers just the enabled IDs alongside the original request. The
   expected answer is `{"skills":[]}` unless a note clearly helps. The model
   can name up to two distinct IDs in priority order, each for a separate
   need. A timeout, truncated response, unknown ID or malformed reply loads
   nothing. The optional lookup never spends a task retry.
2. If a note fits, the solver sees a separate **Skills toolbox** block beside
   the request. It may ignore any or all suggestions. They cannot grant
   tools, change constraints or stand in for evidence. The solver reassesses
   the possible approaches once, then the reviewer checks the analysis.
3. Later analysis, implementation and corrections can consult the same notes.
   Planners, reviewers, tool approval and protocol repair don't get an extra
   checklist. Each new task starts with an empty selection.

The harness restores the notes after compaction without asking the summarizer
to preserve them. The whole block is capped at 5,200 UTF-8 bytes or one byte
per six context tokens, whichever is smaller. If space is tight, the harness
tries individual notes in priority order, then skips advice for that turn.
It never truncates a note or compacts history just to fit advice.
Look for `HARNESS_SKILLS_AUDIT` in the full JSONL transcript for the offered
IDs, raw reply, selection and omissions.

## Editing the catalogue

Edit [skills.json](../feedback_agent/skills.json), then rebuild the worker
and app together (`docker compose build worker app` and restart the app).
Each key is a unique lowercase ID starting with a letter, followed by letters,
digits or hyphens (32 characters total). Aim for 300 to 500 tokens per note,
up to 2,400 UTF-8 bytes. Separate short paragraphs with `\n\n` in the JSON
string. Keep the comma-and-space separated index within 720 characters.
Removed IDs drop out of saved presets. Update CLI settings that name them.

Use a specific, recognizable name. Give one applicable method and a way to
check it. Omit examples tied to a single solution, mandatory deliverables,
tool assumptions or exceptions to the workflow. Try a relevant task, an
unrelated task and an explicit opt-out. Compare results against the same
tasks with skills off, using checks independent of the model's own review.

## Reading behind the notes

These are short original summaries, not imported plugins. Useful starting points:

- Selection and scope: [Anthropic skill design](https://github.com/anthropics/skills/blob/main/skills/skill-creator/SKILL.md),
  [systematic debugging](https://github.com/obra/superpowers/blob/main/skills/systematic-debugging/SKILL.md),
  [verification](https://github.com/obra/superpowers/blob/main/skills/verification-before-completion/SKILL.md)
  and [test-driven development](https://github.com/obra/superpowers/blob/main/skills/test-driven-development/SKILL.md).
- Design and formatting: [encapsulating decisions](https://martinfowler.com/bliki/TellDontAsk.html),
  [dotnet format](https://learn.microsoft.com/en-us/dotnet/core/tools/dotnet-format),
  [TypeScript module syntax](https://www.typescriptlang.org/tsconfig/verbatimModuleSyntax.html),
  [functional design](https://github.com/MostlyAdequate/mostly-adequate-guide/blob/master/ch03.md),
  [C# conventions](https://github.com/github/awesome-copilot/blob/main/instructions/csharp.instructions.md),
  [Prettier](https://github.com/prettier/prettier/blob/main/docs/cli.md),
  [rustfmt](https://github.com/rust-lang/rustfmt) and [SQLFluff](https://github.com/sqlfluff/sqlfluff).
- Testing: [.NET](https://github.com/dotnet/docs/blob/main/docs/core/testing/unit-testing-best-practices.md),
  [pytest](https://github.com/pytest-dev/pytest/blob/main/doc/en/how-to/parametrize.rst),
  [Rust](https://doc.rust-lang.org/book/ch11-03-test-organization.html),
  [Vitest](https://vitest.dev/guide/testing-types.html) and
  [Playwright](https://github.com/microsoft/playwright/blob/main/docs/src/best-practices-js.md).
- Diagnosis: [.NET thread pool starvation](https://learn.microsoft.com/en-us/dotnet/core/diagnostics/debug-threadpool-starvation),
  [Loom](https://docs.rs/loom/latest/loom/),
  [CPython](https://github.com/python/cpython/blob/main/Doc/library/tracemalloc.rst),
  [Rust profiling](https://github.com/nnethercote/perf-book/blob/master/src/profiling.md),
  [Miri](https://github.com/rust-lang/miri), [Clang sanitizers](https://clang.llvm.org/docs/ThreadSanitizer.html)
  and [PostgreSQL query plans](https://github.com/postgres/postgres/blob/master/doc/src/sgml/perform.sgml).
- Operations: [ShellCheck](https://github.com/koalaman/shellcheck),
  [systemd](https://github.com/systemd/systemd/blob/main/man/journalctl.xml),
  [DNF5](https://github.com/rpm-software-management/dnf5), [APT](https://manpages.debian.org/stable/apt/apt-get.8.en.html),
  [Git](https://github.com/git/git/blob/master/Documentation/git-diff.adoc),
  [pressure stalls](https://docs.kernel.org/accounting/psi.html),
  [Compose startup order](https://docs.docker.com/compose/how-tos/startup-order/)
  and [llama-bench](https://github.com/ggml-org/llama.cpp/tree/master/tools/llama-bench).
- Research and writing: [source selection](https://github.com/openai/skills/blob/main/skills/.curated/openai-docs/SKILL.md),
  [paragraph structure](https://developers.google.com/tech-writing/one/paragraphs)
  and [reader-oriented drafting](https://github.com/anthropics/skills/blob/main/skills/doc-coauthoring/SKILL.md).

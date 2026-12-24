# Optional skills

In **Harness > Advanced > Harness skills**, choose which notes the model can
consult. The switches grant no tools or permissions. Use **None** to turn
skills off, or **Save preset** to keep a selection. Direct skips this step.

For CLI jobs, omit `skills` for the full catalogue, set it to `[]` for none,
or supply an allowlist. For example:

```json
{"mode":"harness","skills":["debug-rust","test-rust","git"]}
```

## What reaches the model

1. Only the first Analyse request offers the available IDs. The solver
   chooses at most one ID to fill a gap in the main task, skipping uncertain
   or incidental matches. There is no keyword matching.
   An absent, invalid or unavailable selection loads nothing.
2. A selection triggers **one** reassessment of the original problem, not
   another planning attempt. It may revise the candidate paths, risks, checks
   and recommendation, not the request, constraints or source record. The
   reviewer checks the combined analysis before planning and can still request
   a full revision. The draft remains auditable. Later analyses, implementation
   and corrections can consult the same note, not select another one.
   Planners and reviewers see the analysis and evidence, not the reference
   text as an extra checklist. Tool approval and protocol repair skip it too.
3. These notes are optional techniques, not user requests, evidence,
   acceptance criteria or authority to run a command. The current request,
   tool boundaries and phase contract take priority. A task starts fresh;
   neither files in the project nor prior chat can add notes to the catalogue.

The harness keeps the selection outside the summarizer and restores at most
one note per call, including after compaction. The index and note are each
limited to 960 UTF-8 bytes or one byte per 12 context tokens, whichever is
smaller. They never trigger compaction themselves. When space is tight the
harness omits the note for that turn. Managed engines can count the rendered
request before sending; external endpoints use a conservative byte bound.
Check `HARNESS_SKILLS_AUDIT` records in the run's full JSONL transcript for
the offered IDs, selection and omissions.

## Editing the catalogue

Edit [skills.json](../feedback_agent/skills.json), then rebuild the worker
and app together (`docker compose build worker app` and restart the app).
Each key is a unique lowercase ID starting with a letter, followed by letters,
digits or hyphens (32 characters total). Each value is one plain line, up to
340 UTF-8 bytes. Keep the comma-and-space separated index within 720 characters.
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
- Design and formatting: [clean code](https://github.com/ryanmcdermott/clean-code-javascript),
  [functional design](https://github.com/MostlyAdequate/mostly-adequate-guide/blob/master/ch03.md),
  [C# conventions](https://github.com/github/awesome-copilot/blob/main/instructions/csharp.instructions.md),
  [Prettier](https://github.com/prettier/prettier/blob/main/docs/cli.md),
  [rustfmt](https://github.com/rust-lang/rustfmt) and [SQLFluff](https://github.com/sqlfluff/sqlfluff).
- Testing: [.NET](https://github.com/dotnet/docs/blob/main/docs/core/testing/unit-testing-best-practices.md),
  [pytest](https://github.com/pytest-dev/pytest/blob/main/doc/en/how-to/parametrize.rst),
  [Rust](https://doc.rust-lang.org/book/ch11-03-test-organization.html),
  [Vitest](https://vitest.dev/guide/testing-types.html) and
  [Playwright](https://github.com/microsoft/playwright/blob/main/docs/src/best-practices-js.md).
- Diagnosis: [.NET diagnostics](https://github.com/dotnet/diagnostics),
  [CPython](https://github.com/python/cpython/blob/main/Doc/library/tracemalloc.rst),
  [Rust profiling](https://github.com/nnethercote/perf-book/blob/master/src/profiling.md),
  [Miri](https://github.com/rust-lang/miri), [Clang sanitizers](https://clang.llvm.org/docs/ThreadSanitizer.html)
  and [PostgreSQL query plans](https://github.com/postgres/postgres/blob/master/doc/src/sgml/perform.sgml).
- Operations: [ShellCheck](https://github.com/koalaman/shellcheck),
  [systemd](https://github.com/systemd/systemd/blob/main/man/journalctl.xml),
  [DNF5](https://github.com/rpm-software-management/dnf5), [APT](https://manpages.debian.org/stable/apt/apt-get.8.en.html),
  [Git](https://github.com/git/git/blob/master/Documentation/git-diff.adoc),
  [Compose](https://github.com/docker/docs/blob/main/content/manuals/compose/gettingstarted.md)
  and [llama.cpp](https://github.com/ggml-org/llama.cpp/blob/master/docs/build.md).
- Research and writing: [source selection](https://github.com/openai/skills/blob/main/skills/.curated/openai-docs/SKILL.md)
  and [reader-oriented drafting](https://github.com/anthropics/skills/blob/main/skills/doc-coauthoring/SKILL.md).

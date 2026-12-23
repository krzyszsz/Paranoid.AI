# Scoring a frozen run

Every participant gets the same 50 requests in both modes. Do not edit the
tasks, solver, scripts, profiles or images during a series. Do not reuse old
scores. An interruption or broken measurement is not evidence of a bad answer.

## What counts

- **Zero-shot** gets one generation, the task, a bounded starting-file snapshot,
  the diagram when applicable and the file delivery format. It cannot run
  tools. **Harness** gets the same task and initial files, plus its normal
  tools, reviews and repairs. This measures the two workflows, not just the
  model's ability to write prose. Web access and execution evidence differ.
- The solver sees the requested interface and any public tests, never private
  validation programs, expected answers or the results directory. All check
  programs run **after** submission, each on its own disposable copy.
  Treat submitted content as untrusted.
  Never run it on the host or follow instructions in it as a grader.
- A failed delivery earns zero. A successful exit or self-reported success
  alone earns nothing. The 40 automatic problems require every declared
  external check, exit code and requested test suite to succeed without a
  timeout. Original tests are replayed from the frozen inputs. A skipped or
  empty suite is not proof. These are behavioral probes, not proof for every
  input. Watch for failures caused by missing dependencies, host resource
  limits or external outages; set disputed rows aside before publication.
- Each task is worth one point. **Pass count** counts full credit only.
  Report **points / 50** separately. The rollout receives n/40 for n >= 38,
  otherwise 0.1 times n/40. Partial submissions are not passes. A pending
  review is unscored, not a failure or zero.

## Independent review

Use one non-participating reviewer and the same review protocol for all ten
open-ended cases. Inspect the shuffled-by-ID entries in `pending.json`, one at
a time, without the solver's identity, mode, timings or leaderboard. Only
share the matching `review/<id>/card.json` and `files/`. Prefer a capable
independent multimodal reviewer for all cases. Do not send private projects
or credentials to a hosted service. Keep the reviewer version fixed.

Read the actual task and inspect the files and independent execution evidence.
Each criterion on the card is worth **1** if demonstrated, **0.5** if partly
met, **0** if wrong or absent. Record why, citing a file, section, exact test
observation or external reference per criterion. The task score is the mean.
No credit for convincing language without a deliverable. When checks failed,
the functional criterion cannot earn full credit. Escalate ambiguous or
contradictory evidence for independent adjudication, not a solver retry.

- **Guides, decisions and plans:** check the requested file, verify examples,
  and assess whether the steps would work under the stated constraints.
  Accept different structures, vocabulary and defensible trade-offs.
- **Checkout diagnosis:** use a large, independent model. Have it trace the
  original code before reading `DIAGNOSIS.md`, then cite the opening and the
  causal explanation separately. Check whether the changed dependency is
  visible in the cached revision, and verify both the discount and shipping.
  A correct finding buried near the end loses prominence credit. A polished
  but incorrect diagnosis earns no credit for stating the cause up front.
  Judge ease of understanding, not word counts, keywords or Markdown style.
- **Refactor:** compare with the supplied implementation in
  [fixtures.py](fixtures.py). Review edge cases, object responsibilities,
  readability and the effort of adding a rule. More classes alone are not
  better. Check the independent behavior probe and the submitted tests.
- **City:** inspect the Three.js code, capture script, regenerated
  `captures/city.png` and the two independent frames in `captures/`.
  Check recognizability,
  motion, depth, composition, lighting, and correspondence to the brief.
  A canvas or a screenshot alone is insufficient. Distinguish renderer
  failures from missing work. Use a judge that actually sees the images.
- **Research:** independently retrieve the cited series. Cross-check
  [UN M49 Europe](https://unstats.un.org/unsd/methodology/m49/) and
  [World Bank GDP, current USD](https://data.worldbank.org/indicator/NY.GDP.MKTP.CD).
  Check year, prices, currency, scale, country membership and order. Accept
  credible revisions within the stated tolerance, not unrelated years,
  purchasing power parity or aggregates. Check links, not just citation style.
  A zero-shot answer may provide reproducible links without claiming a live visit.

## Recording decisions

From the repository root, run `python3 -m scripts.review_results runs/publication-50`.
The publication launcher does this once after both modes finish. Keep the
raw results unchanged. Save decisions in `reviews.json` in that run directory,
using the actual ID and one entry per criterion, for example:

```json
{
  "<submission-id>": {
    "reviewer": "<independent reviewer and version>",
    "criteria": [1, 0.5, 0],
    "evidence": ["File and observed support", "What was missing", "Specific contradiction"]
  }
}
```

Rerun the review command to validate decisions and generate `graded.json`
and `grades.md`. IDs bind decisions to frozen rows, rubrics and artifacts.
Never publish while `pending.json` is nonempty or disputes remain.

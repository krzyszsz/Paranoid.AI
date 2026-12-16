# Implementation sequence

1. Preserve interrupted data, inventory failure evidence and define boundaries.
2. Build controller, model catalog, download validation, presets and isolated workers.
3. Add web and CLI clients on a shared API. Exercise both with mock inference.
4. Test Compose on real hardware, including model switches, cancellation, file
   isolation, network modes and long prompts. Test desktop and mobile with Playwright.
5. Calibrate changes only for recurring defects. Validate hardware presets,
   record actual versus estimated support, then freeze the solver.
6. Run and audit the two-mode matrix with a common judge before publishing scores.
7. Record a real walkthrough, document installation and trust boundaries, prune
   obsolete artifacts, and check a clean checkout before release.

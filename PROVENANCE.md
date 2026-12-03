# Provenance

- **Code and Markdown documents** in this repository were authored by William N. King and are licensed under the Apache License 2.0 (see `LICENSE`, added 2026-09-07 after an external audit found the repository carried no license).
- **`ats_application_tracking_system_auditor.pdf`** and **`ats_hidden_bias_counter_analysis.pdf`** had no recorded origin. They were removed from this repository, history included, after the 2026-11-15 review, so no release can carry them. Their authorship was never confirmed. As of 2026-12-02 no file in the tree lacks a recorded origin (INSPECTED: every tracked file is code, Markdown, JSON, a requirements file, CI configuration, `LICENSE` or `NOTICE`).
- **Third-party dependencies** (`numpy`, `scipy`, `scikit-learn`, declared in `requirements.txt`) are not vendored.

Audit context (2026-09-07): the "Generates legal evidence" claim then referred to `ats_counter_system.py`, which had no automated test at that date. As of 2026-11-15 it has `test_ats_counter_system.py` (INSPECTED, tests passed). The current README no longer makes that claim.

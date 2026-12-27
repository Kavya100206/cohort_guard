# AI log

Planning pack (problem choice, spec, auditor approach) drafted with Claude. Build with Antigravity (Gemini).

| Step | What AI was used for | What it got wrong | What I changed or rejected |
|------|----------------------|-------------------|----------------------------|
| 0 | CLI skeleton, privacy-safe CSV profiler (`tools/profile_data.py`), and initial data profile | First run failed because `--json-out` did not create missing parent directory `out/`. Initial `pip install` hung on slow `pandas` wheel download without `NotificationTimeoutSeconds`. | Added `mkdir(parents=True, exist_ok=True)` in `tools/profile_data.py`; killed stalled pip, restarted with timeout/retries. |

# Masked run log

`masked_run_log.jsonl` is copied from the model trace by `python -m fha.cli export-log`, which refuses to export if the
leak test finds any personal data in it. Each line is one event: model call (prompt version, model, tokens, latency,
masked input and output), embedding call, cache hit, guard rejection or error.

The committed sample comes from a test run against `scripts/mock_openai.py` (the stand-in API used in the tests).
After running the real evaluation with `gpt-6-luna`, run `python -m fha.cli export-log` again and commit the new file.

# Contributing to Plainspoken

Plainspoken is a solo-maintained personal project, used daily in production by its
author. PRs and issues are welcome — just calibrate your expectations
accordingly:

- **No promised response time.** This gets maintained around a day job; a PR
  or issue might sit for a while before getting a look.
- **No roadmap commitments.** Feature requests are welcome as issues, but
  there's no guarantee something gets built, or built the way you'd expect.

## Before opening an issue

- Include repro steps, logs (`logs/flow.log`), and your environment (Windows
  version, GPU or cloud provider, Python version).
- Search existing issues first — duplicates slow everything down.

## Before opening a PR

- Keep it focused. Small, single-purpose PRs are far more likely to get
  merged than large ones.
- Run the test suite before opening:
  ```bash
  python -m pytest -q
  ```
- Match the existing style: no dead code, no speculative abstractions, and
  comments only where the *why* isn't obvious from the code.
- If you're adding a new STT or LLM provider, implement the `STTProvider` /
  `LLMProvider` Protocol in `app/stt/base.py` / `app/llm/base.py`, register it
  in the corresponding `__init__.py`, and never call a real external API from
  a test — mock the HTTP layer (see `tests/test_stt_providers.py` /
  `tests/test_llm_providers.py` for the pattern).

## What's especially welcome

- New STT/LLM provider integrations (following the pattern above).
- Bug fixes for real, reproducible issues.
- Documentation fixes.

## What's probably not going to land

- Large architectural rewrites without prior discussion in an issue.
- Features that only make sense for one very specific workflow.

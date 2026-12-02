# personal-finance — working rules

Tooling to follow personal bank accounts, keep the books and prepare the yearly tax
return. **Public repository: code and generic documentation only.**

## Never commit personal data or secrets

- No bank export, amount, label, account number, IBAN, card number or tax document in
  code, tests, docs, logs, commit messages or screenshots. Data lives outside the repo,
  in `$PERSONAL_FINANCE_DATA`.
- Tests use **invented fixtures generated on the fly** (`tests/synth.py`). `.csv`, `.ofx`
  and similar files are git-ignored and blocked by `scripts/check-no-sensitive.sh`
  (pre-commit hook via `git config core.hooksPath .githooks`, and CI job `guard`).
- Secrets (`$LLM_API_KEY`, OAuth client secrets…) come from environment variables only.
- Bank references (account / card numbers) are stored in the private database but never
  printed, logged or used to build labels.

## Conventions

- Python >= 3.11, standard library first. Package in `src/personal_finance/`.
- Amounts are **integer cents** (debit < 0), never floats.
- Business logic lives in `service.py` / `importer.py` as plain functions with no web or
  CLI dependency, so the CLI, the web site and assistant tools can all call it.
- One CSV layout per profile (`src/personal_finance/profiles/*.json`), generic and free of
  personal data.
- Run tests with `pytest` (create a venv: `python -m venv .venv && .venv/bin/pip install -e '.[dev]'`).
- Commits: Conventional Commits, in English. Branch per task. **Never push to `main`
  without asking**; open a pull request and ask before merging.
- Do not mention internal tracking (analysis, task or project names from any private
  tracker) in this repository.

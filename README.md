# personal-finance

Tooling to follow personal accounts, keep the books and prepare the yearly tax return.

**This repository contains code and generic documentation only.** No bank export, amount,
account number or tax document is ever committed: data lives outside the repository
(`$PERSONAL_FINANCE_DATA`). Tests use invented fixtures.

After cloning: `git config core.hooksPath .githooks` (blocks data and secrets at commit time).

## Status

Early: ledger and import. Planned: web site, automatic categorisation with an LLM,
reports, tax-return preparation.

## Quick start

```bash
python -m venv .venv && .venv/bin/pip install -e '.[dev]'
export PERSONAL_FINANCE_DATA=~/finance-data   # outside the repository

# OFX (accounts and cards are detected; the label is yours)
personal-finance import export.ofx --account main
# CSV exports need a profile and the account they belong to
personal-finance import account.csv --profile credit-mutuel-account --account main
personal-finance import cards.csv   --profile credit-mutuel-card    --account main

personal-finance accounts
personal-finance list --since 2026-01-01
personal-finance summary --by month
.venv/bin/pytest
```

## How the import works

- Every file ends up in one SQLite ledger (`$PERSONAL_FINANCE_DATA/finance.sqlite`).
- **No duplicates**: the same operation seen in an OFX file, a CSV file or an overlapping
  export is recognised (account + date + amount + compatible label, or the bank's
  operation id) and enriched instead of added. Re-importing a file changes nothing.
- OFX is the primary source (stable operation ids); CSV adds the bank's categories and
  running balance, used to warn when the balance chain is broken (a sign of a missing operation).
- Deferred-debit card: purchases come from the card export; the single "card statement"
  line on the current account is flagged internal and excluded from spending totals.
- Amounts are exact integer cents; malformed amounts (or fractions of a cent) are rejected.
- Accounts are named by you (`--account`); an account auto-named by an earlier OFX import is renamed, not duplicated. Bank and card numbers stay in the private database (cards keep only their last four characters) and are never printed.

### Known limits

- If a bank regenerates OFX operation ids on every download, two overlapping OFX exports cannot be matched by id; import them through the CSV profile too, or avoid overlapping ranges.
- Only the Credit Mutuel CSV layouts have profiles so far.

## Profiles

A profile (`src/personal_finance/profiles/*.json`) describes one CSV layout: encoding,
delimiter, date format, decimal separator and column names. Add one per bank or export type.

License: MIT.

# personal-finance

Tooling to follow personal accounts, keep the books and prepare the yearly tax return.

**This repository contains code and generic documentation only.** No bank export, amount,
account number or tax document is ever committed: data lives outside the repository
(`$PERSONAL_FINANCE_DATA`). Tests use invented fixtures.

After cloning: `git config core.hooksPath .githooks` (blocks data and secrets at commit time).

## Status

Early: ledger and import, a site for an owner and a few guests (Google sign-in, accounts, transactions,
file import, export reminder, dark interface in French), categorisation proposals (rules and AI advisor), deployment image. Budget figures (recurring operations, card owed, next 30 days). Movement checks (rules, and an AI advisor opinion on request), money questions and monthly targets. Child support recap for the tax return.

## Quick start

```bash
python -m venv .venv && .venv/bin/pip install -e '.[dev]'
export PERSONAL_FINANCE_DATA=~/finance-data   # outside the repository

# OFX (accounts and cards are detected; the label is yours)
personal-finance import export.ofx --account main
# CSV exports need the account they belong to; their columns are recognised
personal-finance import account.csv --account main
personal-finance import cards.csv   --account main

personal-finance accounts
personal-finance list --since 2026-01-01
personal-finance summary --by month
.venv/bin/pytest
```

## Deployment

The site runs from an image built by GitHub Actions and published on GHCR
(`ghcr.io/<owner>/personal-finance`, tags `latest` and `sha-<commit>`); no data is ever
baked in. `docker-compose.yml` is meant to be read as is by a deployment tool (e.g. Coolify):

| Variable | Meaning |
|---|---|
| `DATA_DIR` | **required**: host folder holding the private data, mounted on `/data`. It must exist, be owned by `PUID:PGID` and be `chmod 700` (SQLite writes next to its database) |
| `GOOGLE_CLIENT_ID` | OAuth client ID (type "Web application", with `https://<domain>` as authorised JavaScript origin). No client secret is used |
| `ALLOWED_EMAIL` | the owner's Google account (Gmail or Workspace). If it or the client ID is missing, nobody gets in |
| `EXPORT_REMINDER_DAYS` | optional, default 35: days without an import before the site asks for a new export |
| `LLM_API_KEY` | optional OpenAI API key (secret, billed per use). Without it only local rules propose categories |
| `LLM_MODEL` | optional, default `gpt-6-luna` |
| `IMAGE_TAG` | optional, default `latest`; pin `sha-<commit>` to make rollbacks traceable |
| `PUID` / `PGID` | optional owner of `DATA_DIR` (default 1000:1000) |
| `FORWARDED_ALLOW_IPS` | optional address(es) of the reverse proxy whose `X-Forwarded-*` headers are trusted (default `127.0.0.1`: none) |

- No host port is published: a reverse proxy (HTTPS) reaches port 8000 of the container.
  With Coolify, set the domain as `https://<domain>:8000` so it routes to that port.
- The container is read-only, runs as a non-root user with no capabilities, and does not
  log requests. `GET /healthz` is the liveness probe (503 if the data folder is not writable).
- A pull request only checks that the image builds. A push to `main` runs the tests then
  publishes `latest` and `sha-<commit>`. The first push creates a **private** GHCR package:
  make it public (it holds code only) or give the deployment tool pull access.
- Dependencies are not hash-locked: two builds of the same commit may differ.

## Sign-in

Every page requires a session except the sign-in page, its static files and `/healthz`.
The session lasts 7 days, in a signed `HttpOnly` cookie; the signing key is created in the
data folder (`session.key`). Signing out forgets the cookie in that browser; delete
`session.key` to close every session everywhere. HTTPS is required.

## Guests

The owner adds the Google addresses of guests on the **Administration** page, which only they see
(kept in `guests.json` in the data folder). Each guest gets their own ledger, profile and backups, in
`$PERSONAL_FINANCE_DATA/users/<address>/`; the owner's stay at the root. A request only ever
opens the folder of the person who signed in. Removing an address closes its access at once;
delete its folder to erase its data. Nothing is encrypted: whoever runs the server can read
every ledger, so tell your guests. The AI advisor is open to everyone, on the same `LLM_API_KEY`
(one bill; consider a spending limit at the provider). Each guest has 10 requests per calendar month
(one click on an advisor button, counted once an answer arrives), shown beside the buttons and in
**Mon profil**, where more can be asked. On **Administration** the owner adds requests for the month,
changes or lifts a guest's monthly limit (kept in `quota.json`). The owner has no limit.
The same table follows the use of the site, one line per guest: day of the last access, requests this
month and in total (counted since this table exists), and whether a file was imported (the only thing
asked of their ledger).
A guest can delete their account from **Mon profil**: their folder and counters are erased and their
address removed (copies made outside the site, by them or by the host, are not). The command line works on the owner's data.

## Pages

The site is in French (code and documentation stay in English).

- **Comptes**: the total of the latest balances, what the deferred-debit card still owes and what
  remains after it; one panel per account with its cards (last balance found in an export; for a card,
  the total of its latest month); money in and spending by category over twelve months; the spending of
  a chosen month by category (picked in a list or by clicking it in the chart), beside the
  current targets of the advice page: what is left of each, or by how much it is passed (a click on a
  category lists its operations of that month); the balance of each account at the end of each month (exported balances
  only); renaming an account; deleting one, with its cards and operations, after a confirmation that
  says what goes with it (it cannot be undone, save a backup first). Spending means every debit
  except internal transfers; moves to savings count if present.
- **Budget**: each recurring debit can be marked **administrative survival** (what cannot be cut). The
  AI advisor can propose which ones on request (debits not yet examined, scrubbed, and your profile);
  nothing counts until you save. Survival shows in red in the usual month and as a mark on each month of the year and on each category bar of the
  month (a debit expected that month and not seen yet counts at its usual amount, even on an empty bar) on the accounts page. A subscriptions view lists, over the latest twelve months, what is filed
  under a category or subcategory containing "abonnement". Also: operations (with their category, and a total line) that come back every month, quarter or year (at least three
  occurrences, two for a yearly one, with a stable amount); card purchases not yet debited
  (found from the last card statement line, otherwise said to be a guess); the current
  accounts 30 days after their last exported balance, counting only the card and the recurring
  operations, then also the everyday spending, with a chart of both; what a usual month costs per
  category (monthly share of the recurring debits, plus the median month of the rest over the last
  twelve complete months); money in, out and left for the last twelve complete months. Computed locally,
  nothing is sent.
- **Conseils** (a general review by the AI advisor needs no question, and takes an optional instruction): what could be spent today (lowest balance expected over 30 days, everyday spending
  included, less a safety margin and a monthly savings amount, both set in "Mon profil"), what a usual
  month leaves, and what could be put into savings at the end of the month of the latest balance (the
  balance expected then, less the margin; also shown on the Budget page); whether a
  purchase fits now or in how many months, and whether a subscription fits, computed locally. On
  request, with an optional instruction, the AI advisor comments and proposes monthly targets for some
  categories: it receives these figures (balance, card owed, totals per month (named, up to twelve) and per category,
  recurring operations, and the operations of the complete months added up per label (the 150
  heaviest; digits and references masked, names are not), your profile and the instruction. With a
  question or an instruction, a first call sends the labels of the last 24 months and the category
  names so that the AI advisor picks what it is about; for that, totals per week and per month computed
  here and the latest 80 operations, dated, are sent as well. Targets are yours
  to type, adopt or dismiss, and are compared with the latest month imported.
- **Impôts**. Child support **received**: keep the credits that are support (suggested from their
  label or by the AI advisor, with the button of the page, or found by a search; it receives the year's
  credits not yet decided, dated and with digits masked, those already kept, your profile and the
  instruction), read the total per year and where to report it (1AO on one's own
  return). Child support **paid**: list your children (with their birth
  date to tell minors from adults: amounts are then split per box at the 18th birthday), tie each operation
  to the children it concerns (tick them; the amount is split equally) and read the total paid per
  child and per calendar year, to carry over by hand to the tax return; nothing is filed. The page
  recalls which boxes of form 2042 apply a priori (6GU, 6EL, 6EM). Operations that look like one
  already tied, or that hold the word "pension", are suggested, and a label search finds others
  (spaces count: "PA " does not find "PAIEMENT"). Each child's operations fold and unfold. The
  year can be downloaded as a CSV file (children, totals per box, operations, comments of the AI
  advisor, pending proposals marked as not counted).
  On request, with an optional instruction, the AI advisor looks through the year for forgotten ones
  and says which box seems to apply to each child (a hint to check): it receives the children's first
  names and birth dates, the year's operations not yet tied (dated, digits and references masked, the largest 300),
  those already tied, your profile and the instruction. Its proposals are not counted until you
  accept them; a rejected one is not proposed again.
  The same button then asks what else may be reported, among a closed list (donations 7UD/7UF, home
  services 7DB, childcare 7GA, schooling 7EA to 7EF, union dues 7AC, retirement savings 6NS, care home
  7CD, actual work expenses 1AK): it receives the year's debits grouped by label (digits and references
  masked, the 600 largest), your profile, the instruction and the children's birth dates. You keep or
  dismiss the operations it points at; totals are what was paid, without rates, ceilings or aids.
- **Vérifications**: movements of the last 60 imported days of each account flagged by fixed
  rules: the same debit twice within two days, a regular fixed price raised, a debit far above the
  usual one for that payee, a new payee (on a card, only for a large amount), a regular income more
  than a week late. Each is marked "normal" or "to check" (the latter stays listed). On request, with
  an optional instruction, the AI advisor gives an opinion: it receives the findings not marked normal
  (scrubbed labels, amounts, gaps in days), the instruction and your profile, and marks nothing.
- **Données** (one page): one table row per account (name and bank typed in place, delete; the bank is filled from the export when it says it), the import (below) and the backup. Backup: download the whole ledger as one SQLite file (**not encrypted**, bank
  references included) and restore it later (12 MB at most; it replaces everything, the replaced
  state being kept as `before-restore.sqlite` until the next restore).
- **Opérations**: filter by account (its cards included), category (or none), dates or label;
  a filter applies as soon as it is chosen (the label search on Enter or when leaving the field).
  The category of an operation can be set by hand (new names allowed), optionally for every
  operation with the same label; a later import never overwrites it.
- **Install as an app**: the site declares a web app manifest, so a browser can install it (Chrome or
  Edge: "Install"; iPhone or iPad: Share, then "Add to Home Screen"). HTTPS is required. Nothing is kept
  for offline use: the app needs the server, like the site.
- **Tutoriel**: shown once to every user on their first visit (the Conseiller IA, the pages, how to get the
  first OFX file from a bank), then available from the menu.
- **Import** (on the Données page): first an OFX file (any bank; it also gives the balance of its accounts), then, if the
  bank's CSV export carries categories, that CSV (with its layout) to complete an account created
  from OFX (5 MB at most). A refused file changes nothing; the file and its name are not kept.
- When the last import is too old, the accounts page says so and offers a monthly calendar
  event (`.ics` file, nothing is sent anywhere).
- Colours: the eight categories that cost the most over the whole ledger get one each, the
  others share "Autres"; the name is always written next to the colour.

## Categorisation

**Demander l’avis du Conseiller IA**, on the operations page (or `personal-finance categorize`), checks the categories you
select: by default the operations without one and those the bank left to categorise ("A
catégoriser", which is never learnt from nor evaluated against). Categories set by hand can
be checked too.

The list shows the current category ("Moi") beside the guess; the
"Avis" filter keeps the lines to correct, or only the disagreements. Agreements are only recorded;
disagreements are in red. Only proposals of the rules come ticked, never those of the AI advisor nor a
replacement. An existing category is judged by the
AI advisor alone, which is not shown it, nor any example with the same label. Where there is none, rules learnt from the other
operations come first (your choices outweigh the bank's, what you typed outweighs what you accepted;
the same order picks the examples sent to the AI advisor), then an OpenAI model
for the labels the rules do not know (at most 120 distinct labels per run). The AI advisor is not bound by your categories: it may suggest a clearer one (marked as new).
`evaluate` asks it to keep to the existing names, the only ones it can be scored on. Nothing changes
until you accept ("Corriger" takes the proposal of one line as your category); an accepted proposal
counts as your choice, and setting a category by hand closes its proposal. Operations already examined
are skipped unless you ask to review them too: each earlier answer stays until a new one replaces
it, and successive reviews take the oldest first. A decision taken on an outdated page is ignored.

The owner can describe their life (children, car, usual shops…) on the **Mon profil**
page; it is kept in the private database and sent with every request.

What is sent: your profile (IBANs, cards and e-mails masked, **the rest as written**, phone numbers
and addresses included); the label, with its digits (hence dates and phone numbers) and anything
looking like an IBAN, card, announced reference or e-mail address masked (names written in a label
are **not** masked); the amount; the list of your categories and of new ones already proposed; up to
80 categorised labels as examples. No account, operation date or bank reference.
Requests ask the provider not to store the response.

Measure it on your own history before trusting it:

```bash
personal-finance evaluate --no-llm        # rules only, nothing sent
personal-finance evaluate --sample 200    # rules, AI advisor, AI advisor with examples, combined
personal-finance evaluate --mine          # on your own choices: typed, then accepted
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
- A CSV layout learned by the AI advisor is checked against the operations of the same period; with none in common it cannot be checked.

## CSV layouts

Nothing about a bank is written in the code. A CSV file is read with:

1. a layout already known, recognised by its column names: a profile
   (`src/personal_finance/profiles/*.json`, or `$PERSONAL_FINANCE_DATA/profiles/`) or one
   learned earlier;
2. otherwise the AI advisor, asked once: it receives the first lines of the file (IBANs, card
   numbers, e-mails and long numbers masked) and names the columns. The answer is kept in the
   ledger only if the file can be read with it and agrees with the operations already known.

A profile also gives, in `settlement_label_prefixes`, how a bank labels the debit of a
deferred-debit card statement (these prefixes apply to OFX files and learned layouts too).

License: MIT.

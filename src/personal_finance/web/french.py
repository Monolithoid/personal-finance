"""French wording for the pages: dates, amounts, and the messages of the readers
(written in English for the command line)."""

from __future__ import annotations

import re

MONTHS = ("janv.", "févr.", "mars", "avr.", "mai", "juin", "juil.", "août", "sept.", "oct.", "nov.", "déc.")
KINDS = {"checking": "Compte courant", "card": "Carte", "savings": "Épargne", "other": "Autre"}

_MESSAGES = (
    (r"no operation found in this file", "aucune opération trouvée dans ce fichier"),
    (r"CSV does not match profile .*: (\d+) expected column\(s\) missing",
     "le CSV ne correspond pas au format choisi ({0} colonne(s) attendue(s) absente(s))"),
    (r"line (\d+): invalid date or amount for profile .*", "ligne {0} : date ou montant illisible"),
    (r"unknown CSV layout", "format CSV inconnu, et le Conseiller IA n’est pas configuré pour le reconnaître"),
    (r"the columns of this CSV file could not be recognised",
     "les colonnes de ce CSV n’ont pas pu être reconnues, ou ses opérations ne correspondent pas à celles du compte"),
    (r"unreadable CSV file", "fichier CSV illisible"),
    (r"AI advisor quota exhausted",
     "format CSV nouveau, et vos demandes au Conseiller IA sont épuisées pour ce mois-ci"),
    (r"AI advisor busy", "une autre demande au Conseiller IA est en cours, réessayez dans un instant"),
    (r"invalid date in OFX file", "date illisible dans le fichier OFX"),
    (r"invalid amount", "montant illisible"),
    (r"amount has fractions of a cent", "un montant contient des fractions de centime"),
    (r"account mismatch: .*", "ce fichier appartient à un autre compte que le nom indiqué"),
    (r"an account name cannot be given to a file holding several accounts",
     "pas de nom de compte pour un fichier qui en contient plusieurs"),
    (r"an operation id is reused by a different operation; stored without id",
     "un identifiant d’opération est réutilisé par une autre opération ; elle est enregistrée sans identifiant"),
    (r"(\d+) balance discontinuities \(partial export or missing operations\)",
     "{0} rupture(s) dans la suite des soldes (export partiel ou opérations manquantes)"),
)


def message(text: str, default: str = "le fichier n’a pas pu être importé") -> str:
    """The French form of a known message; `default` for any other, never the original."""
    for pattern, french in _MESSAGES:
        found = re.fullmatch(pattern, text)
        if found:
            return french.format(*found.groups())
    return default


def day(iso: str) -> str:
    """'2026-01-31' -> '31/01/2026'."""
    return "/".join(reversed(iso[:10].split("-")))


def month(iso: str) -> str:
    """'2026-01' -> 'janv. 2026'."""
    return f"{MONTHS[int(iso[5:7]) - 1]} {iso[:4]}"


def euros(cents: int, plus: bool = False) -> str:
    """-123456 -> '−1 234,56 €', with unbreakable spaces."""
    sign = "−" if cents < 0 else "+" if plus and cents > 0 else ""
    whole, rest = divmod(abs(cents), 100)
    return f"{sign}{whole:,}".replace(",", "\u202f") + f",{rest:02d}\u00a0€"

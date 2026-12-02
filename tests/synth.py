"""Invented bank exports in the real layouts. No real data, built on the fly in tmp dirs."""

from __future__ import annotations

from pathlib import Path

OFX_HEADER = (
    "OFXHEADER:100\r\nDATA:OFXSGML\r\nVERSION:102\r\nSECURITY:NONE\r\nENCODING:USASCII\r\n"
    "CHARSET:1252\r\nCOMPRESSION:NONE\r\nOLDFILEUID:NONE\r\nNEWFILEUID:NONE\r\n\r\n"
)


def _trn(kind: str, date: str, amount: str, fitid: str, name: str) -> str:
    return (
        f"<STMTTRN>\r\n<TRNTYPE>{kind}\r\n<DTPOSTED>{date}\r\n<DTUSER>{date}\r\n"
        f"<TRNAMT>{amount}\r\n<FITID>{fitid}\r\n<NAME>{name}\r\n</STMTTRN>\r\n"
    )


def ofx(checking: list[tuple], cards: dict[str, list[tuple]] | None = None, ref: str = "ACCT0000001") -> str:
    """checking/card items: (yyyymmdd, '-12.30', fitid, name)."""
    out = [OFX_HEADER, "<OFX>\r\n<BANKMSGSRSV1>\r\n<STMTTRNRS>\r\n<STMTRS>\r\n<CURDEF>EUR\r\n"]
    out.append(f"<BANKACCTFROM>\r\n<BANKID>00000\r\n<ACCTID>{ref}\r\n<ACCTTYPE>CHECKING\r\n</BANKACCTFROM>\r\n")
    out.append("<BANKTRANLIST>\r\n")
    out += [_trn("DEBIT" if a.startswith("-") else "CREDIT", d, a, f, n) for d, a, f, n in checking]
    out.append("</BANKTRANLIST>\r\n</STMTRS>\r\n</STMTTRNRS>\r\n")
    for card_ref, items in (cards or {}).items():
        out.append("<CREDITCARDMSGSRSV1>\r\n<CCSTMTTRNRS>\r\n<CCSTMTRS>\r\n<CURDEF>EUR\r\n")
        out.append(f"<CCACCTFROM>\r\n<ACCTID>{card_ref}\r\n</CCACCTFROM>\r\n<BANKTRANLIST>\r\n")
        out += [_trn("POS", d, a, f, n) for d, a, f, n in items]
        out.append("</BANKTRANLIST>\r\n</CCSTMTRS>\r\n</CCSTMTTRNRS>\r\n</CREDITCARDMSGSRSV1>\r\n")
    out.append("</OFX>\r\n")
    return "".join(out)


ACCOUNT_HEADER = (
    "Date;Date de valeur;Date d'analyse;Libellé;Note personnelle;Débit;Crédit;Catégorie;"
    "Sous-catégorie;Solde;Opération pointée;Tags associés"
)
CARD_HEADER = (
    "Date;Date d'analyse;Libellé;Carte;Note personnelle;Débit;Crédit;Catégorie;"
    "Sous-catégorie;Opération pointée;Tags associés"
)


def account_csv(rows: list[tuple]) -> str:
    """rows newest first: (dd/mm/yyyy, label, '-12,30' signed, category, subcategory, '1234,56' balance)."""
    lines = [ACCOUNT_HEADER]
    for date, label, amount, cat, sub, balance in rows:
        debit = amount if amount.startswith("-") else ""
        credit = "" if amount.startswith("-") else amount
        lines.append(f"{date};{date};{date};{label};;{debit};{credit};{cat};{sub};{balance};;")
    return "\r\n".join(lines) + "\r\n"


def card_csv(rows: list[tuple]) -> str:
    """rows: (dd/mm/yyyy, label, '-12,30', card, category, subcategory)."""
    lines = [CARD_HEADER]
    for date, label, amount, card, cat, sub in rows:
        debit = amount if amount.startswith("-") else ""
        credit = "" if amount.startswith("-") else amount
        lines.append(f"{date};{date};{label};CB Visa Premier {card};;{debit};{credit};{cat};{sub};;")
    return "\r\n".join(lines) + "\r\n"


def write(path: Path, text: str, encoding: str) -> Path:
    path.write_bytes(text.encode(encoding))
    return path


# --- a small coherent invented dataset -----------------------------------------------------
CARD = "XXXXXXXXXXXX0001"

CHECKING_OFX = [
    ("20260105", "1500.00", "F000000001", "VIR SEPA EMPLOYEUR EXEMPLE SALAIRE JANVIER 2026"),
    ("20260106", "-45.30", "F000000002", "PRLV SEPA FOURNISSEUR ENERGIE EXEMPLE REF 1234"),
    ("20260110", "-120.00", "F000000003", "RELEVE CARTE"),
    ("20260112", "-9.99", "F000000004", "PRLV SEPA ABONNEMENT STREAMING"),
]
CHECKING_CSV = [  # same operations, full labels, newest first, with running balance
    ("12/01/2026", "PRLV SEPA ABONNEMENT STREAMING", "-9,99", "Loisirs", "Abonnements", "1324,71"),
    ("10/01/2026", "RELEVE CARTE", "-120,00", "Hors budget", "Hors budget, divers", "1334,70"),
    ("06/01/2026", "PRLV SEPA FOURNISSEUR ENERGIE EXEMPLE REF 123456789012", "-45,30", "Logement", "Energie", "1454,70"),
    ("05/01/2026", "VIR SEPA EMPLOYEUR EXEMPLE SALAIRE JANVIER 2026 REFERENCE LONGUE", "1500,00", "Revenus", "Salaire", "1500,00"),
]
CARD_OFX = [
    ("20260102", "-60.00", "C000000001", "SUPERMARCHE EXEMPLE VILLE"),
    ("20260103", "-60.00", "C000000002", "BOULANGERIE EXEMPLE VILLE"),
]
CARD_CSV = [
    ("02/01/2026", "SUPERMARCHE EXEMPLE", "-60,00", CARD, "Vie quotidienne", "Courses"),
    ("03/01/2026", "BOULANGERIE EXEMPLE", "-60,00", CARD, "Vie quotidienne", "Courses"),
]

"""The data page: one row per account (rename, delete), importing files, and the backup."""

from __future__ import annotations

import tempfile
from contextlib import closing
from datetime import date
from html import escape
from pathlib import Path

from fastapi import APIRouter, File, Form, UploadFile
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from .. import backup, checks, llm, service
from ..store import connect, data_dir, is_guest
from .french import KINDS, day, message
from .layout import page
from .pages import MAX_FILE_BYTES, PRIVACY, _LayoutAdvisor, _options

MAX_BACKUP_BYTES = 12 * 1024 * 1024  # decades of operations; /tmp in the container is small
RESTORE_PATH = "/backup/restore"

router = APIRouter()

_REFUSALS = {
    "invalid account name": f"le nom doit faire de 1 à {service.MAX_ACCOUNT_NAME} caractères affichables",
    "account name already used": "ce nom est déjà pris",
    "unknown account": "compte inconnu",
}


def _row(number: int, account: dict) -> str:
    """One account on one line: its name and bank are typed in place, one button saves both."""
    label = escape(account["label"])
    kind = KINDS.get(account["kind"], account["kind"])
    form = f' form="account-{number}"'
    if account["parent"]:
        kind += f' · carte de {escape(account["parent"])}'
        bank = escape(account["bank"] or "–")
    else:
        bank = (f'<input name="bank" value="{escape(account["bank"] or "")}" maxlength="{service.MAX_ACCOUNT_NAME}"'
                f'{form} placeholder="Banque" aria-label="Banque du compte {label}">')
    last = day(account["last_date"]) if account["last_date"] else "–"
    return (
        f'<tr><td><form id="account-{number}" method="post" action="/accounts/rename"></form>'
        f'<input type="hidden" name="account" value="{label}"{form}>'
        f'<input name="name" value="{label}" maxlength="{service.MAX_ACCOUNT_NAME}" required{form} '
        f'aria-label="Nom du compte {label}"></td>'
        f'<td>{bank}</td><td>{kind}</td>'
        f'<td class="amount">{account["transactions"]}</td><td class="nowrap">{last}</td>'
        f'<td class="actions"><button{form}>Enregistrer</button> '
        f'<a class="pill danger" href="/accounts/delete?account={label}">Supprimer</a></td></tr>'
    )


def _accounts_panel(accounts: list[dict]) -> str:
    if not accounts:
        return ('<section class="panel" id="accounts"><h2>Mes comptes</h2>'
                '<p class="muted">Aucun compte pour l’instant : importez un premier fichier ci-dessous.</p></section>')
    rows = "".join(_row(n, a) for n, a in enumerate(accounts))
    return (
        '<section class="panel" id="accounts"><h2>Mes comptes</h2><div class="scroll"><table>'
        "<thead><tr><th>Nom</th><th>Banque</th><th>Type</th><th class=\"amount\">Opérations</th>"
        f"<th>Dernière</th><th></th></tr></thead><tbody>{rows}</tbody></table></div>"
        '<p class="muted">Le nom est libre, jamais un numéro de compte ; la banque des cartes suit celle de leur compte. Supprimer un compte efface aussi ses cartes '
        "et leurs opérations, après confirmation.</p></section>"
    )


def _step(title: str, about: str, controls: str, attributes: str = "") -> str:
    """One line of a panel: what it is, and what to do."""
    what = f'<div class="what"><strong>{title}</strong><small>{about}</small></div>'
    return f'<form class="step"{attributes}>{what}<div class="how">{controls}</div></form>'


def _upload(action: str, attributes: str = "") -> str:
    return f' method="post" action="{action}" enctype="multipart/form-data"{attributes}'


def _import_panel(accounts: list[dict], known: list[str]) -> str:
    labels = [a["label"] for a in accounts if not a["parent"]]
    suggestions = "".join(f'<option value="{escape(v)}">' for v in labels)
    ofx = _step(
        "1. Les opérations (OFX)",
        f'{MAX_FILE_BYTES // (1024 * 1024)} Mo au maximum. Pas sûr de ce qu’il faut demander à votre banque ? '
        '<a href="/?tutorial=1">Voir le tutoriel</a>.',
        '<input type="file" name="file" accept=".ofx" required aria-label="Fichier OFX">'
        '<input name="account" list="accounts-names" maxlength="40" placeholder="Nom du compte (facultatif)" '
        'aria-label="Nom du compte, jamais un numéro">'
        f'<datalist id="accounts-names">{suggestions}</datalist><button class="primary">Importer</button>',
        _upload("/import"),
    )
    if known:
        csv = _step(
            "2. Les catégories de la banque (CSV, facultatif)",
            "Complète les opérations déjà importées. Choisissez le compte courant : les opérations des cartes "
            "qui lui sont rattachées suivent le compte. Les colonnes sont reconnues automatiquement ; pour un format "
            "jamais vu, le Conseiller IA lit une fois les premières lignes (envoyées à OpenAI, numéros de compte masqués).",
            '<input type="file" name="file" accept=".csv" required aria-label="Fichier CSV">'
            f'<select name="account" required aria-label="Compte">{_options(known, "", "choisir…")}</select>'
            '<button>Ajouter le CSV</button><span class="wait" role="status" hidden>Lecture du fichier…</span>',
            _upload("/import", " data-wait"),
        )
    else:
        csv = ('<div class="step"><div class="what"><strong>2. Les catégories de la banque (CSV, facultatif)</strong>'
               "<small>Importez d’abord le fichier OFX de votre compte (et pas seulement celui d’une carte).</small></div></div>")
    return f'<section class="panel" id="import"><h2>Importer</h2>{ofx}{csv}</section>'


def _backup_panel() -> str:
    download = (
        '<div class="step"><div class="what"><strong>Télécharger</strong>'
        "<small>Un fichier qui contient tout : opérations, catégories, profil. Il n’est pas chiffré et contient vos "
        "références bancaires : gardez-le en lieu sûr.</small></div>"
        '<div class="how"><a class="pill" href="/backup/download">Télécharger une sauvegarde</a></div></div>'
    )
    restore = _step(
        "Restaurer",
        "Remplace <strong>toutes</strong> les données du site par celles du fichier. L’état remplacé est gardé "
        "dans le dossier de données, jusqu’à la restauration suivante.",
        '<input type="file" name="file" accept=".sqlite" required aria-label="Fichier de sauvegarde">'
        '<label class="check danger"><input type="checkbox" name="confirm" value="1" required> Remplacer mes données</label>'
        '<button class="danger">Restaurer</button>',
        _upload(RESTORE_PATH),
    )
    return f'<section class="panel" id="backup"><h2>Sauvegarde</h2>{download}{restore}</section>'


def render(notice: str = "", status: int = 200) -> HTMLResponse:
    with closing(connect()) as conn:
        accounts = service.list_accounts(conn)
        known = service.ofx_accounts(conn)
    body = (
        notice + _accounts_panel(accounts) + _import_panel(accounts, known) + _backup_panel()
        + (PRIVACY if is_guest() else "")
        + '<script src="/static/wait.js" defer></script>'
    )
    return HTMLResponse(page("Données", body, "/data"), status_code=status)


@router.get("/data", response_class=HTMLResponse)
def show(renamed: str = "", deleted: str = "") -> HTMLResponse:
    told = "Compte enregistré." if renamed else "Compte supprimé." if deleted else ""
    return render(f'<p class="notice" role="status">{told}</p>' if told else "")


@router.get("/import")
def old_import() -> Response:
    return RedirectResponse("/data#import", status_code=303)


@router.get("/backup")
def old_backup() -> Response:
    return RedirectResponse("/data#backup", status_code=303)


# ---- accounts: rename, delete

def _unknown() -> HTMLResponse:
    return render('<p class="alert refused" role="alert">Compte inconnu : rien n’a été supprimé.</p>', 400)


@router.get("/accounts/delete", response_class=HTMLResponse)
def confirm_deletion(account: str = "") -> HTMLResponse:
    with closing(connect()) as conn:
        try:
            lost = service.deletion(conn, account)
        except ValueError:
            return _unknown()
        card = any(a["label"] == account and a["kind"] == "card" for a in service.list_accounts(conn))
    names = "".join(f"<li>{escape(name)}</li>" for name in lost["accounts"])
    count = lost["operations"]
    facts = f"{count} opération{'s' if count > 1 else ''} effacée{'s' if count > 1 else ''}."
    if lost["for_taxes"]:
        facts += f" Parmi elles, {lost['for_taxes']} retenue(s) pour les pensions ou les impôts."
    if card:
        facts += (" S’il ne reste aucune carte sur son compte, les lignes de relevé de carte comptent de nouveau "
                  "comme des dépenses ; pour remettre la carte, réimportez aussi le fichier du compte.")
    body = (
        f'<section class="panel"><h2>Supprimer « {escape(account)} » ?</h2><ul>{names}</ul><p>{facts}</p>'
        '<p>Ceci ne s’annule pas : <a href="/data#backup">faites d’abord une sauvegarde</a>.</p>'
        '<form class="stack" method="post" action="/accounts/delete">'
        f'<input type="hidden" name="account" value="{escape(account)}">'
        '<label class="check danger"><input type="checkbox" name="sure" value="1" required> Oui, supprimer définitivement</label>'
        '<button class="danger">Supprimer</button></form><p><a href="/data">Annuler</a></p></section>'
    )
    return HTMLResponse(page("Données", body, "/data"))


@router.post("/accounts/delete")
def delete(account: str = Form(""), sure: str = Form("")) -> Response:
    if sure != "1":
        return RedirectResponse("/data", status_code=303)
    with closing(connect()) as conn:
        try:
            checks.delete_account(conn, account)
        except ValueError:
            return _unknown()
    return RedirectResponse("/data?deleted=1", status_code=303)


@router.post("/accounts/rename")
def rename(account: str = Form(""), name: str = Form(""), bank: str | None = Form(None)) -> Response:
    with closing(connect()) as conn:
        try:
            checks.rename_account(conn, account, name)
        except ValueError as error:
            reason = _REFUSALS.get(str(error), "nom refusé")
            return render(f'<p class="alert refused" role="alert">Compte non renommé : {reason}.</p>', 400)
        if bank is not None:  # cards have no bank field: they follow their account
            try:
                service.set_bank(conn, name.strip(), bank)
            except ValueError:
                return render('<p class="alert refused" role="alert">Banque non enregistrée : '
                              f"{service.MAX_ACCOUNT_NAME} caractères affichables au maximum.</p>", 400)
    return RedirectResponse("/data?renamed=1", status_code=303)


# ---- import

def _refused(reason: str, status: int = 400) -> HTMLResponse:
    return render(f'<p class="alert refused" role="alert"><strong>Rien n’a été importé :</strong> {escape(reason)}.</p>', status)


@router.post("/import", response_class=HTMLResponse)
def import_upload(file: UploadFile = File(...), account: str = Form("")) -> HTMLResponse:
    # The name sent by the browser is only used to tell OFX from CSV: it may hold an
    # account number, so it is never stored, shown or logged.
    suffix = Path(file.filename or "").suffix.lower()
    if suffix not in (".ofx", ".csv"):
        return _refused("seuls les fichiers .ofx et .csv sont acceptés")
    account = account.strip()
    if len(account) > 40 or not account.isprintable():
        return _refused("le nom du compte doit faire au plus 40 caractères affichables")
    if suffix == ".csv":
        with closing(connect()) as conn:
            if account not in service.ofx_accounts(conn):
                return _refused("importez d’abord le fichier OFX de ce compte (en reprenant son nom s’il existe déjà), puis choisissez-le")
    content = file.file.read(MAX_FILE_BYTES + 1)
    if len(content) > MAX_FILE_BYTES:
        return _refused("le fichier est trop volumineux", 413)
    try:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / f"upload{suffix}"
            path.write_bytes(content)
            with closing(connect()) as conn:  # closing without commit rolls back
                result = service.import_file(
                    conn, path, account=account or None, client=_LayoutAdvisor() if llm.configured() else None
                )
    except llm.LLMError:
        return _refused("le Conseiller IA n’a pas donné de réponse utilisable pour reconnaître les colonnes", 502)
    except UnicodeError:
        return _refused("l’encodage du fichier ne correspond pas à ce format")
    except ValueError as error:  # messages of our own readers: no path, no reference
        return _refused(message(str(error)))
    except Exception:  # noqa: BLE001 - details could hold a path or a reference
        return _refused("le fichier n’a pas pu être importé")
    warnings = "".join(f"<li>{escape(message(w, 'avertissement à la lecture du fichier'))}</li>" for w in result.warnings)
    names = {"date": "date", "value_date": "date de valeur", "label": "libellé", "amount": "montant", "debit": "débit",
             "credit": "crédit", "category": "catégorie", "subcategory": "sous-catégorie", "balance": "solde", "card": "carte"}
    found = ", ".join(f"{names[k]} « {v} »" for k, v in result.learned.items())
    notice = (
        (f'<p class="notice">Nouveau format mémorisé : {escape(found)}.</p>' if found else "") +
        f'<p class="notice" role="status"><strong>Import réussi.</strong> {result.inserted} nouvelles, {result.merged} déjà connues, '
        f'{result.internal} internes. <a href="/transactions">Voir les opérations</a>.</p>'
        + (f'<ul class="alert">{warnings}</ul>' if warnings else "")
    )
    return render(notice)


# ---- backup

def _restore_refused(reason: str, status: int = 400) -> HTMLResponse:
    return render(f'<p class="alert refused" role="alert"><strong>Rien n’a été restauré :</strong> {reason}.</p>', status)


@router.get("/backup/download")
def download() -> Response:
    with closing(connect()) as conn:
        content = backup.dump(conn)
    return Response(
        content,
        media_type="application/vnd.sqlite3",
        headers={"Content-Disposition": f'attachment; filename="finance-{date.today().isoformat()}.sqlite"'},
    )


@router.post(RESTORE_PATH, response_class=HTMLResponse)
def restore(file: UploadFile = File(...), confirm: str = Form("")) -> HTMLResponse:
    if not confirm:
        return _restore_refused("cochez la case de confirmation")
    content = file.file.read(MAX_BACKUP_BYTES + 1)
    if len(content) > MAX_BACKUP_BYTES:
        return _restore_refused("le fichier est trop volumineux", 413)
    try:
        with closing(connect()) as conn:
            count = backup.restore(conn, content, data_dir())
    except ValueError:
        return _restore_refused("ce fichier n’est pas une sauvegarde de cet outil")
    except Exception:  # noqa: BLE001 - details could hold a path
        return _restore_refused("la restauration a échoué", 500)
    return render(f'<p class="notice" role="status"><strong>Sauvegarde restaurée :</strong> {count} opérations.</p>')

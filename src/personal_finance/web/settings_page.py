"""The settings page: importing files, the accounts, the money set aside, the profile and
the backup. The actions on files and accounts are in data_page.py."""

from __future__ import annotations

from contextlib import closing
from html import escape

from fastapi import APIRouter, Form
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from .. import advice, guests, llm, quota, service
from ..store import connect, guest_email, is_guest
from .advice_page import amount, typed
from .french import KINDS, day
from .layout import page
from .pages import MAX_FILE_BYTES, PRIVACY, _options
from . import advisor, auth

RESTORE_PATH = "/backup/restore"

router = APIRouter()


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


def _refused(notice: str, status: int = 400, text: str | None = None) -> HTMLResponse:
    return render(notice, status, text)


def _quota_panel() -> str:
    """For a guest: what is left this month, and asking the owner for more."""
    email = guest_email()
    if not email or not llm.configured():
        return ""
    now = quota.get(email)
    if now.remaining is None:
        text, form = "Vos demandes au Conseiller IA ne sont pas limitées.", ""
    else:
        text = f"Demandes restantes ce mois-ci : <strong>{now.remaining}</strong> sur {now.limit + now.extra}."
        form = ('<p class="notice" role="status">Votre demande est transmise à l’administrateur.</p>' if now.asked else
                '<form method="post" action="/profile/more"><button>Demander plus de demandes</button></form>')
    return f'<section class="panel stack" id="advisor"><h2>Conseiller IA</h2><p>{text}</p>{form}</section>'


def _delete_panel() -> str:
    """For a guest: leaving, with everything they stored here."""
    email = guest_email()
    if not email:
        return ""
    return (
        '<details class="panel" id="delete"><summary class="danger">Supprimer mon compte et mes données</summary>'
        '<form class="stack" method="post" action="/profile/delete">'
        "<p>Efface définitivement de ce site vos opérations, catégories, objectifs, profil et réglages, "
        "puis ferme votre accès. <strong>Aucun retour en arrière.</strong> Pour garder une copie, "
        '<a href="/settings#backup">téléchargez d’abord une sauvegarde</a>.</p>'
        '<p class="muted">Ce qui a déjà été envoyé à OpenAI par le Conseiller IA n’est pas concerné.</p>'
        f'<label>Pour confirmer, saisissez votre adresse ({escape(email)}) '
        '<input name="confirm" autocomplete="off" required></label>'
        '<button class="danger">Supprimer définitivement</button></form></details>'
    )


def _clear_panel() -> str:
    """Forget the text of the profile (the account and the operations stay)."""
    return (
        '<details class="panel" id="clear"><summary class="danger">Supprimer mon profil</summary>'
        '<form class="stack" method="post" action="/profile/clear">'
        "<p>Efface le texte de votre profil. Vos comptes et vos opérations ne sont pas touchés.</p>"
        '<label class="check danger"><input type="checkbox" name="sure" value="1" required> Oui, effacer mon profil</label>'
        '<button class="danger">Supprimer mon profil</button></form></details>'
    )


def _profile_panels(text: str, margin: str, savings: str) -> tuple[str, str]:
    """The money set aside, and what the owner says about their life."""
    money = (
        '<section class="panel" id="money"><h2>Argent mis de côté</h2>'
        '<form class="step" method="post" action="/profile/margin"><div class="what">'
        "<strong>Marge de sécurité</strong><small>Les conseils la laissent toujours de côté sur vos comptes courants.</small></div>"
        f'<div class="how"><input name="margin" inputmode="decimal" value="{margin}" aria-label="Marge de sécurité en euros"> €'
        '<button class="primary">Enregistrer</button></div></form>'
        '<form class="step" method="post" action="/profile/savings"><div class="what">'
        "<strong>Épargne de fin de mois</strong><small>Ce que vous voulez mettre en épargne chaque fin de mois. "
        "Un virement automatique déjà repéré dans « À venir » est déjà compté : ne l’ajoutez pas ici.</small></div>"
        f'<div class="how"><input name="savings" inputmode="decimal" value="{savings}" aria-label="Épargne de fin de mois en euros"> €'
        '<button class="primary">Enregistrer</button></div></form></section>'
    )
    profile = (
        '<form class="panel run" method="post" action="/profile" id="profile"><h2>Mon profil</h2>'
        '<p class="alert">Rappel : ce profil est envoyé à OpenAI tel que vous l’écrivez (seuls les IBAN, numéros de carte '
        "masqués et adresses e-mail sont remplacés). Évitez téléphone, adresse, noms complets et tout ce que vous "
        "ne voulez pas transmettre.</p>"
        "<p>Décrivez ce qui aide à comprendre vos dépenses : foyer et enfants, voiture, magasins des courses, "
        "logement, loisirs, abonnements, ou vos propres règles de classement.</p>"
        '<p class="muted">Il est conservé dans votre base privée et joint à chaque demande d’avis.</p>'
        f'<label>Mon profil <textarea name="profile" rows="16" maxlength="{service.MAX_PROFILE}">\n{escape(text)}</textarea></label>'
        '<p><button class="primary">Enregistrer</button></p></form>'
    )
    return money, profile


def render(notice: str = "", status: int = 200, text: str | None = None) -> HTMLResponse:
    """The settings page. `text`: a profile typed and refused, shown again."""
    with closing(connect()) as conn:
        accounts = service.list_accounts(conn)
        known = service.ofx_accounts(conn)
        margin = typed(advice.get_margin(conn))
        savings = typed(advice.get_savings(conn))
        if text is None:
            text = service.get_profile(conn)
    money, profile = _profile_panels(text, margin, savings)
    body = (
        f"{notice}{PRIVACY if is_guest() else ''}{_quota_panel()}"
        f"{_import_panel(accounts, known)}{_accounts_panel(accounts)}{money}{profile}{_backup_panel()}"
        '<section class="panel"><h2>Tutoriel</h2><div class="step"><div class="what"><strong>Découvrir le site</strong>'
        "<small>Le Conseiller IA, les onglets du site et l’import, en deux minutes.</small></div>"
        '<div class="how"><a class="pill" href="/?tutorial=1">Revoir le tutoriel</a></div></div></section>'
        f"{_delete_panel()}{_clear_panel()}"
        '<script src="/static/wait.js" defer></script>'
    )
    return HTMLResponse(page("Réglages", body, "/settings"), status_code=status)


@router.get("/settings", response_class=HTMLResponse)
def show(saved: str = "", renamed: str = "", deleted: str = "") -> HTMLResponse:
    told = ("Réglages enregistrés." if saved else "Compte enregistré." if renamed
            else "Compte supprimé." if deleted else "")
    return render(f'<p class="notice" role="status">{told}</p>' if told else "")


@router.get("/data")
def old_data() -> Response:
    return RedirectResponse("/settings", status_code=303)


@router.get("/profile")
def old_profile() -> Response:
    return RedirectResponse("/settings#profile", status_code=303)


@router.get("/import")
def old_import() -> Response:
    return RedirectResponse("/settings#import", status_code=303)


@router.get("/backup")
def old_backup() -> Response:
    return RedirectResponse("/settings#backup", status_code=303)


@router.post("/profile")
def save_profile(profile: str = Form("")) -> Response:
    with closing(connect()) as conn:
        try:
            service.set_profile(conn, profile)
        except ValueError:  # what was typed is shown again, not lost
            return _refused(
                f'<p class="alert refused" role="alert">Profil non enregistré : {service.MAX_PROFILE} '
                "caractères affichables au maximum.</p>", 400, profile
            )
    return RedirectResponse("/settings?saved=1", status_code=303)


@router.post("/profile/clear")
def clear_profile(sure: str = Form("")) -> Response:
    if sure == "1":
        with closing(connect()) as conn:
            service.set_profile(conn, "")
    return RedirectResponse("/settings?saved=1" if sure == "1" else "/settings", status_code=303)


@router.post("/profile/more")
def ask_for_more() -> Response:
    email = guest_email()
    if email:
        try:
            quota.ask_more(email)
        except quota.UnreadableQuota:
            return _refused('<p class="alert refused" role="alert">Demande non transmise : '
                                 "prévenez l’administrateur.</p>", 500)
    return RedirectResponse("/settings#advisor", status_code=303)


@router.post("/profile/delete")
def delete_account(confirm: str = Form("")) -> Response:
    def refused(text: str, status: int = 400) -> HTMLResponse:
        return _refused(f'<p class="alert refused" role="alert">Rien n’a été supprimé : {text}.</p>', status)

    email = guest_email()
    if not email:
        return refused("le compte administrateur ne se supprime pas ici", 403)
    if confirm.strip().lower() != email:
        return refused("l’adresse saisie ne correspond pas")
    if not advisor.RUNNING.acquire(blocking=False):  # an answer on its way would be written back
        return refused("une demande au Conseiller IA est en cours, réessayez ensuite", 409)
    try:
        guests.delete_account(email)
    except (OSError, ValueError):
        return HTMLResponse(page("Réglages", '<p class="alert refused" role="alert">La suppression a échoué, '
                                 "peut-être en partie : prévenez l’administrateur.</p>", "/settings"), status_code=500)
    finally:
        advisor.RUNNING.release()
    response = RedirectResponse("/signin?deleted=1", status_code=303)
    auth.forget_session(response)
    return response


@router.post("/profile/margin")
def save_margin(margin: str = Form("")) -> Response:
    try:
        cents = amount(margin[:30]) or 0
    except ValueError:
        return _refused('<p class="alert refused" role="alert">Marge non enregistrée : montant illisible.</p>', 400)
    with closing(connect()) as conn:
        advice.set_margin(conn, cents)
    return RedirectResponse("/settings?saved=1", status_code=303)


@router.post("/profile/savings")
def save_savings(savings: str = Form("")) -> Response:
    try:
        cents = amount(savings[:30]) or 0
    except ValueError:
        return _refused('<p class="alert refused" role="alert">Épargne non enregistrée : montant illisible.</p>', 400)
    with closing(connect()) as conn:
        advice.set_savings(conn, cents)
    return RedirectResponse("/settings?saved=1", status_code=303)

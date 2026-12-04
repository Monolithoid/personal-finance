"""Download the whole ledger, or put a downloaded copy back."""

from __future__ import annotations

from contextlib import closing
from datetime import date

from fastapi import APIRouter, File, Form, UploadFile
from fastapi.responses import HTMLResponse, Response

from .. import backup
from ..store import connect, data_dir
from .layout import page

MAX_BACKUP_BYTES = 12 * 1024 * 1024  # decades of operations; /tmp in the container is small
RESTORE_PATH = "/backup/restore"

router = APIRouter()


def _page(notice: str = "", status: int = 200) -> HTMLResponse:
    body = (
        f"{notice}"
        '<section class="panel stack"><h2>Télécharger</h2>'
        "<p>Un fichier qui contient tout : opérations, catégories, profil.</p>"
        '<p class="alert">Il n’est pas chiffré et contient vos références bancaires : gardez-le en lieu sûr.</p>'
        '<p><a class="pill" href="/backup/download">Télécharger une sauvegarde</a></p></section>'
        f'<form class="panel stack" method="post" action="{RESTORE_PATH}" enctype="multipart/form-data">'
        "<h2>Restaurer</h2><p>Remplace <strong>toutes</strong> les données du site par celles du fichier. "
        "L’état remplacé est gardé dans le dossier de données, jusqu’à la restauration suivante.</p>"
        '<label>Sauvegarde <input type="file" name="file" accept=".sqlite" required></label>'
        '<label class="check"><input type="checkbox" name="confirm" value="1" required> Remplacer mes données</label>'
        "<button>Restaurer</button></form>"
    )
    return HTMLResponse(page("Sauvegarde", body, "/backup"), status_code=status)


def _refused(reason: str, status: int = 400) -> HTMLResponse:
    return _page(f'<p class="alert refused" role="alert"><strong>Rien n’a été restauré :</strong> {reason}.</p>', status)


@router.get("/backup", response_class=HTMLResponse)
def show() -> HTMLResponse:
    return _page()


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
        return _refused("cochez la case de confirmation")
    content = file.file.read(MAX_BACKUP_BYTES + 1)
    if len(content) > MAX_BACKUP_BYTES:
        return _refused("le fichier est trop volumineux", 413)
    try:
        with closing(connect()) as conn:
            count = backup.restore(conn, content, data_dir())
    except ValueError:
        return _refused("ce fichier n’est pas une sauvegarde de cet outil")
    except Exception:  # noqa: BLE001 - details could hold a path
        return _refused("la restauration a échoué", 500)
    return _page(f'<p class="notice" role="status"><strong>Sauvegarde restaurée :</strong> {count} opérations.</p>')

"""Contador de uso, por PC y por día: facturas leídas con IA, solicitudes a OpenAI y facturas cargadas en el ERP.

Se cuenta en contador_local.json (al lado del .exe) y se sube a GitHub (contador/<pc>.json) cada tanto: cada PC
escribe solo su archivo, así dos PCs nunca se pisan. La ventana del contador junta los archivos de todas.
"""
import re
import socket
import threading
from datetime import date

from . import github
from .config import BASE, escribir_json, leer_json

ARCHIVO = BASE / "contador_local.json"
CAMPOS = ("lecturas", "solicitudes", "cargadas")
_lock = threading.Lock()
_usuario = ""


def pc_id() -> str:
    return re.sub(r"[^A-Za-z0-9_-]+", "-", f"{_usuario or 'sin-usuario'}-{socket.gethostname()}").strip("-").lower()


def definir_usuario(usuario: str) -> None:
    global _usuario
    _usuario = (usuario or "").strip()


def _leer() -> dict:
    try:
        d = leer_json(ARCHIVO, None)
    except RuntimeError:
        d = None
    return d if isinstance(d, dict) and "dias" in d else {"dias": {}}


def sumar(campo: str, n: int = 1) -> None:
    """Se puede llamar desde cualquier hilo."""
    hoy = date.today().isoformat()
    with _lock:
        d = _leer()
        dia = d["dias"].setdefault(hoy, {c: 0 for c in CAMPOS})
        dia[campo] = dia.get(campo, 0) + n
        d.update(pc=pc_id(), usuario=_usuario, pendiente=True)
        escribir_json(ARCHIVO, d)


def sincronizar() -> bool:
    """Sube lo de esta PC a GitHub (si hay algo nuevo). Devuelve si subió. Sin token o sin internet, no hace nada."""
    if not github.disponible():
        return False
    with _lock:
        d = _leer()
        if not d.get("pendiente"):
            return False
        d["pc"], d["usuario"] = pc_id(), _usuario
    ruta = f"contador/{d['pc']}.json"
    _previo, sha = github.leer_json(ruta)
    github.escribir_json(ruta, {"pc": d["pc"], "usuario": d["usuario"], "dias": d["dias"]}, sha,
                         f"Contador de {d['pc']}")
    with _lock:
        actual = _leer()
        if actual["dias"] == d["dias"]:  # si mientras subía se contó algo más, queda pendiente para la próxima
            actual["pendiente"] = False
            escribir_json(ARCHIVO, actual)
    return True


def todos() -> list[dict]:
    """Los contadores de todas las PCs (de GitHub; el de esta PC, con lo último aunque no se haya subido)."""
    res = []
    if github.disponible():
        for ruta in github.listar("contador"):
            datos, _sha = github.leer_json(ruta)
            if datos and datos.get("pc") != pc_id():
                res.append(datos)
    local = _leer()
    res.append({"pc": pc_id(), "usuario": _usuario, "dias": local["dias"], "esta_pc": True})
    return res

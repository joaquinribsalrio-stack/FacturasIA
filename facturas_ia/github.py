"""El repositorio privado de FacturasIA en GitHub: actualizaciones del programa y contador compartido.

- Actualizaciones: cada versión nueva se publica como "release" con el FacturasIA.exe adjunto.
- Contador: cada PC guarda su archivo en contador/<pc>.json (cada una escribe solo el suyo: no se pisan).

El token va adentro del .exe (secreto.py, que se arma al compilar desde github_token.txt y no se sube al
repositorio). Tiene que ser un token "fine-grained" con acceso SOLO a este repositorio (Contents: leer y escribir).
"""
import base64
import json
import os
import urllib.error
import urllib.request
from pathlib import Path

DUENO, REPO = "joaquinribsalrio-stack", "FacturasIA"
API = f"https://api.github.com/repos/{DUENO}/{REPO}"


class ErrorGitHub(Exception):
    pass


def token() -> str:
    """El del .exe (secreto.py); para probar sin compilar, github_token.txt o la variable FACTURAS_IA_GITHUB."""
    try:
        from .secreto import GITHUB_TOKEN
        if GITHUB_TOKEN:
            return GITHUB_TOKEN
    except ImportError:
        pass
    if os.environ.get("FACTURAS_IA_GITHUB"):
        return os.environ["FACTURAS_IA_GITHUB"]
    from .config import BASE
    archivo = BASE / "github_token.txt"
    return archivo.read_text(encoding="utf-8").strip() if archivo.exists() else ""


def disponible() -> bool:
    return bool(token())


def _cabeceras(acepta="application/vnd.github+json") -> dict:
    t = token()
    if not t:
        raise ErrorGitHub("Esta copia de FacturasIA no tiene el acceso a GitHub (falta el token al compilar).")
    return {"Authorization": f"Bearer {t}", "Accept": acepta, "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "FacturasIA"}


def _pedir(metodo: str, ruta: str, cuerpo: dict | None = None, timeout=30):
    req = urllib.request.Request(API + ruta, method=metodo, headers=_cabeceras(),
                                 data=json.dumps(cuerpo).encode() if cuerpo is not None else None)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            contenido = r.read()
            return json.loads(contenido) if contenido else {}
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None
        try:
            msg = json.loads(e.read()).get("message", "")
        except Exception:
            msg = ""
        if e.code == 401:
            raise ErrorGitHub("GitHub rechazó el token (venció o se borró): hay que generar uno nuevo y volver a "
                              "compilar FacturasIA.")
        if e.code == 403:
            raise ErrorGitHub(f"GitHub no dio permiso: {msg or 'revisá los permisos del token'}")
        raise ErrorGitHub(f"GitHub respondió error {e.code}: {msg}")
    except (urllib.error.URLError, TimeoutError) as e:
        raise ErrorGitHub(f"No se pudo conectar con GitHub ({getattr(e, 'reason', e)}). ¿Hay internet?")


# ---------- actualizaciones ----------
def version_tupla(v: str) -> tuple:
    return tuple(int(x) for x in v.strip().lstrip("vV").split(".") if x.isdigit())


def ultima_version() -> dict | None:
    """{version, notas, asset_id, tamano} de la última versión publicada (None si no hay ninguna)."""
    r = _pedir("GET", "/releases/latest")
    if not r:
        return None
    exe = next((a for a in r.get("assets", []) if a["name"].lower().endswith(".exe")), None)
    if not exe:
        return None
    return {"version": r["tag_name"].lstrip("vV"), "notas": r.get("body") or "", "asset_id": exe["id"],
            "tamano": exe["size"]}


class _SinRedireccion(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


def descargar(asset_id: int, destino: Path, avance=None) -> None:
    """Baja el .exe de la versión. GitHub redirige a un link firmado que se pide SIN el token (si no, lo rechaza)."""
    req = urllib.request.Request(f"{API}/releases/assets/{asset_id}",
                                 headers=_cabeceras("application/octet-stream"))
    opener = urllib.request.build_opener(_SinRedireccion)
    try:
        with opener.open(req, timeout=60) as r:  # a veces lo da directo
            _guardar(r, destino, avance)
            return
    except urllib.error.HTTPError as e:
        if e.code not in (301, 302, 303, 307, 308):
            raise ErrorGitHub(f"GitHub respondió error {e.code} al bajar la actualización.")
        url = e.headers["Location"]
    except (urllib.error.URLError, TimeoutError) as e:
        raise ErrorGitHub(f"No se pudo conectar con GitHub ({getattr(e, 'reason', e)}).")
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "FacturasIA"}),
                                    timeout=60) as r:
            _guardar(r, destino, avance)
    except (urllib.error.URLError, TimeoutError) as e:
        raise ErrorGitHub(f"Se cortó la descarga ({getattr(e, 'reason', e)}). Probá de nuevo.")


def _guardar(r, destino: Path, avance):
    total = int(r.headers.get("Content-Length") or 0)
    hecho = 0
    tmp = destino.with_suffix(destino.suffix + ".parcial")
    with open(tmp, "wb") as f:
        while True:
            bloque = r.read(1 << 20)
            if not bloque:
                break
            f.write(bloque)
            hecho += len(bloque)
            if avance:
                avance(hecho, total)
    if total and hecho != total:
        tmp.unlink(missing_ok=True)
        raise ErrorGitHub("La descarga quedó incompleta. Probá de nuevo.")
    tmp.replace(destino)


# ---------- archivos del repositorio (contador) ----------
def leer_json(ruta: str):
    """(datos, sha) del archivo del repositorio, o (None, None) si no existe."""
    r = _pedir("GET", f"/contents/{ruta}")
    if not r or "content" not in r:
        return None, None
    return json.loads(base64.b64decode(r["content"]).decode("utf-8")), r["sha"]


def escribir_json(ruta: str, datos, sha: str | None, mensaje: str) -> str:
    cuerpo = {"message": mensaje, "content": base64.b64encode(
        json.dumps(datos, ensure_ascii=False, indent=1).encode("utf-8")).decode()}
    if sha:
        cuerpo["sha"] = sha
    r = _pedir("PUT", f"/contents/{ruta}", cuerpo)
    return r["content"]["sha"]


def listar(carpeta: str) -> list[str]:
    r = _pedir("GET", f"/contents/{carpeta}")
    return [x["path"] for x in (r or []) if x.get("type") == "file"]

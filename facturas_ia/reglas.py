"""Equivalencias concepto de caja -> proveedor / categoría / producto del ERP.

Una regla aplica si cada palabra del patrón es el comienzo de alguna palabra
del concepto ("JORNAL" aplica a "JORNALES LANUS"). Si aplican varias, gana la
más específica (más palabras).
"""
import re
import unicodedata
from collections import Counter

from .config import ARCH_REGLAS, escribir_json, leer_json

REGLAS_INICIALES = [
    # Movimientos internos: nunca se cargan
    {"patron": "CANJE", "cargar": False},
    {"patron": "PASE CAJA", "cargar": False},
    {"patron": "PASE DE CAJA", "cargar": False},
    {"patron": "DEPOSITO", "cargar": False},
    {"patron": "CAMBIO DOLARES", "cargar": False},
    {"patron": "CAMBIO A DOLARES", "cargar": False},
    {"patron": "DOLARES PAGO TARJETA", "cargar": False},
    # Verificada contra los maestros del ERP
    {"patron": "LEÑA", "cargar": True, "proveedor": "LEÑA", "categoria": "OTROS", "producto": "LEÑA"},
]


def normalizar(txt: str) -> str:
    t = unicodedata.normalize("NFKD", txt.upper())
    t = "".join(c for c in t if not unicodedata.combining(c))
    t = re.sub(r"[^A-Z0-9 ]+", " ", t)
    return re.sub(r"\s+", " ", t).strip()


def cargar_reglas() -> list[dict]:
    reglas = leer_json(ARCH_REGLAS, None)
    if reglas is None:
        reglas = list(REGLAS_INICIALES)
        escribir_json(ARCH_REGLAS, reglas)
    return reglas


def guardar_regla(reglas: list[dict], nueva: dict) -> None:
    pat = normalizar(nueva["patron"])
    reglas[:] = [r for r in reglas if normalizar(r["patron"]) != pat]
    reglas.append(nueva)
    escribir_json(ARCH_REGLAS, reglas)


def _aplica(patron: str, concepto: str) -> bool:
    palabras = concepto.split()
    return all(any(w.startswith(p) for w in palabras) for p in patron.split())


def regla_para(concepto: str, reglas: list[dict]) -> dict | None:
    c = normalizar(concepto)
    candidatas = [r for r in reglas if _aplica(normalizar(r["patron"]), c)]
    if not candidatas:
        return None
    return max(candidatas, key=lambda r: (len(normalizar(r["patron"]).split()), len(r["patron"])))


def historial_proveedores(ocs: list[dict]) -> dict[str, list[str]]:
    """Proveedor -> [categoría, producto] más usados en las OC existentes."""
    cont: dict[str, Counter] = {}
    for oc in ocs:
        for l in oc.get("lineas", []):
            if l.get("categoria") and l.get("producto"):
                cont.setdefault(oc["proveedor"], Counter())[(l["categoria"], l["producto"])] += 1
    return {p: list(c.most_common(1)[0][0]) for p, c in cont.items()}


def resolver(concepto: str, reglas: list[dict], maestros: dict | None) -> dict:
    """Devuelve {fuente, cargar, proveedor, categoria, producto, patron}.

    fuente: 'regla' (confirmada por el usuario), 'sugerido' (adivinado por nombre
    de proveedor + historial; hay que confirmarlo) o None (sin equivalencia).
    """
    r = regla_para(concepto, reglas)
    if r:
        return {"fuente": "regla", "cargar": r.get("cargar", True), "patron": r["patron"],
                "proveedor": r.get("proveedor"), "categoria": r.get("categoria"), "producto": r.get("producto")}
    vacio = {"fuente": None, "cargar": True, "patron": None, "proveedor": None, "categoria": None, "producto": None}
    if not maestros:
        return vacio
    c = normalizar(concepto)
    mejor = None
    for p in maestros["proveedores"]:
        np_ = normalizar(p)
        if np_ and (c == np_ or c.startswith(np_ + " ")) and (not mejor or len(np_) > len(normalizar(mejor))):
            mejor = p
    if not mejor:
        return vacio
    cat, prod = maestros["historial"].get(mejor, [None, None])
    if cat and prod not in maestros["productos"].get(cat, []):
        cat = prod = None
    return {**vacio, "fuente": "sugerido", "proveedor": mejor, "categoria": cat, "producto": prod}


def mapeo_completo(m: dict) -> bool:
    return m["fuente"] == "regla" and m["cargar"] and all(m.get(k) for k in ("proveedor", "categoria", "producto"))

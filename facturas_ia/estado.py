"""Registro local de cargas y comprobantes adjuntos.

En modo prueba (Demo) el registro vive solo en memoria: el Demo del ERP se
borra al cerrar el navegador, así que guardarlo daría estados falsos.
"""
from datetime import datetime

from .config import (ARCH_COLA_MANUAL, ARCH_COMPROBANTES, ARCH_ESTADO, ARCH_NC_PENDIENTES, CARPETA_NC_PENDIENTES,
                     escribir_json, leer_json)


class Registro:
    def __init__(self, demo: bool):
        self.demo = demo
        self.datos: dict = {} if demo else leer_json(ARCH_ESTADO, {})

    def get(self, mov_id: str) -> dict:
        return self.datos.get(mov_id, {})

    def set(self, mov_id: str, **campos) -> None:
        d = self.datos.setdefault(mov_id, {})
        d.update(campos, actualizado=datetime.now().isoformat(timespec="seconds"))
        if not self.demo:
            escribir_json(ARCH_ESTADO, self.datos)


class Comprobantes:
    """mov_id -> {archivo, numero, neto, alicuota}. Sin entrada = pago sin factura."""

    def __init__(self):
        self.datos: dict = leer_json(ARCH_COMPROBANTES, {})

    def get(self, mov_id: str) -> dict | None:
        return self.datos.get(mov_id)

    def set(self, mov_id: str, comp: dict | None) -> None:
        if comp:
            self.datos[mov_id] = comp
        else:
            self.datos.pop(mov_id, None)
        escribir_json(ARCH_COMPROBANTES, self.datos)


class ColaManual:
    """Operaciones de la carga manual, guardadas en disco para no perderlas si algo se corta.

    Cada operación conserva su id: si falla y se vuelve a cargar, retoma la misma OC.
    """

    def __init__(self):
        self.items: list[dict] = leer_json(ARCH_COLA_MANUAL, [])

    def guardar(self) -> None:
        escribir_json(ARCH_COLA_MANUAL, self.items)

    def del_modo(self, demo: bool) -> list[dict]:
        modo = "demo" if demo else "real"
        return [it for it in self.items if it["modo"] == modo]

    def buscar(self, op_id: str) -> dict | None:
        return next((it for it in self.items if it["id"] == op_id), None)


def importes_factura(importe_caja: float, comp: dict | None) -> dict:
    """Neto, IVA, otros impuestos y total a registrar. Sin factura: S/N, IVA 0, neto = lo pagado."""
    if not comp or comp.get("neto") in (None, ""):
        return {"numero": (comp or {}).get("numero", ""), "neto": importe_caja, "alicuota": 0.0,
                "iva": 0.0, "otros": 0.0, "total": importe_caja}
    neto = float(comp["neto"])
    ali = float(comp.get("alicuota", 0.21))
    otros = float(comp.get("otros") or 0)
    # Si viene el IVA exacto de la factura (ej. varias alícuotas) se usa ese
    iva = round(float(comp["iva"]), 2) if comp.get("iva") is not None else round(neto * ali, 2)
    return {"numero": comp.get("numero", ""), "neto": neto, "alicuota": ali, "iva": iva, "otros": otros,
            "total": round(neto + iva + otros, 2)}


def total_a_pagar(fac: dict, comp: dict | None) -> float:
    """Total de la factura menos las notas de crédito que se cargan con ella."""
    return round(fac["total"] - sum(nc["total"] for nc in (comp or {}).get("ncs", [])), 2)


class NCPendientes:
    """Notas de crédito que todavía no se pueden agregar a su OC (el ERP las acepta recién cuando la OC está
    recibida o facturada, y antes del pago). Quedan guardadas, con una copia del archivo, y se agregan solas
    al cargar la factura de esa OC, o se ofrecen al conectar si la factura se cargó por otro lado.

    oc_id -> {"oc_numero", "proveedor", "ncs": [{numero, fecha, neto, alicuota, iva, otros, total, archivo, mov_id}]}
    """

    def __init__(self, demo: bool):
        self.demo = demo
        self.datos: dict = {} if demo else leer_json(ARCH_NC_PENDIENTES, {})

    def _guardar(self):
        if not self.demo:
            escribir_json(ARCH_NC_PENDIENTES, self.datos)

    def guardar(self, oc_id: str, oc_numero: str, proveedor: str, ncs: list[dict], mov_id: str = "") -> list[str]:
        """Agrega las NC (sin repetir número). Devuelve los números agregados."""
        import shutil
        from pathlib import Path
        d = self.datos.setdefault(oc_id, {"oc_numero": oc_numero, "proveedor": proveedor, "ncs": []})
        nuevas = []
        for nc in ncs:
            if any(x["numero"] == nc["numero"] for x in d["ncs"]):
                continue
            nc = dict(nc, mov_id=nc.get("mov_id") or mov_id)
            origen = Path(nc["archivo"])
            if not self.demo and origen.exists():
                CARPETA_NC_PENDIENTES.mkdir(exist_ok=True)
                copia = CARPETA_NC_PENDIENTES / f"{oc_id}_{origen.name}"
                if copia.resolve() != origen.resolve():
                    shutil.copy2(origen, copia)
                nc["archivo"] = str(copia)
            d["ncs"].append(nc)
            nuevas.append(nc["numero"])
        self._guardar()
        return nuevas

    def de(self, oc_id: str) -> list[dict]:
        return list(self.datos.get(oc_id, {}).get("ncs", []))

    def quitar(self, oc_id: str, numero: str) -> None:
        d = self.datos.get(oc_id)
        if not d:
            return
        d["ncs"] = [x for x in d["ncs"] if x["numero"] != numero]
        if not d["ncs"]:
            self.datos.pop(oc_id)
        self._guardar()

    def todas(self) -> dict:
        return {k: dict(v, ncs=list(v["ncs"])) for k, v in self.datos.items()}

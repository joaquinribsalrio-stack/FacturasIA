"""Cruce de "Mis Comprobantes" de ARCA (recibidos) contra las OC del ERP.

ARCA tiene TODAS las facturas que le emitieron a cada CUIT: comparándolas con el ERP se ve qué
falta cargar, qué se cargó con otro importe y qué quedó cargado dos veces.

El archivo se descarga de ARCA > Mis Comprobantes > Recibidos > Exportar (Excel o CSV, a veces en
un .zip). Las columnas cambiaron con los años (IVA en una columna o separado por alícuota), así
que se reconocen por el nombre y no por la posición.
"""
import csv
import hashlib
import io
import re
import unicodedata
import zipfile
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path

from . import control
from .config import BASE, leer_json
from .facturas import ARCH_APRENDIDOS, TIPOS

CARPETA_HOJAS = BASE / "arca_hojas"  # hoja con los datos de ARCA, para las que se cargan sin el PDF

# Tipos de comprobante de ARCA que no están en facturas.TIPOS (notas de débito y recibos, por si aparecen)
TIPOS_EXTRA = {2: ("A", False), 7: ("B", False), 12: ("C", False), 52: ("M", False), 201: ("A", False),
               203: ("A", True), 206: ("B", False), 208: ("B", True), 211: ("C", False), 213: ("C", True)}

CARGADA, IMPORTE, DUPLICADA, FALTA, CERO = "cargada", "importe", "duplicada", "falta", "cero"


@dataclass
class Comprobante:
    fecha: date | None
    tipo: str          # como lo escribe ARCA ("1 - Factura A")
    letra: str
    es_nc: bool
    pto: int
    nro: int
    cuit: str          # del emisor (el proveedor)
    emisor: str
    neto: float
    iva: float
    total: float       # en pesos
    receptor: str = ""  # CUIT de la empresa que recibió (sale del título del archivo, si está)

    @property
    def numero(self) -> str:
        return f"{'NC ' if self.es_nc else ''}{self.letra}-{self.pto:05d}-{self.nro:08d}"

    @property
    def id_factura(self) -> str:
        """El mismo código que FacturasIA anota en la nota de la OC («ORDEN: F…»): CUIT + tipo + número."""
        clave = f"{self.cuit}|{self.letra}|{self.pto}|{self.nro}" + ("|NC" if self.es_nc else "")
        return "F" + hashlib.sha1(clave.encode()).hexdigest()[:9]


def _norm(t) -> str:
    t = unicodedata.normalize("NFD", str(t or "")).encode("ascii", "ignore").decode().lower()
    return re.sub(r"\s+", " ", t).strip()


def _num(x) -> float:
    """Importe como viene en el archivo: número de Excel, '1.234,56', '1234.56' o vacío."""
    if x is None or x == "":
        return 0.0
    if isinstance(x, (int, float)):
        return float(x)
    t = str(x).strip().replace("$", "").replace(" ", "")
    if not t:
        return 0.0
    if "," in t and "." in t:
        t = t.replace(".", "").replace(",", ".") if t.rfind(",") > t.rfind(".") else t.replace(",", "")
    elif "," in t:
        t = t.replace(",", ".")
    return float(t)


def _fecha(x) -> date | None:
    if isinstance(x, datetime):
        return x.date()
    if isinstance(x, date):
        return x
    for fmt in ("%d/%m/%Y", "%Y-%m-%d", "%d-%m-%Y"):
        try:
            return datetime.strptime(str(x).strip()[:10], fmt).date()
        except ValueError:
            pass
    return None


# ---------- lectura del archivo ----------
def _filas(ruta: Path) -> list[list]:
    """Todas las filas del archivo (Excel, CSV o .zip con un CSV adentro)."""
    suf = ruta.suffix.lower()
    if suf in (".xlsx", ".xlsm"):
        import openpyxl
        wb = openpyxl.load_workbook(ruta, read_only=True, data_only=True)
        return [list(f) for f in wb.worksheets[0].iter_rows(values_only=True)]
    if suf == ".zip":
        with zipfile.ZipFile(ruta) as z:
            nombre = next((n for n in z.namelist() if n.lower().endswith((".csv", ".txt"))), None)
            if not nombre:
                raise ValueError("el .zip no tiene un CSV adentro")
            crudo = z.read(nombre)
    else:
        crudo = ruta.read_bytes()
    texto = next((crudo.decode(c) for c in ("utf-8-sig", "cp1252", "latin-1") if _decodifica(crudo, c)), "")
    sep = max(";,\t", key=lambda s: texto[:2000].count(s))
    return [fila for fila in csv.reader(io.StringIO(texto), delimiter=sep)]


def _decodifica(crudo: bytes, codec: str) -> bool:
    try:
        crudo.decode(codec)
        return True
    except UnicodeDecodeError:
        return False


def _columnas(encabezado: list) -> dict:
    """Nombre lógico -> índice(s) de columna, según los títulos de ARCA."""
    t = [_norm(c) for c in encabezado]

    def una(*claves, excluir=()):
        for clave in claves:
            for i, c in enumerate(t):
                if clave in c and not any(x in c for x in excluir):
                    return i
        return None

    col = {
        "fecha": una("fecha de emision", "fecha"),
        "tipo": una("tipo de comprobante", "tipo comprobante", "tipo", excluir=("doc", "cambio")),
        "pto": una("punto de venta", "pto. vta", "pto vta"),
        "nro": una("numero desde", "nro. desde", "numero de comprobante", "numero", "nro.", excluir=("doc", "hasta")),
        "cuit": una("nro. doc. emisor", "doc. emisor", "cuit emisor", "nro doc emisor", "cuit"),
        "emisor": una("denominacion emisor", "denominacion", "razon social"),
        "moneda": una("moneda"),
        "cambio": una("tipo cambio", "tipo de cambio"),
        "total": una("imp. total", "importe total", "total", excluir=("iva", "neto", "tributo")),
        # IVA y neto: una columna con el total o una por alícuota (en ese caso se suman)
        "iva": una("total iva", "iva total") if una("total iva", "iva total") is not None
        else next((i for i, c in enumerate(t) if c in ("iva", "imp. iva")), None),
        "neto": una("neto gravado total", "total neto gravado"),
    }
    col["iva_partes"] = [i for i, c in enumerate(t) if re.fullmatch(r"(imp\. )?iva \d+([.,]\d+)? ?%", c)]
    col["neto_partes"] = [i for i, c in enumerate(t) if c.startswith(("imp. neto gravado", "neto gravado"))]
    faltan = [k for k in ("fecha", "tipo", "pto", "nro", "cuit", "total") if col[k] is None]
    if faltan:
        raise ValueError("no parece un archivo de Mis Comprobantes de ARCA (faltan columnas: " + ", ".join(faltan) + ")")
    return col


def _tipo(texto) -> tuple[str, bool] | None:
    """'1 - Factura A' / 'Nota de Crédito B' / '3' -> (letra, es_nc). None si no es factura/NC/ND."""
    t = _norm(texto)
    m = re.match(r"(\d+)", t)
    if m:
        cod = int(m.group(1))
        return TIPOS.get(cod) or TIPOS_EXTRA.get(cod)
    letra = (re.search(r"\b([abcm])\s*$", t) or [None, ""])[1].upper()
    if not letra or not re.search(r"factura|credito|debito", t):
        return None
    return letra, "credito" in t


def leer(ruta: Path) -> list[Comprobante]:
    filas = _filas(Path(ruta))
    i_enc = next((i for i, f in enumerate(filas[:15])
                  if sum(1 for c in f if re.search(r"fecha|punto de venta|tipo|emisor", _norm(c))) >= 3), None)
    if i_enc is None:
        raise ValueError("no se encontró la fila de títulos de ARCA (Fecha, Tipo, Punto de Venta, …)")
    receptor = next((m.group(0) for f in filas[:i_enc] for c in f
                     for m in [re.search(r"\b\d{11}\b", re.sub(r"(\d)-(\d)", r"\1\2", str(c or "")))] if m), "")
    col = _columnas(filas[i_enc])

    def celda(fila, k):
        i = col.get(k)
        return fila[i] if i is not None and i < len(fila) else None

    comps = []
    for f in filas[i_enc + 1:]:
        if not f or all(c in (None, "") for c in f):
            continue
        tipo = _tipo(celda(f, "tipo"))
        try:
            nro, pto = int(_num(celda(f, "nro"))), int(_num(celda(f, "pto")))
        except ValueError:
            continue
        if not tipo or not nro:
            continue  # totales al pie, recibos u otros comprobantes
        cambio = _num(celda(f, "cambio")) or 1.0
        moneda = _norm(celda(f, "moneda"))
        k = cambio if moneda and moneda not in ("pes", "$", "ars", "pesos") else 1.0
        iva = _num(celda(f, "iva")) if col.get("iva") is not None else sum(_num(f[i]) for i in col["iva_partes"]
                                                                            if i < len(f))
        neto = _num(celda(f, "neto")) if col.get("neto") is not None else sum(_num(f[i]) for i in col["neto_partes"]
                                                                              if i < len(f))
        comps.append(Comprobante(
            fecha=_fecha(celda(f, "fecha")), tipo=str(celda(f, "tipo") or ""), letra=tipo[0], es_nc=tipo[1],
            pto=pto, nro=nro, cuit=re.sub(r"\D", "", str(celda(f, "cuit") or "")).lstrip("0").rjust(11, "0"),
            emisor=str(celda(f, "emisor") or "").strip(), neto=round(neto * k, 2), iva=round(iva * k, 2),
            total=round(abs(_num(celda(f, "total"))) * k, 2), receptor=receptor))
    return comps


# ---------- cruce con el ERP ----------
def _digitos(x) -> str:
    return re.sub(r"\D", "", str(x or ""))


def mismo_numero(pto: int, nro: int, escrito: str) -> bool:
    """El número escrito de cualquier forma en el ERP: 'A-00005-00065096', 'NC A-0005-65096', '5-65096', '65096'."""
    d = _digitos(escrito).lstrip("0")
    return bool(d) and nro > 0 and d in {f"{pto}{nro:08d}".lstrip("0"), f"{pto}{nro}", str(nro)}


def _cerca(a: float, b: float) -> bool:
    return abs(abs(a) - abs(b)) <= max(1.0, abs(b) * 0.001)


def cruzar(comps: list[Comprobante], ocs: list[dict], maestros: dict) -> list[dict]:
    """Por comprobante: {comp, estado, proveedor, ocs: [números], total_erp, detalle}."""
    aprend = leer_json(ARCH_APRENDIDOS, {"proveedores": {}})
    por_cuit: dict[str, set] = {}
    for p in maestros.get("proveedores_det", []):
        if _digitos(p.get("cuit")):
            por_cuit.setdefault(_digitos(p["cuit"]).rjust(11, "0"), set()).add(p["proveedor"])
    for cuit, prov in aprend.get("proveedores", {}).items():
        por_cuit.setdefault(cuit, set()).add(prov)

    res = []
    for c in comps:
        provs = por_cuit.get(c.cuit, set())
        tipo_erp = "nc" if c.es_nc else "factura"
        hallados = [(o, x) for o in ocs if not provs or o["proveedor"] in provs
                    for x in o.get("comprobantes", []) if (x["tipo"] == "nc") == c.es_nc
                    and mismo_numero(c.pto, c.nro, x["numero"])]
        if not provs:  # proveedor desconocido: el número solo no alcanza, tiene que coincidir el importe
            hallados = [(o, x) for o, x in hallados if _cerca(x["monto"], c.total)]
        if not hallados:
            # Cargada con FacturasIA: la nota de la OC tiene el código de esta factura aunque el número esté
            # escrito de otra forma (o el proveedor del ERP no tenga el CUIT)
            hallados = [(o, x) for o in ocs if control.es_de(o.get("nota", ""), c.id_factura)
                        for x in o.get("comprobantes", []) if (x["tipo"] == "nc") == c.es_nc][:1]
        prov_txt = " / ".join(sorted(provs)) or ""
        fila = {"comp": c, "proveedor": prov_txt or (hallados[0][0]["proveedor"] if hallados else ""),
                "ocs": [o["numero"] for o, _ in hallados], "total_erp": None, "detalle": ""}
        if len({(o["id"], x.get("id") or x["numero"]) for o, x in hallados}) > 1:
            fila.update(estado=DUPLICADA, total_erp=sum(abs(x["monto"]) for _, x in hallados),
                        detalle=f"Cargada {len(hallados)} veces")
        elif hallados:
            o, x = hallados[0]
            fila["total_erp"] = abs(x["monto"])
            if _cerca(x["monto"], c.total):
                fila.update(estado=CARGADA)
            else:
                fila.update(estado=IMPORTE, detalle=f"En el ERP {abs(x['monto']):,.2f} y en ARCA {c.total:,.2f} "
                                                    f"(diferencia {c.total - abs(x['monto']):,.2f})")
        elif c.total < 0.01:
            fila.update(estado=CERO, detalle="En ARCA figura por $0: no hay nada que cargar")
        else:
            fila["estado"] = FALTA
            # Pista: una OC del mismo proveedor, cargada sin número (S/N) y por el mismo importe
            pista = next((o for o in ocs if provs and o["proveedor"] in provs for x in o.get("comprobantes", [])
                          if (x["tipo"] == "nc") == c.es_nc and _digitos(x["numero"]) == ""
                          and _cerca(x["monto"], c.total)), None)
            if pista:
                fila["detalle"] = f"¿Será la {pista['numero']}? Tiene una {tipo_erp} sin número por el mismo importe"
            elif not provs:
                fila["detalle"] = f"El CUIT {c.cuit} no está en el maestro de proveedores del ERP"
        res.append(fila)
    return res


def exportar(filas: list[dict], destino: Path) -> None:
    """Planilla de Excel con el resultado del cruce (para revisar o mandar)."""
    import openpyxl
    from openpyxl.styles import Font, PatternFill

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Cruce ARCA"
    titulos = ("Estado", "Fecha", "Comprobante", "CUIT emisor", "Emisor (ARCA)", "Total ARCA", "Proveedor ERP",
               "OC", "Total ERP", "Detalle")
    ws.append(titulos)
    for c in ws[1]:
        c.font = Font(bold=True, color="FFFFFF")
        c.fill = PatternFill("solid", fgColor="5D4037")
    colores = {CARGADA: "E6F4E4", IMPORTE: "FFF3C9", DUPLICADA: "FFE4C2", FALTA: "FDE3E1", CERO: "EFEFED"}
    for f in filas:
        c = f["comp"]
        ws.append((ESTADOS[f["estado"]], c.fecha, c.numero, c.cuit, c.emisor,
                   -c.total if c.es_nc else c.total, f["proveedor"], ", ".join(f["ocs"]),
                   None if f["total_erp"] is None else (-f["total_erp"] if c.es_nc else f["total_erp"]), f["detalle"]))
        for cel in ws[ws.max_row]:
            cel.fill = PatternFill("solid", fgColor=colores[f["estado"]])
        ws.cell(ws.max_row, 2).number_format = "DD/MM/YYYY"
        for k in (6, 9):
            ws.cell(ws.max_row, k).number_format = '#,##0.00'
    for letra, ancho in zip("ABCDEFGHIJ", (16, 11, 22, 14, 34, 14, 24, 16, 14, 60)):
        ws.column_dimensions[letra].width = ancho
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = ws.dimensions
    wb.save(destino)


ESTADOS = {FALTA: "❌ No está en el ERP", IMPORTE: "⚠ Importe distinto", DUPLICADA: "⚠ Cargada dos veces",
           CARGADA: "✅ Cargada", CERO: "➖ En $0"}


def hoja_comprobante(c: Comprobante) -> Path:
    """Para cargar sin el PDF: una hoja con los datos del comprobante según ARCA (el ERP exige un archivo).

    Dice claramente que no es la factura original, sino lo que figura en Mis Comprobantes."""
    from PIL import Image, ImageDraw, ImageFont
    CARPETA_HOJAS.mkdir(exist_ok=True)
    destino = CARPETA_HOJAS / f"ARCA {c.cuit} {c.numero.replace(' ', '_')}.png"
    img = Image.new("RGB", (1240, 1754), "white")  # A4 a 150 ppp
    d = ImageDraw.Draw(img)
    try:
        grande, media, chica = (ImageFont.truetype("segoeuib.ttf", 56), ImageFont.truetype("segoeui.ttf", 38),
                                ImageFont.truetype("segoeui.ttf", 30))
    except OSError:
        grande = media = chica = ImageFont.load_default()
    pesos = lambda x: "$ " + f"{x:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")  # noqa: E731
    d.text((90, 110), "COMPROBANTE SEGÚN ARCA", fill="black", font=grande)
    d.text((90, 190), "Datos de Mis Comprobantes (recibidos). NO es la factura original del proveedor.",
           fill="#555555", font=chica)
    d.line((90, 250, 1150, 250), fill="#999999", width=3)
    filas = [("Tipo", c.tipo or (("Nota de crédito " if c.es_nc else "Factura ") + c.letra)),
             ("Número", c.numero), ("Fecha", c.fecha.strftime("%d/%m/%Y") if c.fecha else "—"),
             ("CUIT emisor", c.cuit), ("Emisor", c.emisor[:34]), ("CUIT receptor", c.receptor or "—"),
             ("Neto gravado", pesos(c.neto)), ("IVA", pesos(c.iva)),
             ("Otros (total − neto − IVA)", pesos(max(0.0, c.total - c.neto - c.iva))), ("TOTAL", pesos(c.total))]
    y = 300
    for k, v in filas:
        d.text((90, y), k, fill="#555555", font=media)
        d.text((560, y), str(v), fill="black", font=media)
        y += 78
    d.text((90, y + 60), f"Generada por FacturasIA el {date.today():%d/%m/%Y} para cargar la OC sin el PDF.",
           fill="#555555", font=chica)
    img.save(destino)
    return destino

"""Lectura de facturas de proveedores (gratis, sin IA) y asociación con los maestros del ERP.

- PDF electrónico: se lee el texto (pdfplumber) con el formato de "Comprobantes en línea" de ARCA.
- QR de ARCA: se decodifica (OpenCV) para validar CUIT, número y total.
- Proveedor por CUIT; productos por equivalencias aprendidas, historial del proveedor y parecido de texto.
"""
import base64
import hashlib
import json
import re
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path

from .config import BASE, escribir_json, leer_json
from .reglas import normalizar

ARCH_APRENDIDOS = BASE / "facturas_aprendidas.json"
CARPETA_UNIDAS = BASE / "facturas_unidas"  # PDF armado con las hojas de una factura en fotos
CENTROS = ("AJO", "NYMA", "TUYA", "CDC")
HOJA = "<<<HOJA>>>"  # separa las hojas de una misma factura en el texto leído


@dataclass
class Item:
    codigo: str
    descripcion: str
    cantidad: float
    unidad: str
    precio: float
    bonif: float
    subtotal: float
    alicuota: float | None
    dudoso: bool = False  # reconstruido desde una foto: hay que revisarlo


@dataclass
class Factura:
    archivo: str
    letra: str = ""
    pto: int = 0
    nro: int = 0
    fecha: date | None = None
    cuit_emisor: str = ""
    razon_social: str = ""
    fantasia: str = ""
    cuit_receptor: str = ""
    receptor: str = ""
    items: list[Item] = field(default_factory=list)
    neto: float = 0.0
    iva: dict = field(default_factory=dict)   # alícuota -> importe
    otros: float = 0.0
    total: float = 0.0
    cae: str = ""
    qr: dict | None = None
    es_nc: bool = False
    es_foto: bool = False
    resolucion: tuple = ()
    iva_inferido: bool = False
    hojas: list[str] = field(default_factory=list)  # archivos originales si la factura vino en varias hojas
    avisos: list[str] = field(default_factory=list)
    por_ia: bool = False  # leída con OpenAI (ia.py)
    desc_general: float = 0.0      # descuento sobre el total de la factura (en pesos), ya repartido en los ítems
    desc_general_pct: float = 0.0  # ese descuento como % de la suma de los ítems
    bonif_corregidas: int = 0      # renglones a los que se les aplicó su bonificación (venían sin aplicar)

    @property
    def numero(self) -> str:
        return f"{self.letra}-{self.pto:05d}-{self.nro:08d}"

    @property
    def numero_erp(self) -> str:
        """Como se anota en el ERP. La NC lleva 'NC': su numeración es aparte de la de las facturas."""
        return f"NC {self.numero}" if self.es_nc else self.numero

    @property
    def iva_total(self) -> float:
        return round(sum(self.iva.values()), 2)

    @property
    def id(self) -> str:
        """Fijo por factura (CUIT + tipo + número): cargar dos veces la misma factura retoma la misma OC."""
        clave = f"{self.cuit_emisor}|{self.letra}|{self.pto}|{self.nro}" + ("|NC" if self.es_nc else "")
        return "F" + hashlib.sha1(clave.encode()).hexdigest()[:9]


RE_NUM = re.compile(r"\d[\d.,]*\d|\d")


def num(txt: str) -> float:
    """Número en formato argentino o inglés: '1.686,74', '25,339.37', '74800,00', '21.60', '160'."""
    t = txt.strip().replace("$", "").replace(" ", "").rstrip("%")
    seps = [i for i, c in enumerate(t) if c in ".,"]
    if not seps:
        return float(t)
    ult = seps[-1]
    decimales = len(t) - ult - 1
    # El último separador es el decimal si lo siguen 1 o 2 dígitos ('21.6', '74800,00', '25,339.37');
    # con 3 dígitos es de miles ('1.686'). Los demás separadores son de miles, aunque el OCR
    # se haya comido alguno ('1.001690.39').
    entero = "".join(c for c in t[:ult] if c.isdigit())
    if decimales in (1, 2):
        return float(f"{entero}.{t[ult + 1:]}")
    return float(entero + t[ult + 1:])


num_ar = num  # compatibilidad


# ---------- lectura ----------
def _paginas(ruta: Path) -> tuple[list[str], list[int]]:
    """(texto de cada hoja, hojas de la primera copia). Las facturas suelen repetir ORIGINAL / DUPLICADO /
    TRIPLICADO: alcanza con la primera copia, que puede ocupar varias hojas (los ítems siguen en la hoja 2
    con el mismo encabezado). Sin esas palabras, solo la primera hoja."""
    import pdfplumber
    with pdfplumber.open(str(ruta)) as pdf:
        textos = [p.extract_text() or "" for p in pdf.pages]

    def copia(texto):
        m = re.search(r"\b(ORIGINAL|DUPLICADO|TRIPLICADO|CUADRUPLICADO)\b", "\n".join(texto.splitlines()[:3]))
        return m.group(1) if m else None
    primera = copia(textos[0]) if textos else None
    if not primera:
        return textos, [0] if textos else []
    return textos, [i for i, t in enumerate(textos) if copia(t) == primera]


def paginas_primera_copia(ruta: Path) -> list[int]:
    """Hojas del PDF que hay que leer (sin el duplicado). Si no se puede leer el texto, todas."""
    try:
        textos, hojas = _paginas(ruta)
        return hojas if any(textos[i].strip() for i in hojas) else list(range(len(textos)))
    except Exception:
        return []


def texto_pdf(ruta: Path) -> str:
    textos, hojas = _paginas(ruta)
    return f"\n{HOJA}\n".join(textos[i] for i in hojas)


def leer_qr(ruta: Path) -> dict | None:
    """Decodifica el QR de ARCA (https://www.afip.gob.ar/fe/qr/?p=<base64 json>)."""
    try:
        import cv2
        import numpy as np
        import pypdfium2
        if ruta.suffix.lower() == ".pdf":
            pagina = pypdfium2.PdfDocument(str(ruta))[0]
            # A baja resolución el QR se detecta pero no se decodifica: se prueba más grande (sin pasarse de
            # ~6000 px: en hojas escaneadas OpenCV puede tardar minutos con imágenes enormes)
            alto = max(pagina.get_size())
            imagenes = (np.array(pagina.render(scale=s).to_pil().convert("L")) for s in (4, 6, 3, 5, 8)
                        if alto * s <= 6000)
        else:
            imagenes = [cv2.imdecode(np.fromfile(str(ruta), dtype=np.uint8), cv2.IMREAD_GRAYSCALE)]
        url = ""
        import time
        hasta = time.time() + 12  # como mucho ~12 s buscando el QR: es una ayuda, no imprescindible
        for img in imagenes:
            url, _, _ = cv2.QRCodeDetector().detectAndDecode(img)
            if url or time.time() > hasta:
                break
        if not url and ruta.suffix.lower() == ".pdf":
            # PDF escaneado (WhatsApp, celular): el QR sale borroso y solo lo lee zxing con bastante resolución
            from . import ocr
            for s in (4, 6, 3):
                if time.time() > hasta + 20:
                    break
                url = ocr.leer_qr_imagen(np.array(pagina.render(scale=s).to_pil().convert("L")))
                if url:
                    break
        return qr_desde_url(url)
    except Exception:
        return None


def qr_desde_url(url: str) -> dict | None:
    m = re.search(r"[?&]p=([A-Za-z0-9+/=_-]+)", url or "")
    if not m:
        return None
    try:
        datos = m.group(1)
        datos += "=" * (-len(datos) % 4)
        crudo = (base64.urlsafe_b64decode(datos) if "-" in datos or "_" in datos else base64.b64decode(datos)).decode()
        # Algunos emisores (ej. Correo Argentino) ponen ceros adelante: "nroCmp":00498788 no es JSON válido
        return normalizar_qr(json.loads(re.sub(r":\s*0+(?=\d)", ":", crudo)))
    except Exception:
        return None


# Nombre estándar de ARCA de cada dato del QR, por su nombre en minúsculas
_CLAVES_QR = {k.lower(): k for k in ("ver", "fecha", "cuit", "ptoVta", "tipoCmp", "nroCmp", "importe", "moneda",
                                     "ctz", "tipoDocRec", "nroDocRec", "tipoCodAut", "codAut")}


def normalizar_qr(d) -> dict | None:
    """El QR con el formato de ARCA aunque el emisor lo arme distinto (ej. IFCO: dentro de una lista, nombres en
    minúscula, fecha 20261031, número "A00040-00081006", importes como texto con espacios)."""
    if isinstance(d, list):
        d = next((x for x in d if isinstance(x, dict)), None)
    if not isinstance(d, dict):
        return None
    q = {_CLAVES_QR.get(str(k).lower(), k): v for k, v in d.items()}
    f = str(q.get("fecha") or "").strip()
    if re.fullmatch(r"\d{8}", f):
        q["fecha"] = f"{f[:4]}-{f[4:6]}-{f[6:]}"
    for k in ("cuit", "ptoVta", "tipoCmp", "nroCmp", "tipoDocRec", "nroDocRec"):
        v = q.get(k)
        if isinstance(v, str):
            digitos = re.findall(r"\d+", v)
            if digitos:  # "A00040-00081006" -> 81006 (el número va al final)
                q[k] = int(digitos[-1])
    for k in ("importe", "ctz"):
        v = q.get(k)
        if isinstance(v, str):
            try:
                q[k] = float(v.strip().replace(",", "."))
            except ValueError:
                pass
    return q


def limpiar_ocr(texto: str) -> str:
    """Confusiones típicas del OCR en números: 'S311.920' -> '$311.920', 'SO.OO' -> '$0.00'."""
    t = re.sub(r"(?<=[\s:])S(?=[\dO])", "$", texto)
    t = re.sub(r"(?<=[\d$.,])[Oo]|[Oo](?=[\d.,]\d)", "0", t)
    t = re.sub(r"(?<=[.,]\d)[Cc](?=\s|$)", "0", t)  # '10,0C' -> '10,00'
    return re.sub(r"(?<=\d)\s+(?=[.,]\d)", "", t)  # '1 ,001 ,690.39' -> '1,001,690.39'


def reconciliar(f: Factura) -> None:
    """Fotos: completa lo que el OCR no pudo leer, solo si las demás cuentas cierran exactas."""
    suma = round(sum(i.subtotal for i in f.items), 2)
    if f.items and (not f.neto or (f.total and abs(f.neto + f.iva_total + f.otros - f.total) > 1
                                   and abs(suma + f.iva_total + f.otros - f.total) <= 1)):
        f.neto = suma
    dif = round(f.total - f.neto - f.otros - f.iva_total, 2)
    # (1 o 2 centavos de diferencia son redondeo de la propia factura: se dejan)
    if f.qr and len(f.iva) == 1 and 0.02 < abs(dif) <= 1 and abs(float(f.qr.get("importe", 0)) - f.total) < 0.01:
        # Centavos del IVA mal leídos ('154.141,79' -> '154.141,0'): el total lo confirma el QR de ARCA
        ali = next(iter(f.iva))
        f.iva[ali] = round(f.iva[ali] + dif, 2)
    if f.total and f.neto and abs(f.neto + f.iva_total + f.otros - f.total) > 1:
        # IVA ilegible: se calcula por diferencia solo si da una alícuota real
        iva = round(f.total - f.neto - f.otros, 2)
        for ali in (0.21, 0.105, 0.27):
            if abs(iva - f.neto * ali) <= max(1.0, f.neto * 0.0005):
                f.iva = {ali: iva}
                f.iva_inferido = True
                break


# Tipo de comprobante de ARCA -> (letra, es nota de crédito)
TIPOS = {1: ("A", False), 2: ("A", False), 3: ("A", True), 6: ("B", False), 7: ("B", False), 8: ("B", True),
         11: ("C", False), 12: ("C", False), 13: ("C", True), 51: ("M", False), 53: ("M", True)}
UNIDADES = {"UNI", "UN", "UNID", "UNIDAD", "UNIDADES", "U", "KG", "KGS", "KILO", "KILOS", "LT", "LTS", "LITRO",
            "LITROS", "CJ", "CAJA", "CAJAS", "PAQ", "PAQUETE", "BOT", "BOTELLA", "DOC", "DOCENA", "PACK", "BULTO"}
# Formato "Comprobantes en línea" de ARCA: cant unidad precio bonif subtotal [alícuota% subtotal c/IVA]
RE_ITEM_ARCA = re.compile(
    r"^(?P<resto>.+?)\s+(?P<cant>[\d.,]+)\s+(?P<unidad>[A-Za-zÁÉÍÓÚáéíóúñÑ.]+(?:\s[A-Za-záéíóú.]+)?)\s+"
    r"(?P<precio>[\d.,]+)\s+(?P<bonif>[\d.,]+)\s+(?P<sub>[\d.,]+)(?:\s+(?P<ali>[\d.,]+)%\s+(?P<subiva>[\d.,]+))?$")


def _cerca(a: float, b: float) -> bool:
    return abs(a - b) <= max(1.0, abs(b) * 0.002)


def _item_generico(linea: str) -> Item | None:
    """Renglón '[código] descripción [UM] cantidad precio [bonif%] importe': vale si cant × precio ≈ importe."""
    tokens = linea.split()
    cola = []
    while tokens and re.fullmatch(r"\$?\d[\d.,]*%?", tokens[-1]):
        cola.insert(0, tokens.pop())
    if len(cola) < 3 or not tokens:
        return None
    vals = [num(x) for x in cola]
    importe = vals[-1]
    for i in range(len(vals) - 2):
        cant, precio = vals[i], vals[i + 1]
        bonif = vals[i + 2] if i + 3 < len(vals) else 0.0
        bruto = cant * precio
        if cant > 0 and (_cerca(bruto, importe) or (bonif and _cerca(bruto * (1 - bonif / 100), importe))):
            break
    else:
        return None
    unidad = ""
    if tokens and tokens[-1].upper().strip(".") in UNIDADES:
        unidad = tokens.pop()
    codigo = ""
    if len(tokens) > 1 and any(c.isdigit() for c in tokens[0]) and len(tokens[0]) <= 15:
        codigo = tokens.pop(0)
    desc = " ".join(tokens)
    return Item(codigo, desc, cant, unidad, precio, bonif if not _cerca(bruto, importe) else 0.0, importe, None)


RE_TOK_NUM = re.compile(r"\$?\d[\d.,]*%?")


def _quitar_iva(linea: str) -> tuple[str, float | None]:
    """Renglón que termina en 'subtotal alícuota subtotal-c/IVA' (ej. formato Dux: '4.725,00 21,00 5.717,25'):
    devuelve el renglón sin esas dos columnas y la alícuota. Si no termina así, lo devuelve igual."""
    tokens = linea.split()
    if len(tokens) < 4 or not all(RE_TOK_NUM.fullmatch(t) for t in tokens[-3:]):
        return linea, None
    try:
        sub, ali, con_iva = num(tokens[-3]), num(tokens[-2]), num(tokens[-1])
    except ValueError:
        return linea, None
    if ali in ALICUOTAS and sub > 0 and _cerca(sub * (1 + ali / 100), con_iva):
        return " ".join(tokens[:-2]), ali / 100
    if con_iva in ALICUOTAS:  # en fotos a veces falta la última columna: '… 34.001,65 21'
        return " ".join(tokens[:-1]), con_iva / 100
    return linea, None


ALICUOTAS = (21, 10.5, 27, 5, 2.5)


def _item_sin_cantidad(linea: str) -> Item | None:
    """Fotos, formato '… cantidad bultos precio desc% importe' cuando el OCR se comió la cantidad:
    '325 CIF CREMA X 750 GRS. 0,00 5.609,13 10,00 5.048,22'. La cantidad sale de importe / precio
    (con el descuento) solo si da un número entero. Queda marcado para revisar."""
    tokens = linea.split()
    if len(tokens) < 5 or not all(RE_TOK_NUM.fullmatch(t) for t in tokens[-4:]):
        return None
    try:
        _, precio, desc, importe = (num(t) for t in tokens[-4:])
    except ValueError:
        return None
    if precio <= 0 or not 0 <= desc < 100 or importe <= 0:
        return None
    cant = importe / (precio * (1 - desc / 100))
    if round(cant) < 1 or abs(cant - round(cant)) > 0.01:
        return None
    tokens = tokens[:-4]
    codigo = tokens.pop(0) if len(tokens) > 1 and any(c.isdigit() for c in tokens[0]) and len(tokens[0]) <= 15 else ""
    return Item(codigo, " ".join(tokens), float(round(cant)), "", precio, desc, importe, None, dudoso=True)


def _item_con_bultos(linea: str) -> Item | None:
    """Renglón '[código] descripción cantidad bultos precio desc% importe' (formato Dux):
    '77589 CUCHARA CORTA HELADO COLOR X KG. 1,00 0,00 5.250,00 10,00 4.725,00'."""
    tokens = linea.split()
    if len(tokens) < 6 or not all(RE_TOK_NUM.fullmatch(t) for t in tokens[-5:]):
        return None
    try:
        cant, _, precio, desc, importe = (num(t) for t in tokens[-5:])
    except ValueError:
        return None
    if cant <= 0 or not 0 <= desc < 100 or not _cerca(cant * precio * (1 - desc / 100), importe):
        return None
    tokens = tokens[:-5]
    codigo = tokens.pop(0) if len(tokens) > 1 and any(c.isdigit() for c in tokens[0]) and len(tokens[0]) <= 15 else ""
    return Item(codigo, " ".join(tokens), cant, "", precio, desc, importe, None)


def _item_libre(linea: str) -> Item | None:
    """Cantidad, precio y descuento en cualquier lugar del renglón, con el importe al final.

    Ej. formato Enexpro: '384 Pan Burger Grande C/ Semilla 885,00 Un 21,0 15 288.864,00'
    (cantidad primero, unidad e IVA en el medio, 15% de descuento). Vale el primer par
    cantidad × precio (con o sin descuento) que dé el importe.
    """
    tokens = linea.split()
    try:
        vals = [(i, num(t)) for i, t in enumerate(tokens) if RE_TOK_NUM.fullmatch(t)]
    except ValueError:
        return None
    if len(vals) < 3 or vals[-1][0] != len(tokens) - 1 or vals[-1][1] <= 0:
        return None
    i_imp, importe = vals[-1]
    cands = vals[:-1]
    elegido = None
    for a in range(len(cands)):
        for b in range(a + 1, len(cands)):
            (ic, cant), (ip, precio) = cands[a], cands[b]
            if cant <= 0 or precio <= 0:
                continue
            if _cerca(cant * precio, importe):
                elegido = (ic, ip, None, 0.0)
                break
            for ib, bon in cands[b + 1:]:
                if not elegido and 0 < bon < 100 and _cerca(cant * precio * (1 - bon / 100), importe):
                    elegido = (ic, ip, ib, bon)
        if elegido and elegido[2] is None:
            break
    if not elegido:
        return None
    ic, ip, ib, bon = elegido
    usados = {ic, ip, i_imp, ib}
    resto = [t for i, t in enumerate(tokens) if i not in usados and not RE_TOK_NUM.fullmatch(t)]
    unidad = next((t for t in resto if t.upper().strip(".") in UNIDADES), "")
    resto = [t for t in resto if t.upper().strip(".") not in UNIDADES]
    codigo = ""
    if resto and resto[0] == tokens[0] and any(c.isdigit() for c in resto[0]) and len(resto) > 1:
        codigo = resto.pop(0)
    elif 0 not in usados and RE_TOK_NUM.fullmatch(tokens[0]):
        codigo = tokens[0]  # número al principio que no es la cantidad: es el código (ej. "128 Lomo …")
    return Item(codigo, " ".join(resto), num(tokens[ic]), unidad, num(tokens[ip]), bon, importe, None)


# Pie en forma de tabla: una fila de títulos y abajo una fila con un valor por título
RE_TITULO_PIE = re.compile(
    r"neto(?:\s*gravado)?|desc\.?\s*%|c\.?\s*f\.?\s*t\.?\s*%?|i\.?v\.?a\.?\s*\d{1,2}(?:[.,]\d{1,2})?\s*%"
    r"|exento|no\s*grav\.?|percep\.?\s*(?:ii?\.?\s*bb|iva)|otros?\s*trib\w*|total", re.IGNORECASE)


def _pie_en_tabla(f: Factura, lineas: list[str]) -> set[int]:
    """Lee pies como 'Neto Desc.% IVA 10.5% IVA 21.0% Exento Percep.IIBB' / '297864 0 0 62551,44 0 0'.
    Devuelve los índices de renglones usados (para que no se lean de nuevo)."""
    usados = set()
    for n in range(len(lineas) - 1):
        titulos = list(RE_TITULO_PIE.finditer(lineas[n]))
        valores = lineas[n + 1].split()
        if len(titulos) < 3 or len(valores) != len(titulos) or not all(RE_TOK_NUM.fullmatch(v) for v in valores):
            continue
        otros = 0.0
        for t, v in zip(titulos, valores):
            etiqueta, val = t.group(0).lower(), num(v)
            if etiqueta.startswith("neto"):
                f.neto = val
            elif re.match(r"i\.?v\.?a", etiqueta):
                ali = num(re.search(r"\d{1,2}(?:[.,]\d{1,2})?", etiqueta).group(0))
                if val:
                    f.iva[ali / 100] = val
            elif etiqueta.startswith("total"):
                f.total = val
            elif re.match(r"exento|no\s*grav|percep|otro", etiqueta):
                otros += val
        f.otros = round(otros, 2)
        usados |= {n, n + 1}
    return usados


def _ultimo_num(linea: str) -> float | None:
    nums = RE_NUM.findall(linea)
    try:
        return num(nums[-1]) if nums else None
    except ValueError:
        return None


def _item_tolerante(linea: str) -> Item | None:
    """Para fotos, cuando cantidad × precio no da el importe (el OCR perdió un punto o una coma).

    1) Prueba correr la coma de la cantidad o del precio (÷10, ÷100, ÷1000): '2160' → 21,6.
    2) Si no alcanza, precio = importe / cantidad.
    En los dos casos el ítem queda marcado como dudoso para que el usuario lo revise.
    """
    tokens = linea.split()
    cola = []
    while tokens and re.fullmatch(r"\$?\d[\d.,]*%?", tokens[-1]):
        cola.insert(0, tokens.pop())
    if len(cola) < 3 or len(tokens) < 1:
        return None
    try:
        cant, precio, importe = num(cola[-3]), num(cola[-2]), num(cola[-1])
    except ValueError:
        return None
    if cant <= 0 or importe <= 0:
        return None
    for fc in (1, 10, 100, 1000):
        for fp in (1, 10, 100, 1000):
            if (fc, fp) != (1, 1) and _cerca((cant / fc) * (precio / fp), importe):
                cant, precio = cant / fc, precio / fp
                break
        else:
            continue
        break
    else:
        precio = round(importe / cant, 4)
    unidad = tokens.pop() if tokens and tokens[-1].upper().strip(".") in UNIDADES else ""
    codigo = tokens.pop(0) if len(tokens) > 1 and any(c.isdigit() for c in tokens[0]) and len(tokens[0]) <= 15 else ""
    return Item(codigo, " ".join(tokens), cant, unidad, precio, 0.0, importe, None, dudoso=True)


def parsear(texto: str, archivo: str, qr: dict | None, tolerante: bool = False) -> Factura:
    f = Factura(archivo=archivo)
    lineas = [l.strip() for l in texto.splitlines() if l.strip()]
    t = "\n".join(lineas)

    def buscar(patron, defecto=""):
        m = re.search(patron, t, re.IGNORECASE | re.MULTILINE)  # '$' = fin del renglón
        return m.group(1).strip() if m else defecto

    # --- Encabezado: el QR de ARCA es la fuente más confiable; si no hay, del texto ---
    # '30-70864033-2', '30708640332', '30.70864033-2'
    cuits = [re.sub(r"\D", "", c) for c in
             re.findall(r"C\.?U\.?I\.?T\.?:?\s*(\d{2}[-.]?\d{8}[-.]?\d)", t, re.IGNORECASE)]
    if qr:
        f.letra, f.es_nc = TIPOS.get(int(qr.get("tipoCmp", 0)), ("", False))
        f.pto, f.nro = int(qr.get("ptoVta", 0)), int(qr.get("nroCmp", 0))
        f.fecha = datetime.strptime(str(qr.get("fecha")), "%Y-%m-%d").date() if qr.get("fecha") else None
        f.cuit_emisor = str(qr.get("cuit", ""))
        f.cuit_receptor = str(qr.get("nroDocRec", ""))
        f.cae = str(qr.get("codAut", ""))
    else:
        f.letra = next((l[0] for l in lineas[:6] if re.fullmatch(r"[ABCM](?:\s+(?:FACTURA|Factura)\b.*)?", l)), "")
        # "Cod. 01", "COD.01", "Código Nª: 6" -> tipo de comprobante de ARCA
        cod = buscar(r"C[oó]d(?:igo)?\.?\s*(?:N[°ºª]\.?)?\s*:?\s*0*(\d{1,3})\b")
        if cod and int(cod) in TIPOS:  # "Cod. 01" = Factura A, más confiable que la letra suelta en una foto
            f.letra, f.es_nc = TIPOS[int(cod)]
        if re.search(r"NOTA\s+DE\s+CR[EÉ]DITO", "\n".join(lineas[:15]), re.IGNORECASE):
            f.es_nc = True
        m = (re.search(r"Punto de Venta:\s*(\d+)\s+Comp\. Nro:\s*(\d+)", t)
             or re.search(r"N(?:ro|º|°)[:.]?\s*(\d{4,5})[\s-]+(\d{8})", t)
             or re.search(r"^(\d{4,5})-(\d{8})$", t, re.MULTILINE)  # '0010-00029130' solo en el renglón
             # en fotos el número queda pegado a otra columna; se busca en el encabezado, sin remitos ni pedidos
             or next((x for l in lineas[:8] if not re.search(r"remito|pedido|\bRT\b", l, re.IGNORECASE)
                      for x in [re.search(r"(?<![\d-])(\d{4,5})-(\d{8})(?![\d-])", l)] if x), None))
        if m:
            f.pto, f.nro = int(m.group(1)), int(m.group(2))
        # en fotos el OCR a veces lee 'Focha'
        fecha = buscar(r"F[eo]cha(?: de (?:Emisi[oó]n|Factura|Comprobante))?:\s*(\d{2}/\d{2}/\d{4})")
        f.fecha = datetime.strptime(fecha, "%d/%m/%Y").date() if fecha else None
        f.cuit_emisor = cuits[0] if cuits else ""
        f.cuit_receptor = next((c for c in cuits[1:] if c != f.cuit_emisor), "")
        f.cae = buscar(r"C\.?\s?A\.?\s?E\.?(?: N[°º])?:?\s*(\d{14})")

    # Nombres: razón social (formato ARCA) o la línea con S.A./S.R.L./S.A.S. del emisor
    f.razon_social = buscar(r"Raz[oó]n Social:\s*(.+?)\s+Fecha de Emisi")
    if not f.razon_social:
        f.razon_social = next((l for l in lineas[:10] if re.search(r"\bS\.?\s?A\.?S?\.?\b|S\.?R\.?L\.?", l)
                               and not re.search(r"cliente|se[ñn]or", l, re.IGNORECASE)), "")
        # sin lo que el renglón trae de la otra columna ('KENITOS S.R.L. Ing Brutos: …', 'Pazzi S.A. IB: …')
        f.razon_social = re.split(r"\s+(?:Ing\.?\s*Brutos|I\.?B\.?:|C\.?U\.?I\.?T|Cond|Fecha|Inicio\s+de\s+Act|www|\S*/|\S+\.com)",
                                  f.razon_social, flags=re.IGNORECASE)[0].strip()
    i_fac = next((i for i, l in enumerate(lineas) if l == "FACTURA"), None)
    if (i_fac is not None and i_fac + 1 < len(lineas) and re.fullmatch(r"[A-ZÁÉÍÓÚÑ0-9 .&'\"-]{4,}", lineas[i_fac + 1])
            and re.search(r"[A-ZÁÉÍÓÚÑ]{3}", lineas[i_fac + 1])):  # no el número '0010-00029130'
        f.fantasia = lineas[i_fac + 1]
    f.receptor = (buscar(r"Apellido y Nombre / Raz[oó]n Social:\s*(.+)")
                  or buscar(r"Cliente:?\s+(.+?)(?:\s+CUIT|\s*\(|$)")
                  or buscar(r"Se[ñn]or(?:/?es)?:\s*(.+?)(?:\s+(?:IVA|CUIT|C\.U\.I\.T)\b.*)?$")
                  or buscar(r"NOMBRE:\s*(.+?)(?:\s+N[º°ª] de Cliente|\s+CUIT|$)"))

    # --- Ítems: entre el encabezado de la tabla y el pie ---
    # Encabezado de la tabla: "Cant" junto con alguna otra columna (en fotos el OCR a veces pierde palabras)
    def es_cabecera(l):
        return bool(re.search(r"\bcant", l, re.IGNORECASE) and re.search(
            r"descripci|producto|art[ií]culo|detalle|precio|unitario|importe|subtotal", l, re.IGNORECASE))

    ini = next((i for i, l in enumerate(lineas) if es_cabecera(l)), None)
    if ini is None:
        def _es_item(l):
            try:
                s, _ = _quitar_iva(l)
                return bool(_item_con_bultos(s) or _item_generico(s) or _item_libre(s))
            except ValueError:
                return False
        primero = next((i for i, l in enumerate(lineas) if _es_item(l)), None)
        if primero is not None:
            ini = primero - 1  # como si el renglón de arriba fuera la fila de títulos
    fin_re = re.compile(r"^(son pesos|lugar de entrega|importe otros|importe neto|subtotal|neto|observaciones|total"
                        r"|cae|percep|i\.?v\.?a|saldo|ctd\.? items)", re.IGNORECASE)
    pie = ini or 0  # donde empieza el pie con los importes (el de la última hoja)
    if ini is not None:
        pie = len(lineas)
        leyendo = sigue_desc = True
        for n, l in enumerate(lineas[ini + 1:], start=ini + 1):
            if l == HOJA:  # hoja nueva: lo de arriba de la tabla (membrete, cliente) no son ítems
                leyendo = sigue_desc = False
                continue
            if es_cabecera(l):  # la tabla sigue en otra hoja
                leyendo, sigue_desc = True, False
                continue
            if not leyendo or l in ("IVA", "Alicuota"):
                continue
            if fin_re.search(l):
                pie, leyendo = n, False
                continue
            m = RE_ITEM_ARCA.match(l)
            it = None
            try:
                if m and _cerca(num(m.group("cant")) * num(m.group("precio")) * (1 - num(m.group("bonif")) / 100),
                                num(m.group("sub"))):
                    resto = m.group("resto").split()
                    codigo = resto[0] if len(resto) > 1 and any(c.isdigit() for c in resto[0]) else ""
                    it = Item(codigo, " ".join(resto[1:] if codigo else resto), num(m.group("cant")),
                              m.group("unidad"), num(m.group("precio")), num(m.group("bonif")), num(m.group("sub")),
                              num(m.group("ali")) / 100 if m.group("ali") else None)
                else:
                    sin_iva, ali = _quitar_iva(l)
                    it = (_item_con_bultos(sin_iva) or _item_generico(sin_iva) or _item_libre(sin_iva)
                          or (sin_iva != l and (_item_generico(l) or _item_libre(l)))
                          or (tolerante and (_item_sin_cantidad(sin_iva) or _item_tolerante(l))) or None)
                    if it and ali is not None and it.subtotal == num(sin_iva.split()[-1]):
                        it.alicuota = ali
            except ValueError:
                it = None
            if it:
                f.items.append(it)
                sigue_desc = True
            elif f.items and sigue_desc and sum(1 for x in l.split() if RE_TOK_NUM.fullmatch(x)) < 3:
                # descripción que sigue en otro renglón ('1.5 KG', 'UNIDADES (CODIGO 290)')
                f.items[-1].descripcion += " " + l

    # código al final de la descripción ('QUESO PROVOLONE … 2.37 KG AL49921'): va como código
    for it in f.items:
        partes = it.descripcion.split()
        if not it.codigo and len(partes) > 1 and re.fullmatch(r"[A-Z]{1,4}-?\d{4,}", partes[-1]):
            it.codigo, it.descripcion = partes[-1], " ".join(partes[:-1])

    # --- Importes del pie, por palabras clave (se toma el último número del renglón) ---
    otros = {}
    subtotal = descuento = 0.0
    pie_lineas = lineas[pie:]
    en_tabla = _pie_en_tabla(f, pie_lineas)
    if en_tabla:
        otros["tabla"] = f.otros
    for n, l in enumerate(pie_lineas):
        if n in en_tabla:
            continue
        if re.search(r"c\.?u\.?i\.?t|responsable|inscript|cond|\d{2}/\d{2}/\d{4}", l, re.IGNORECASE):
            continue
        # sin los porcentajes: 'PERC IIBB CABA - 3.00%' no es un importe ('0/0' = '%' leído por el OCR)
        val = _ultimo_num(re.sub(r"\d[\d.,]*\s*(?:%|0/0|o/o)", " ", l))
        if val is None and n + 1 < len(pie_lineas) and re.fullmatch(r"\$?\s*[\d.,]+", pie_lineas[n + 1]):
            val = _ultimo_num(pie_lineas[n + 1])  # en fotos el importe a veces queda en el renglón de abajo
        if val is None:
            continue
        if re.search(r"neto\s*gravado|subtotal\s*gravado|^neto\b|importe neto", l, re.IGNORECASE):
            f.neto = val
        elif re.search(r"^sub\s*total\b", l, re.IGNORECASE):
            subtotal = subtotal or val
        elif re.search(r"^(descuento|bonificaci[oó]n)\b", l, re.IGNORECASE):
            descuento = val
        elif re.search(r"percep|retenc|otros tributos|impuestos? internos?|ii\.?bb", l, re.IGNORECASE):
            otros[re.sub(r"[\d.,$:%\s]+", " ", l).strip().upper()] = val
        elif re.search(r"\bi\.?v\.?a\.?\b", l, re.IGNORECASE):
            m = re.search(r"i\.?v\.?a\.?\s*%?\s*(\d{1,2}(?:[.,]\d{1,2})?)\s*%?", l, re.IGNORECASE)
            if m and val and num(m.group(1)) in (27, 21, 10.5, 5, 2.5) and not _cerca(val, num(m.group(1))):
                f.iva[num(m.group(1)) / 100] = val
        elif re.search(r"(^|\s)(importe\s+)?total\s*:?", l, re.IGNORECASE) and not re.search(r"sub", l, re.IGNORECASE):
            f.total = val
    f.otros = round(sum(otros.values()), 2)
    if not subtotal:
        m = re.search(r"sub\s*total\s*:?\s*\$?\s*(\d[\d.,]*\d)", "\n".join(pie_lineas), re.IGNORECASE)
        if m:
            try:
                subtotal = num(m.group(1))
            except ValueError:
                pass
    if not f.neto and subtotal and f.letra not in ("B", "C"):
        f.neto = round(subtotal - descuento, 2)  # 'SUBTOTAL: 814.662,21' / 'DESCUENTO: 80.653,72'
    if not f.neto and f.letra in ("B", "C"):
        f.neto = f.total  # B y C no discriminan IVA
    if qr and qr.get("importe"):
        f.total = f.total or float(qr["importe"])
    return f


def _desc_por_renglones(f: Factura, descuento: float) -> bool:
    """El descuento del pie es un mismo % (ej. 10 %) de casi todos los renglones, y algunos no lo tienen (ej. el
    aluminio con 0 %): la IA trajo los importes sin descontar. Se busca ese % y a qué renglones se aplica
    (todos, todos menos uno o todos menos dos) y se descuenta solo en esos; los demás quedan sin descuento.
    Así no se reparte el descuento parejo entre todos (que daría, por ejemplo, 8 % en cada uno)."""
    items = f.items
    if len(items) < 2 or any(abs(it.subtotal - it.cantidad * it.precio) > 1 for it in items):
        return False  # solo si ningún renglón viene descontado
    n = len(items)
    tol = max(1.0, 0.02 * n)  # cada renglón redondea a centavos
    usados = [it.bonif for it in items if it.bonif > 0]
    pcts = sorted(set(usados), key=lambda x: -usados.count(x))
    pcts += [x for x in (5, 10, 15, 20, 25, 30, 35, 40, 50) if x not in pcts]
    # primero sin excluir, después excluyendo uno (antes los que la IA leyó con 0 %), después dos
    orden = sorted(range(n), key=lambda k: items[k].bonif > 0)
    exclusiones = [()] + [(k,) for k in orden] + [(i, j) for x, i in enumerate(orden) for j in orden[x + 1:]]
    for ex in exclusiones:
        base = sum(items[k].subtotal for k in range(n) if k not in ex)
        for pct in pcts:
            if abs(base * pct / 100 - descuento) <= tol:
                for k, it in enumerate(items):
                    if k in ex:
                        it.bonif = 0.0
                    else:
                        it.bonif = float(pct)
                        it.subtotal = round(it.cantidad * it.precio * (1 - pct / 100), 2)
                f.bonif_corregidas = n - len(ex)
                return True
    return False


def aplicar_descuentos(f: Factura, descuento: float = 0.0) -> None:
    _aplicar_descuentos(f, descuento)
    # Un renglón con % de descuento pero con el importe sin descontar: ese % estaba mal leído (no se aplicó)
    for it in f.items:
        if it.bonif and abs(it.subtotal - it.cantidad * it.precio) <= 1:
            it.bonif = 0.0


def _aplicar_descuentos(f: Factura, descuento: float = 0.0) -> None:
    """Deja los subtotales de los ítems con TODOS sus descuentos, así la OC suma lo mismo que el neto.

    - Bonificación del renglón: si el importe vino sin descontar y descontándolo las cuentas cierran mejor
      con el neto, se descuenta.
    - Descuento general (al pie o como renglón aparte): se reparte entre los ítems en proporción a su
      importe, salvo que los ítems ya sumen el neto (entonces ya venían descontados).
    """
    if descuento > 0.01 and abs(f.neto + f.iva_total + f.otros - f.total) > 1 \
            and abs(f.neto - descuento + f.iva_total + f.otros - f.total) <= 1:
        f.neto = round(f.neto - descuento, 2)  # tomó el SUBTOTAL (antes del descuento) como neto: el total lo corrige
    tolerancia = max(1.0, f.neto * 0.005)
    objetivo = f.neto + descuento
    corregidos = []
    for it in f.items:
        bruto = it.cantidad * it.precio
        con_bonif = round(bruto * (1 - it.bonif / 100), 2)
        if it.bonif and abs(it.subtotal - bruto) <= 1 and abs(it.subtotal - con_bonif) > 1:
            corregidos.append((it, con_bonif))
    if corregidos:
        suma = sum(i.subtotal for i in f.items)
        suma_corr = suma - sum(i.subtotal - c for i, c in corregidos)
        # el descuento del pie puede ser otro más, o la suma de las bonificaciones de los renglones
        if min(abs(suma_corr - objetivo), abs(suma_corr - f.neto)) < min(abs(suma - objetivo), abs(suma - f.neto)):
            for it, c in corregidos:
                it.subtotal = c
            f.bonif_corregidas = len(corregidos)
    suma = round(sum(i.subtotal for i in f.items), 2)
    if descuento < 0.01 or suma <= 0 or abs(suma - f.neto) <= 1:
        return  # sin descuento general, o los ítems ya lo traen aplicado
    # El «DESCUENTO» del pie suele ser la suma de las bonificaciones de cada renglón, que ya están en los
    # subtotales: no se vuelve a aplicar. Y si repartirlo no deja los ítems iguales al neto, tampoco (algo
    # se leyó mal: queda el aviso de que no cierran las cuentas).
    desc_renglones = sum(max(0.0, i.cantidad * i.precio - i.subtotal) for i in f.items)
    if abs(descuento - desc_renglones) <= max(1.0, descuento * 0.01) or abs(suma - descuento - f.neto) > tolerancia:
        return
    if _desc_por_renglones(f, descuento):
        return
    factor = (suma - descuento) / suma
    for it in f.items:
        it.subtotal = round(it.subtotal * factor, 2)
    # el redondeo, en el ítem más grande: que la suma dé exacto
    resto = round((suma - descuento) - sum(i.subtotal for i in f.items), 2)
    if f.items and resto:
        mayor = max(f.items, key=lambda i: i.subtotal)
        mayor.subtotal = round(mayor.subtotal + resto, 2)
    f.desc_general = round(descuento, 2)
    f.desc_general_pct = round(descuento / suma * 100, 4)


def validar(f: Factura) -> None:
    av = f.avisos = []
    if f.por_ia:
        av.append("Leída con IA (OpenAI): revisá proveedor, ítems e importes antes de cargar.")
    if f.desc_general:
        importe = f"{f.desc_general:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
        pct = f"{f.desc_general_pct:.2f}".replace(".", ",")
        av.append(f"Descuento general de ${importe} ({pct}%) repartido entre los "
                  "ítems: la OC queda con los precios ya descontados.")
    if f.bonif_corregidas:
        av.append(f"Se aplicó la bonificación de {f.bonif_corregidas} renglón(es) que venían con el importe sin "
                  "descontar.")
    # WhatsApp achica las fotos a 1600 px de lado: así ya no se leen bien los números (la IA sí las lee)
    if f.es_foto and not f.por_ia and f.resolucion and max(f.resolucion) <= 1600:
        av.append(f"La imagen es muy chica ({f.resolucion[1]}×{f.resolucion[0]} px) y no se puede leer bien: usá la foto "
                  "ORIGINAL del celular (no una captura de pantalla ni una imagen reenviada por chat).")
    if f.es_foto and not f.por_ia:
        # el QR no cuenta acá: un QR distinto no bloquea (se avisa al cargar)
        av.append("Leída de una FOTO: revisá cantidades e importes antes de cargar." if _cierra(f, con_qr=False)
                  else "Leída de una FOTO y las cuentas NO cierran: corregí los ítems marcados o cargala a mano.")
    if f.iva_inferido:
        av.append(f"IVA calculado por diferencia (no se leyó bien en la foto): {f.iva_total:,.2f}.")
    if not (f.letra and f.pto and f.nro and f.fecha and f.cuit_emisor):
        av.append("No se pudieron leer todos los datos del encabezado.")
    for it in f.items:
        if it.dudoso:
            av.append(f"Revisá el ítem «{it.descripcion}»: cantidad o precio reconstruidos "
                      f"({it.cantidad:g} × {it.precio:,.2f}).")
    if f.es_nc:
        av.append("Es una NOTA DE CRÉDITO: elegí con qué factura u OC va.")
    if not f.items:
        av.append("No se encontraron ítems.")
    suma = round(sum(i.subtotal for i in f.items), 2)
    if f.items and f.letra == "A" and abs(suma - f.neto) > 1:
        av.append(f"Los ítems suman {suma:,.2f} y el neto dice {f.neto:,.2f}.")
    if abs(f.neto + f.iva_total + f.otros - f.total) > 1:
        av.append(f"Neto + IVA + otros ({f.neto + f.iva_total + f.otros:,.2f}) no da el total ({f.total:,.2f}).")
    if f.qr:
        if abs(float(f.qr.get("importe", 0)) - f.total) > 1:
            av.append(f"El QR de ARCA dice total {float(f.qr['importe']):,.2f} y la factura {f.total:,.2f}: "
                      "revisalo (se puede cargar igual).")
    else:
        av.append("Sin QR de ARCA (o no se pudo leer): no se validó contra ARCA (se puede cargar igual).")


# avisos que no arma validar() (correcciones hechas al leer): se conservan al volver a validar
CORRECCIONES = ("Corregido con el QR", "El CUIT leído", "La letra no se leyó", "Número corregido")


def revalidar(f: Factura) -> None:
    """Vuelve a validar después de un cambio a mano, sin perder los avisos de lo que se corrigió al leer."""
    previos = [a for a in f.avisos if a.startswith(CORRECCIONES)]
    validar(f)
    f.avisos += [a for a in previos if a not in f.avisos]


def recalcular_descuentos(f: Factura, pct_general: float) -> None:
    """Descuento general cambiado a mano (en % sobre la suma de los ítems con sus bonificaciones): se recalcula
    el subtotal de cada ítem como cantidad × precio × (1 − bonif.) × (1 − desc. general)."""
    con_bonif = [round(it.cantidad * it.precio * (1 - it.bonif / 100), 2) for it in f.items]
    suma = sum(con_bonif)
    for it, c in zip(f.items, con_bonif):
        it.subtotal = round(c * (1 - pct_general / 100), 2)
    f.desc_general_pct = round(pct_general, 4)
    f.desc_general = round(suma - sum(it.subtotal for it in f.items), 2) if pct_general else 0.0


def _cierra(f: Factura, con_qr: bool = True) -> bool:
    """Todas las cuentas de la factura cierran (ítems, totales y, con_qr, el total del QR)."""
    return (bool(f.items) and not any(i.dudoso for i in f.items)
            and abs(sum(i.subtotal for i in f.items) - f.neto) <= 1
            and abs(f.neto + f.iva_total + f.otros - f.total) <= 1
            and (not con_qr or not f.qr or abs(float(f.qr.get("importe", 0)) - f.total) <= 1))


def _puntaje(f: Factura) -> float:
    p = len(f.items) - 2 * sum(1 for i in f.items if i.dudoso)
    p += 2 if f.items and abs(sum(i.subtotal for i in f.items) - f.neto) <= 1 else 0
    p += 3 if f.total and abs(f.neto + f.iva_total + f.otros - f.total) <= 1 else 0
    p += 3 if f.qr and abs(float(f.qr.get("importe", 0)) - f.total) <= 1 else 0
    return p


def leer_factura(ruta: Path) -> Factura:
    ruta = Path(ruta)
    if ruta.suffix.lower() == ".pdf":
        qr = leer_qr(ruta)
        f = parsear(texto_pdf(ruta), str(ruta), qr)
        f.qr = qr
        validar(f)
        return f
    from . import ocr
    if ruta.suffix.lower() not in ocr.EXTENSIONES:
        raise ValueError("Formato no soportado: usá PDF o una foto (JPG/PNG).")
    # Foto: se prueban varios tratamientos de imagen y se queda la lectura que mejor cierra las cuentas
    original = ocr._leer_imagen(ruta)
    qr = qr_desde_url(ocr.leer_qr_imagen(original))
    mejor = None
    for nombre, texto, img in ocr.lecturas(ruta):
        if qr is None:
            qr = qr_desde_url(ocr.leer_qr_imagen(img))
        f = parsear(limpiar_ocr(texto), str(ruta), qr, tolerante=True)
        f.qr, f.es_foto, f.resolucion = qr, True, original.shape[:2]
        reconciliar(f)
        if mejor is None or _puntaje(f) > _puntaje(mejor):
            mejor = f
        if _cierra(f):
            break
    validar(mejor)
    return mejor


def leer_factura_hojas(rutas: list[Path]) -> Factura:
    """Una factura que vino en varias hojas (fotos o PDFs, en el orden en que se eligieron).

    Se lee todo como un solo texto (las hojas separadas por HOJA) y se arma un PDF con todas
    las hojas para adjuntarlo en el ERP, que acepta un solo archivo por factura.
    """
    rutas = [Path(r) for r in rutas]
    if len(rutas) == 1:
        return leer_factura(rutas[0])
    from . import ocr
    for r in rutas:
        if r.suffix.lower() != ".pdf" and r.suffix.lower() not in ocr.EXTENSIONES:
            raise ValueError(f"{r.name}: formato no soportado (usá PDF o fotos JPG/PNG).")
    fotos = [r for r in rutas if r.suffix.lower() != ".pdf"]
    qr = next((q for q in (leer_qr(r) for r in rutas if r.suffix.lower() == ".pdf") if q), None)
    originales = {r: ocr._leer_imagen(r) for r in fotos}
    for img in originales.values():
        qr = qr or qr_desde_url(ocr.leer_qr_imagen(img))
    # Por cada tratamiento de imagen se leen todas las hojas con ese tratamiento (a demanda: si una
    # lectura cierra todas las cuentas, no se siguen probando)
    lectores = {r: ocr.lecturas(r) for r in fotos}
    textos_pdf = {r: texto_pdf(r) for r in rutas if r.suffix.lower() == ".pdf"}
    mejor = None
    for _ in range(3):
        textos = []
        for r in rutas:
            if r in textos_pdf:
                textos.append(textos_pdf[r])
                continue
            _, texto, img = next(lectores[r])
            qr = qr or qr_desde_url(ocr.leer_qr_imagen(img))
            textos.append(limpiar_ocr(texto))
        f = parsear(f"\n{HOJA}\n".join(textos), str(rutas[0]), qr, tolerante=bool(fotos))
        f.qr, f.es_foto = qr, bool(fotos)
        if fotos:
            f.resolucion = min((img.shape[:2] for img in originales.values()), key=max)
            reconciliar(f)
        if mejor is None or _puntaje(f) > _puntaje(mejor):
            mejor = f
        if _cierra(f) or not fotos:
            break
    mejor.hojas = [str(r) for r in rutas]
    mejor.archivo = str(unir_hojas(rutas))
    validar(mejor)
    return mejor


def _encabezado(f: Factura) -> bool:
    return bool(f.letra and f.pto and f.nro and f.fecha and f.cuit_emisor)


def _qr_de(rutas: list[Path]) -> dict | None:
    """El QR de ARCA de cualquiera de las hojas (para validar lo que lee la IA)."""
    from . import ocr
    for r in rutas:
        try:
            qr = leer_qr(r) if r.suffix.lower() == ".pdf" else qr_desde_url(ocr.leer_qr_imagen(ocr._leer_imagen(r)))
        except Exception:
            qr = None
        if qr:
            return qr
    return None


def leer(rutas: list[Path], cfg: dict, forzar_ia: bool = False) -> Factura:
    """Lee una factura (una o varias hojas) según Configuración › Lectura con IA.

    - nunca (o sin clave de OpenAI): solo la lectura gratis.
    - si_falla: lectura gratis; si no cierran las cuentas o falta el encabezado, se lee con IA.
    - siempre / forzar_ia: directo con IA (el QR igual se lee para validar el total).
    Si la IA falla, queda la lectura gratis (con un aviso), si la hubo.
    """
    from . import ia
    rutas = [Path(r) for r in rutas]
    modo = "siempre" if forzar_ia else (cfg.get("ia_modo") or "si_falla")
    if not (cfg.get("openai_api_key") or "").strip():
        if forzar_ia:
            raise ia.ErrorIA("Para leer con IA cargá la clave de OpenAI en ⚙ Configuración.")
        modo = "nunca"
    local, error = None, None
    if modo != "siempre":
        try:
            local = leer_factura_hojas(rutas)
        except Exception as e:
            error = e
        if modo == "nunca" or (local and _cierra(local) and _encabezado(local)):
            if local is None:
                raise error
            return local
    texto = "\n".join(texto_pdf(r) for r in rutas if r.suffix.lower() == ".pdf")
    try:
        f = ia.leer(rutas, cfg, texto)
    except Exception as e:
        if local is None:
            raise e if isinstance(e, ia.ErrorIA) else ia.ErrorIA(f"La IA no pudo leerla: {e}")
        local.avisos.append(f"Se intentó leer con IA y no se pudo: {e}")
        return local
    f.qr = local.qr if local and local.qr else _qr_de(rutas)
    _corregir_con_qr(f)
    _cuit_propio_no_es_proveedor(f)
    if local:
        f.archivo, f.hojas, f.resolucion = local.archivo, local.hojas, local.resolucion
    elif len(rutas) > 1:
        f.hojas, f.archivo = [str(r) for r in rutas], str(unir_hojas(rutas))
    previos = list(f.avisos)  # correcciones (QR, CUIT, letra, número): validar() arma la lista de nuevo
    validar(f)
    f.avisos += [a for a in previos if a not in f.avisos]
    if local and not _cierra(f) and _puntaje(local) > _puntaje(f):
        local.avisos.append("También se leyó con IA, pero esa lectura cerraba peor: quedó la lectura gratis.")
        return local
    return f


def _cuit_propio_no_es_proveedor(f: Factura) -> None:
    """Sin QR, la IA a veces pone como CUIT del proveedor el de nuestra empresa (el cliente). Si ese CUIT es de
    un centro propio, pasa a ser el del cliente y el del proveedor se busca por su nombre entre los proveedores
    ya aprendidos (ej. "CERVECERIA y MALTERIA QUILMES" -> QUILMES -> 33508358259)."""
    from rapidfuzz import fuzz
    aprend = leer_json(ARCH_APRENDIDOS, {"productos": {}, "proveedores": {}, "centros": {}})
    propios = set(aprend.get("centros", {}))
    if not f.cuit_emisor or f.cuit_emisor not in propios:
        return
    if not f.cuit_receptor or f.cuit_receptor == f.cuit_emisor:
        f.cuit_receptor = f.cuit_emisor
    malo, f.cuit_emisor = f.cuit_emisor, ""
    nombres = [normalizar(n) for n in (f.razon_social, f.fantasia) if n]
    mejor, puntaje = None, 0
    for cuit, prov in aprend.get("proveedores", {}).items():
        if cuit in propios:
            continue
        for n in nombres:
            s = fuzz.token_set_ratio(n, normalizar(prov))
            if s > puntaje:
                mejor, puntaje = cuit, s
    if mejor and puntaje >= 90:
        f.cuit_emisor = mejor
        f.avisos.append(f"El CUIT leído como del proveedor ({malo}) es de una empresa propia: se usó el de "
                        f"{aprend['proveedores'][mejor]} ({mejor}). Revisalo.")
    else:
        f.avisos.append(f"El CUIT leído como del proveedor ({malo}) es de una empresa propia: elegí el proveedor.")


def _corregir_con_qr(f: Factura) -> None:
    """El QR de ARCA manda: en escaneos la IA a veces confunde la fecha (año de 2 dígitos, fechas de textos
    legales) o toma el CUIT del cliente como el del proveedor. Se corrigen con el QR y se avisa qué cambió."""
    from datetime import datetime
    q = f.qr
    if not q:
        return
    cambios = []

    def poner(campo, valor, nombre):
        if valor not in (None, "", 0) and getattr(f, campo) != valor:
            setattr(f, campo, valor)
            cambios.append(nombre)
    try:
        poner("fecha", datetime.strptime(str(q.get("fecha")), "%Y-%m-%d").date() if q.get("fecha") else None, "fecha")
    except ValueError:
        pass
    poner("cuit_emisor", str(q.get("cuit") or ""), "CUIT del proveedor")
    if int(q.get("tipoDocRec") or 0) in (80, 86, 96):  # CUIT, CUIL o DNI del cliente
        poner("cuit_receptor", str(q.get("nroDocRec") or ""), "CUIT del cliente")
    poner("pto", int(q.get("ptoVta") or 0), "punto de venta")
    poner("nro", int(q.get("nroCmp") or 0), "número")
    if q.get("tipoCmp") and int(q["tipoCmp"]) in TIPOS:
        letra, es_nc = TIPOS[int(q["tipoCmp"])]
        poner("letra", letra, "letra")
        if f.es_nc != es_nc:
            f.es_nc = es_nc
            cambios.append("tipo de comprobante")
    if cambios:
        f.avisos.append("Corregido con el QR de ARCA: " + ", ".join(cambios) + ".")


RE_NRO_COMPROBANTE = re.compile(r"(?<!\d)(\d{4,5})\s*-\s*(\d{8})(?!\d)")


def _clave_hoja(texto: str) -> tuple[str, frozenset]:
    """('nc' o 'factura', números de comprobante que aparecen en la hoja)."""
    # "NOTA DE CRÉDITO" (en escaneos suele estar en blanco sobre negro y no se lee), el código de ARCA
    # ("Código 03": 3, 8, 13 y 53 son notas de crédito) o el código de barras del pie (CUIT + tipo de 2 cifras + punto de venta + CAE + vto.)
    nc = (re.search(r"NOTA\s+DE\s+CR[EÉ]DITO", texto, re.I)
          or re.search(r"C[óo]d(?:igo|\.)?\s*(?:N[º°o]\s*)?0*(3|8|13|53)(?!\d)", texto, re.I)
          or any(int(t) in (3, 8, 13, 53) for t in re.findall(r"(?<!\d)(?:20|23|24|27|30|33|34)\d{9}(\d{2})\d{4}\d{14}\d{8}\d(?!\d)", texto)))
    tipo = "nc" if nc else "factura"
    return tipo, frozenset(f"{int(a)}-{int(b)}" for a, b in RE_NRO_COMPROBANTE.findall(texto))


def separar_comprobantes(ruta: Path) -> list[Path]:
    """Un PDF con varias hojas puede traer varios comprobantes juntos (la factura y su nota de crédito
    escaneadas en el mismo archivo). Se lee cada hoja (texto del PDF o, si es un escaneo, el OCR de Windows)
    y se corta donde cambia el comprobante: pasa de factura a nota de crédito (o al revés) o aparece otro número.
    Las hojas sin número siguen al comprobante anterior. Devuelve los PDF de cada uno (o [ruta] si es uno solo)."""
    import pypdfium2 as pdfium
    from . import ia
    from .config import carpeta_base
    ruta = Path(ruta)
    if ruta.suffix.lower() != ".pdf":
        return [ruta]
    doc = pdfium.PdfDocument(str(ruta))
    if len(doc) < 2:
        return [ruta]
    grupos: list[list] = []  # [tipo, números, [índices de hoja]]
    for i in range(len(doc)):
        texto = doc[i].get_textpage().get_text_range() or ""
        if len(texto.strip()) < 50:  # escaneo: OCR de la hoja enderezada
            texto = ia.enderezar_con_texto(doc[i].render(scale=2).to_pil())[1]
        tipo, nros = _clave_hoja(texto)
        g = grupos[-1] if grupos else None
        otro = g is None or (bool(nros) and (tipo != g[0] or (g[1] and not (nros & g[1]))))
        if otro:
            grupos.append([tipo, set(nros), [i]])
        else:
            g[1] |= nros
            g[2].append(i)
    if len(grupos) < 2:
        return [ruta]
    carpeta = carpeta_base() / "separadas"
    carpeta.mkdir(exist_ok=True)
    partes = []
    for n, (tipo, _, hojas) in enumerate(grupos, 1):
        nuevo = pdfium.PdfDocument.new()
        nuevo.import_pages(doc, hojas)
        destino = carpeta / f"{ruta.stem} ({n} {'nota de crédito' if tipo == 'nc' else 'factura'}).pdf"
        nuevo.save(str(destino))
        partes.append(destino)
    return partes


def unir_hojas(rutas: list[Path]) -> Path:
    """PDF con todas las hojas en orden (fotos achicadas a 2500 px para no pasar los 12 MB del ERP)."""
    import io

    import pypdfium2 as pdfium
    from PIL import Image, ImageOps

    CARPETA_UNIDAS.mkdir(exist_ok=True)
    destino = CARPETA_UNIDAS / f"{rutas[0].stem}_{len(rutas)}hojas.pdf"
    doc = pdfium.PdfDocument.new()
    for r in rutas:
        if r.suffix.lower() == ".pdf":
            doc.import_pages(pdfium.PdfDocument(str(r)))
            continue
        img = ImageOps.exif_transpose(Image.open(r)).convert("RGB")  # derecha aunque el celular la guarde girada
        img.thumbnail((2500, 2500))
        buf = io.BytesIO()
        img.save(buf, "PDF", resolution=200, quality=80)
        doc.import_pages(pdfium.PdfDocument(buf.getvalue()))
    doc.save(str(destino))
    return destino


def desde_arca(c) -> Factura:
    """Factura armada con los datos de Mis Comprobantes (ARCA), para cuando no está el PDF.

    Un solo ítem por el neto (el producto lo elige el usuario) y sin archivo: se adjunta la imagen
    sin factura. La alícuota sale de IVA / neto (ARCA da el IVA total)."""
    iva = {}
    if c.iva and c.neto:
        iva[min((0.21, 0.105, 0.27, 0.05, 0.025), key=lambda a: abs(c.iva / c.neto - a))] = c.iva
    neto = c.neto or round(c.total - c.iva, 2)
    f = Factura(archivo="", letra=c.letra, pto=c.pto, nro=c.nro, fecha=c.fecha, cuit_emisor=c.cuit,
                razon_social=c.emisor, cuit_receptor=c.receptor,
                items=[Item("", f"{c.numero} (datos de ARCA)", 1, "", neto, 0, neto, None)],
                neto=neto, iva=iva, otros=round(max(0.0, c.total - neto - c.iva), 2), total=c.total, es_nc=c.es_nc)
    f.avisos = ["Cargada con los datos de ARCA, sin el PDF: se adjunta la imagen sin factura. "
                "Elegí el producto con doble clic."]
    return f


# ---------- asociación con los maestros ----------
def _digitos(x: str) -> str:
    return re.sub(r"\D", "", x or "")


def mismo_comprobante(texto: str, pto: int, nro: int) -> bool:
    """¿El número de factura escrito en el ERP es este punto de venta + número?

    Acepta cualquier forma de escribirlo: 'A-00005-00000406', '00005-00000406', '5-406', 'A00005-406',
    '0000500000406' (todo junto) o solo '406' (sin punto de venta: alcanza con el número)."""
    grupos = re.findall(r"\d+", texto or "")
    if not grupos or not nro:
        return False
    if len(grupos) >= 2:
        return int(grupos[-1]) == nro and int(grupos[-2]) == pto
    g = grupos[0]
    if len(g) > 8:  # punto de venta y número pegados
        return int(g[-8:]) == nro and int(g[:-8]) == pto
    return int(g) == nro


def asociar(f: Factura, maestros: dict, ocs: list[dict]) -> dict:
    """Propone proveedor, centro y producto por ítem. maestros: {proveedores_det, articulos}.

    Devuelve {proveedor, prov_fuente, centro, items: [{producto, categoria, unidad, confianza, fuente,
    alternativas}], duplicada}.
    """
    from rapidfuzz import fuzz

    aprend = leer_json(ARCH_APRENDIDOS, {"productos": {}, "proveedores": {}, "centros": {}})
    res = {"proveedor": None, "prov_fuente": None, "centro": None, "items": [], "duplicada": None, "ocs_abiertas": []}

    # Proveedor: aprendido > CUIT del maestro > nombre parecido
    if f.cuit_emisor in aprend["proveedores"]:
        res["proveedor"], res["prov_fuente"] = aprend["proveedores"][f.cuit_emisor], "aprendido"
    else:
        por_cuit = [p for p in maestros["proveedores_det"] if _digitos(p.get("cuit")) == f.cuit_emisor]
        if por_cuit:
            res["proveedor"], res["prov_fuente"] = por_cuit[0]["proveedor"], "CUIT"
        else:
            nombres = [normalizar(n) for n in (f.fantasia, f.razon_social) if n]
            mejor, puntaje = None, 0.0
            for p in maestros["proveedores_det"]:
                for n in nombres:
                    s = max(fuzz.token_set_ratio(n, normalizar(p["proveedor"])),
                            fuzz.token_set_ratio(n, normalizar(p.get("razonSocial") or "")))
                    if s > puntaje:
                        mejor, puntaje = p["proveedor"], s
            if puntaje >= 85:
                res["proveedor"], res["prov_fuente"] = mejor, f"nombre parecido ({puntaje:.0f}%)"

    # Centro: por el receptor de la factura (ej. "AJO")
    rec = normalizar(f.receptor)
    res["centro"] = aprend["centros"].get(f.cuit_receptor) or next((c for c in CENTROS if c in rec.split()), None)

    # ¿Ya está cargada? mismo proveedor y mismo punto de venta + número en alguna factura (o NC, si es NC:
    # las notas de crédito tienen su propia numeración y pueden repetir el número de una factura)
    if res["proveedor"]:
        for o in ocs:
            if o["proveedor"] == res["proveedor"] and any(mismo_comprobante(n, f.pto, f.nro)
                                                          for n in o.get("ncs" if f.es_nc else "nrosFactura", [])):
                res["duplicada"] = o["numero"]

    # Productos
    arts = {a["producto"]: a for a in maestros["articulos"]}
    hist = {}
    for o in ocs:
        if o["proveedor"] == res["proveedor"]:
            for l in o["lineas"]:
                hist[l["producto"]] = hist.get(l["producto"], 0) + 1
    for it in f.items:
        clave = f"{f.cuit_emisor}|{normalizar(it.descripcion)}"
        d = normalizar(it.descripcion)
        if clave in aprend["productos"] and aprend["productos"][clave] in arts:
            a = arts[aprend["productos"][clave]]
            res["items"].append({"producto": a["producto"], "categoria": a["categoria"], "unidad": a.get("unidad"),
                                 "confianza": 100, "fuente": "aprendido", "alternativas": []})
            continue
        puntajes = []
        for nombre, a in arts.items():
            n = normalizar(nombre)
            # set: palabras en común; sort: que el texto completo se parezca (evita "LOMO" ~ "SALSA LOMO BEEF")
            s = (fuzz.token_set_ratio(d, n) + fuzz.token_sort_ratio(d, n)) / 2
            if nombre in hist:
                s = min(100, s + 15)  # se lo compraste antes a este proveedor
            puntajes.append((s, nombre))
        puntajes.sort(reverse=True)
        s, nombre = puntajes[0] if puntajes else (0, None)
        if nombre and s >= 75:
            a = arts[nombre]
            res["items"].append({"producto": nombre, "categoria": a["categoria"], "unidad": a.get("unidad"),
                                 "confianza": round(s), "fuente": "historial" if nombre in hist else "parecido",
                                 "alternativas": [n for _, n in puntajes[1:4]]})
        else:
            res["items"].append({"producto": None, "categoria": None, "unidad": None, "confianza": round(s),
                                 "fuente": "sin coincidencia", "alternativas": [n for _, n in puntajes[:4]]})
    if not res["duplicada"]:
        res["ocs_abiertas"] = ocs_sin_factura(f, res["proveedor"], [i["producto"] for i in res["items"]], ocs,
                                              res["centro"])
    return res


def _fecha_oc(txt: str):
    """fechaEmision del ERP: '2026-11-12', '12/11/2026' o con hora."""
    from datetime import datetime
    txt = (txt or "").strip()
    for fmt, largo in (("%Y-%m-%d", 10), ("%d/%m/%Y", 10)):
        try:
            return datetime.strptime(txt[:largo], fmt).date()
        except ValueError:
            pass
    return None


def ocs_sin_factura(f: Factura, proveedor: str, productos: list, ocs: list[dict], centro: str = None) -> list[dict]:
    """OC de este proveedor que todavía no tienen factura (se cargó la orden pero no la factura).

    Cada una con: id, numero, fecha, total, centro, estado, iguales (productos de la factura que están en la OC),
    dif (diferencia de importe en %), otra (la cargó la app para otro comprobante), texto y propuesta.
    Ordenadas de la más parecida a la menos. Se propone sola la mejor si se parece de verdad
    (mismo importe, o la mayoría de los productos y un importe cercano) y no hay otra igual de buena.
    """
    from . import control
    if not proveedor or f.es_nc:
        return []
    prods = {p for p in productos if p}
    cands = []
    for o in ocs:
        if o["proveedor"] != proveedor or o.get("nFacturas", 0) or o.get("pagos"):
            continue
        est = (o.get("estado") or "").lower()
        if "anul" in est or "cancel" in est or "rechaz" in est:
            continue
        fecha = _fecha_oc(o.get("fechaEmision"))
        if fecha and f.fecha and not (-30 <= (f.fecha - fecha).days <= 120):
            continue  # muy vieja, o emitida mucho después de la factura
        total = o.get("total") or 0
        # la OC se arma sin IVA (neto), pero a mano a veces se carga con el total de la factura
        difs = [abs(total - x) / x for x in (f.neto, f.total) if x]
        dif = min(difs) if difs else 1.0
        en_oc = {l["producto"] for l in o.get("lineas", [])}
        iguales = len(prods & en_oc)
        parecido = iguales / len(prods) if prods else 0.0
        puntaje = (1 - min(dif, 1)) * 60 + parecido * 40
        cands.append({
            "id": o["id"], "numero": o["numero"], "fecha": fecha, "total": total, "centro": o.get("centro", ""),
            "estado": o.get("estado", ""), "iguales": iguales, "de": len(prods), "dif": dif,
            "otra": control.de_autocarga(o.get("nota", "")), "puntaje": puntaje,
            "fuerte": dif <= 0.02 or (parecido >= 0.6 and dif <= 0.25),
            "centro_distinto": bool(centro and o.get("centro") and o.get("centro") != centro),
        })
    cands.sort(key=lambda c: -c["puntaje"])
    fuertes = [c for c in cands if c["fuerte"]]
    # se propone sola si es la única fuerte, o si le saca mucha ventaja a la segunda
    if fuertes and (len(fuertes) == 1 or fuertes[0]["puntaje"] - fuertes[1]["puntaje"] >= 15):
        fuertes[0]["propuesta"] = True
    return cands


def aprender_centro(cuit_receptor: str, centro: str) -> None:
    """Centro elegido a mano para un receptor (CUIT o DNI) que no se reconoció por el nombre."""
    a = leer_json(ARCH_APRENDIDOS, {"productos": {}, "proveedores": {}, "centros": {}})
    a["centros"][cuit_receptor] = centro
    escribir_json(ARCH_APRENDIDOS, a)


def aprender(f: Factura, proveedor: str, centro: str, productos: list[str]) -> None:
    """Guarda lo que el usuario confirmó, para que la próxima factura salga sola."""
    a = leer_json(ARCH_APRENDIDOS, {"productos": {}, "proveedores": {}, "centros": {}})
    a["proveedores"][f.cuit_emisor] = proveedor
    if f.cuit_receptor:
        a["centros"][f.cuit_receptor] = centro
    for it, prod in zip(f.items, productos):
        a["productos"][f"{f.cuit_emisor}|{normalizar(it.descripcion)}"] = prod
    escribir_json(ARCH_APRENDIDOS, a)

"""Lectura de facturas con IA (OpenAI), para cuando la lectura gratis no alcanza (fotos, formatos raros, sin QR).

Se manda la imagen de cada hoja (y el texto, si es un PDF con texto) y la IA devuelve los datos con el mismo
formato que arma la lectura gratis (facturas.Factura). Después pasan por los mismos controles: ítems = neto,
neto + IVA + otros = total y, si se pudo leer, total = QR de ARCA.

Necesita una clave de OpenAI en Configuración. Cada factura cuesta centavos de dólar.
"""
import base64
import io
import json
import urllib.error
import urllib.request
from datetime import date
from pathlib import Path

URL = "https://api.openai.com/v1/chat/completions"
MODELO = "gpt-6.1-terra"  # se puede cambiar en Configuración (gpt-5.4-mini: parecido de precio y precisión)
MAX_HOJAS = 6
MAX_IMAGENES = 12  # hojas + recortes ampliados
MODOS = {"nunca": "No usar IA", "si_falla": "Solo si la lectura gratis falla", "siempre": "Siempre"}

_NUM = {"type": "number"}
_NUM_O_NULL = {"type": ["number", "null"]}
_TXT = {"type": "string"}


def _objeto(props: dict) -> dict:
    return {"type": "object", "properties": props, "required": list(props), "additionalProperties": False}


ESQUEMA = _objeto({
    "letra": {"type": "string", "enum": ["A", "B", "C", "M", "E", ""]},
    "es_nota_credito": {"type": "boolean"},
    "punto_venta": {"type": "integer"},
    "numero": {"type": "integer"},
    "fecha": _TXT,
    "cuit_emisor": _TXT,
    "razon_social_emisor": _TXT,
    "nombre_fantasia": _TXT,
    "cuit_receptor": _TXT,
    "receptor": _TXT,
    "items": {"type": "array", "items": _objeto({
        "codigo": _TXT, "descripcion": _TXT, "cantidad": _NUM, "unidad": _TXT, "precio_unitario": _NUM,
        "bonificacion_pct": _NUM, "subtotal": _NUM, "alicuota_iva": _NUM_O_NULL})},
    "descuento_general": _NUM,
    "neto": _NUM,
    "iva": {"type": "array", "items": _objeto({"alicuota": _NUM, "importe": _NUM})},
    "otros_impuestos": _NUM,
    "total": _NUM,
    "cae": _TXT,
})

INSTRUCCIONES = """Sos un asistente que lee facturas argentinas (ARCA/AFIP) recibidas de proveedores y devuelve sus datos.
Reglas:
- letra: A, B, C, M o E (la letra grande del recuadro). es_nota_credito: true si es Nota de Crédito.
- punto_venta y numero: los dos números del comprobante (ej. 00005-00065096 -> 5 y 65096).
- fecha: la de emisión (la que dice FECHA en el encabezado, junto al número), formato AAAA-MM-DD. Si el año
  está con 2 dígitos (12/11/26) es 2026. No uses fechas de vencimiento ni de textos legales.
- cuit_emisor: CUIT de quien EMITE la factura (el proveedor, el del logo, arriba a la izquierda), solo los 11
  dígitos. No pongas el CUIT del cliente: si el del proveedor no se lee, dejalo vacío. razon_social_emisor y nombre_fantasia del emisor.
- cuit_receptor y receptor: CUIT (o DNI) y razón social del CLIENTE al que está dirigida la factura. Solo dígitos en
  cuit_receptor. Si figura "CLIENTE: 496393 TUYA S.A." y también "NOMBRE FANTASIA: RIBS AL RIO", receptor es la
  razón social (TUYA S.A.), no el nombre de fantasía.
- items: un renglón por producto o servicio, en el orden de la factura. cantidad y precio_unitario como están impresos.
  bonificacion_pct: % de descuento o bonificación DE ESE renglón, leído en su propia columna "% Desc." / "Bonif."
  (0 si en ese renglón dice 0,00 o no hay; no copies el % de los otros renglones). subtotal: importe final del
  renglón tal como está impreso (ya con su bonificación). En facturas A, subtotal es SIN IVA; en B y C, como esté impreso (con IVA
  incluido). alicuota_iva: % del renglón (ej. 21), null si no figura.
  Un renglón que es solo un descuento (ej. "Descuento", "Bonificación", "Dto. pronto pago" con importe negativo)
  NO es un ítem: va en descuento_general.
- descuento_general: importe en pesos (positivo) de los descuentos o bonificaciones sobre el total de la factura
  (al pie o como renglón aparte), en la misma base que los subtotales (sin IVA en A). Si figura como %, calculá el
  importe sobre la suma de los renglones. 0 si no hay. No incluyas las bonificaciones que ya están en cada renglón.
- neto: en A, el importe neto gravado total (sin IVA, sin percepciones), ya con los descuentos. En B y C: total menos otros_impuestos.
- iva: en A, una entrada por alícuota con su importe (alicuota en %: 21, 10.5, 27, 5, 2.5). En B y C, lista vacía.
- otros_impuestos: suma de percepciones, retenciones, impuestos internos y otros tributos (0 si no hay).
- total: el importe total de la factura.
- Facturas de bebidas (Quilmes, Cervecería y Maltería, Coca-Cola, etc.) con columnas como BULTOS, PRECIO UNI,
  PRECIO BRUTO, DESCUENTO, SUBTOTAL, %II, IMP.INTERNO, INT.NO GRAV., IMP. IVA, TOTAL, PREC.UNI.FINAL:
  cantidad = BULTOS; precio_unitario = PRECIO UNI (sin impuestos); bonificacion_pct = DESCUENTO / PRECIO BRUTO × 100;
  subtotal = la columna SUBTOTAL del renglón (neto: sin impuestos internos ni IVA), NO la columna TOTAL ni
  PREC.UNI.FINAL. Renglones como "SERVICIO LOGISTICO" también son ítems.
  neto = SUBTOTAL del pie (la suma de los SUBTOTAL de los renglones). IVA = IVA INSC. del pie (alícuota 21).
  otros_impuestos = IMP.INTERNOS + INT NO GRAV + IVA NO INSC. + PERC.IN.BR. + PERC.IVA + cualquier otra percepción
  del pie. "SUBTOTAL 2" no es el neto. Los resúmenes de descuentos ya aplicados en los renglones (ej. "Desc x
  VOL.ADIC.", "FAC.DTO.NEGOC") y las bases de percepción (ej. "CABA RG987/12 ... GAS ... CZA ...") NO son
  descuento_general ni ítems.
- La imagen puede venir acompañada de recortes ampliados de la misma hoja para leer mejor la letra chica: son la
  MISMA factura, no sumes dos veces lo que se repite entre la hoja entera y los recortes.
- Importes como números con punto decimal (1.234,56 en la factura -> 1234.56). Si un dato no está, "" o 0.
- No inventes renglones ni importes: copiá lo que está impreso. Si hay varias hojas, es UNA sola factura."""


def aviso(etapa: str) -> None:
    """La reemplaza la ventana mientras lee, para mostrar en qué etapa va ("imagenes", "ia")."""


class ErrorIA(Exception):
    pass


def _jpeg(img) -> str:
    """PIL.Image -> data URL JPEG, achicada a 2000 px de lado (alcanza para leer y es más barata)."""
    img = img.convert("RGB")
    img.thumbnail((2000, 2000))
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=85)
    return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()


def _enderezar(img):
    return enderezar_con_texto(img)[0]


def enderezar_con_texto(img):
    """Hoja escaneada de costado o al revés: se prueba a 0, 90, 180 y 270 grados con el OCR de Windows y se
    deja la que tiene más palabras legibles. Devuelve (imagen derecha, texto leído). Si el OCR no está,
    se deja como vino y sin texto."""
    import re
    try:
        import cv2
        import numpy as np
        from . import ocr
        gris = np.array(img.convert("L"))
        mejor, puntos, texto = 0, -1, ""
        for grados, rot in ((0, None), (90, cv2.ROTATE_90_CLOCKWISE), (180, cv2.ROTATE_180),
                            (270, cv2.ROTATE_90_COUNTERCLOCKWISE)):
            g = gris if rot is None else cv2.rotate(gris, rot)
            res = ocr._ocr(ocr._escalar(g, 2400))
            p = sum(1 for linea in res.lines for w in linea.words
                    if re.fullmatch(r"[A-Za-zÁÉÍÓÚÑáéíóúñ]{3,}", w.text))
            if p > puntos:
                mejor, puntos, texto = grados, p, ocr._renglones(res)
            if grados == 0 and p >= 120:
                break  # derecha y bien legible: no hace falta probar más
        # PIL rota en sentido antihorario: 90 horario de cv2 = rotate(-90)
        return (img.rotate(-mejor, expand=True) if mejor else img), texto
    except Exception:
        return img, ""


def _recortes(img) -> list:
    """Hoja apaisada: además de la hoja entera, cuatro cuartos que se superponen. OpenAI achica cada imagen a
    768 px del lado corto, así que en una hoja apaisada la letra chica no se lee; cada cuarto llega con
    casi el doble de detalle."""
    w, h = img.size
    if w < 1.3 * h:
        return []
    xs, ys = (0, int(w * 0.42)), (0, int(h * 0.42))
    return [img.crop((x, y, x + int(w * 0.58), y + int(h * 0.58))) for y in ys for x in xs]


def imagenes(rutas: list[Path], textos: list | None = None) -> list[str]:
    """Las hojas de la factura como imágenes (PDF: cada página; fotos: derechas según el celular), enderezadas
    si se escanearon de costado, y con recortes ampliados si la hoja es apaisada."""
    import pypdfium2 as pdfium
    from PIL import Image, ImageOps

    hojas = []
    for r in rutas:
        if r.suffix.lower() == ".pdf":
            from .facturas import paginas_primera_copia
            doc = pdfium.PdfDocument(str(r))
            # sin el DUPLICADO / TRIPLICADO: la misma factura dos veces confunde a la IA (se saltea renglones)
            for i in (paginas_primera_copia(r) or range(len(doc)))[:MAX_HOJAS]:
                hojas.append(doc[i].render(scale=2.5).to_pil())
        else:
            hojas.append(ImageOps.exif_transpose(Image.open(r)))
    res = []
    for img in hojas[:MAX_HOJAS]:
        img, texto = enderezar_con_texto(img)
        if textos is not None:
            textos.append(texto)
        res.append(_jpeg(img))
        res += [_jpeg(c) for c in _recortes(img)]
    return res[:MAX_IMAGENES]


def _pedir(cfg: dict, mensajes: list, timeout=120, esfuerzo="low") -> dict:
    clave = (cfg.get("openai_api_key") or "").strip()
    if not clave:
        raise ErrorIA("Falta la clave de OpenAI en Configuración.")
    modelo = (cfg.get("openai_modelo") or MODELO).strip()
    cuerpo = {"model": modelo, "messages": mensajes,
              "response_format": {"type": "json_schema",
                                  "json_schema": {"name": "factura", "strict": True, "schema": ESQUEMA}}}
    # Los modelos que "razonan" (gpt-5 en adelante, o1/o3/o4…) no aceptan temperature y sí el nivel de
    # razonamiento; los viejos (gpt-4…) al revés. Si el modelo rechaza alguno, se reintenta sin ese parámetro.
    if not modelo.startswith(("gpt-4", "gpt-3", "chatgpt")):
        cuerpo["reasoning_effort"] = esfuerzo
    else:
        cuerpo["temperature"] = 0
    for _ in range(3):
        try:
            r = _post(cuerpo, clave, timeout)
            from . import contador
            contador.sumar("solicitudes")  # cada pedido a OpenAI se cobra
            return r
        except urllib.error.HTTPError as e:
            try:
                msg = json.loads(e.read()).get("error", {}).get("message", "")
            except Exception:
                msg = ""
            sobra = next((p for p in ("temperature", "reasoning_effort") if p in cuerpo and p in msg), None)
            if e.code == 400 and sobra:
                del cuerpo[sobra]
                continue
            _error_http(e.code, msg, modelo)
        except (urllib.error.URLError, TimeoutError) as e:
            raise ErrorIA(f"No se pudo conectar con OpenAI ({getattr(e, 'reason', e)}). ¿Hay internet?")
    raise ErrorIA("OpenAI no aceptó el pedido.")


def _post(cuerpo: dict, clave: str, timeout: int) -> dict:
    req = urllib.request.Request(URL, data=json.dumps(cuerpo).encode(), method="POST",
                                 headers={"Authorization": f"Bearer {clave}", "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())


def _error_http(code: int, msg: str, modelo: str):
    """Error de OpenAI explicado para el usuario."""
    if code == 401:
        raise ErrorIA("OpenAI rechazó la clave: revisala en Configuración.")
    if code == 429:
        raise ErrorIA("OpenAI no atiende por límite o falta de saldo en la cuenta "
                      "(platform.openai.com › Billing). " + msg)
    if code == 404 or "model" in msg.lower():
        raise ErrorIA(f"OpenAI no reconoce el modelo «{modelo}» o tu proyecto no lo tiene habilitado: "
                      f"cambialo en Configuración. {msg}")
    raise ErrorIA(f"OpenAI respondió error {code}: {msg}")


def leer(rutas: list[Path], cfg: dict, texto_pdf: str = ""):
    """Lee la factura con la IA y devuelve una facturas.Factura (sin validar)."""

    rutas = [Path(r) for r in rutas]
    contenido = [{"type": "text", "text": "Leé esta factura y devolvé sus datos."
                                         + (f"\n\nTexto que trae el PDF (puede venir desordenado):\n{texto_pdf[:15000]}"
                                            if texto_pdf.strip() else "")}]
    textos_ocr: list[str] = []
    aviso("imagenes")
    contenido += [{"type": "image_url", "image_url": {"url": u, "detail": "high"}} for u in imagenes(rutas, textos_ocr)]
    aviso("ia")
    mensajes = [{"role": "system", "content": INSTRUCCIONES}, {"role": "user", "content": contenido}]
    f, respuesta = _consultar(cfg, mensajes, rutas, textos_ocr, texto_pdf)
    dif = _diferencia_renglones(f)
    if dif is not None:
        # Los renglones no suman el neto (le faltó o le sobró alguno, o leyó mal un importe): se le pide
        # una vez que revise, con más cuidado. Queda la lectura que mejor cierra.
        aviso("ia")
        mensajes += [{"role": "assistant", "content": respuesta},
                     {"role": "user", "content": f"Revisá tu lectura: los renglones suman {sum(i.subtotal for i in f.items):.2f} "
                                                 f"y el neto es {f.neto:.2f} (diferencia {dif:.2f}). Puede faltar o "
                                                 "sobrar algún renglón (leé TODOS, de todas las hojas), o haber un "
                                                 "importe o un descuento mal leído. Volvé a leer la factura completa "
                                                 "y devolvé los datos corregidos."}]
        try:
            f2, _r = _consultar(cfg, mensajes, rutas, textos_ocr, texto_pdf, esfuerzo="medium")
        except ErrorIA:
            f2 = None
        if f2 is not None:
            dif2 = _diferencia_renglones(f2)
            if dif2 is None or abs(dif2) < abs(dif):
                f = f2
                f.avisos.append("La primera lectura de la IA no cerraba: se le pidió que la revise.")
    return f


def _diferencia_renglones(f) -> float | None:
    """Cuánto difieren los renglones del neto, si no cierran (None si cierran o no hay renglones)."""
    if not f.items or not f.neto:
        return None
    dif = round(sum(i.subtotal for i in f.items) - f.neto, 2)
    return dif if abs(dif) > max(1.0, abs(f.neto) * 0.005) else None


def _consultar(cfg, mensajes, rutas, textos_ocr, texto_pdf, esfuerzo="low"):
    """Le pide la factura a la IA y arma la Factura. Devuelve (factura, respuesta tal cual)."""
    from .facturas import Factura, Item, aplicar_descuentos

    r = _pedir(cfg, mensajes, esfuerzo=esfuerzo)
    aviso("revisando")
    try:
        respuesta = r["choices"][0]["message"]["content"]
        d = json.loads(respuesta)
    except (KeyError, IndexError, TypeError, ValueError):
        raise ErrorIA("OpenAI no devolvió los datos de la factura.")

    def dig(x):
        return "".join(c for c in str(x or "") if c.isdigit())

    try:
        fecha = date.fromisoformat(d["fecha"][:10])
    except (ValueError, TypeError):
        fecha = None
    f = Factura(archivo=str(rutas[0]), letra=d["letra"], pto=int(d["punto_venta"] or 0), nro=int(d["numero"] or 0),
                fecha=fecha, cuit_emisor=dig(d["cuit_emisor"]), razon_social=d["razon_social_emisor"].strip(),
                fantasia=d["nombre_fantasia"].strip(), cuit_receptor=dig(d["cuit_receptor"]),
                receptor=d["receptor"].strip(), es_nc=bool(d["es_nota_credito"]), cae=dig(d["cae"]),
                neto=round(float(d["neto"]), 2), otros=round(float(d["otros_impuestos"]), 2),
                total=round(float(d["total"]), 2))
    for x in d["iva"]:
        if x["importe"]:
            ali = round(float(x["alicuota"]) / 100, 3)
            f.iva[ali] = round(f.iva.get(ali, 0) + float(x["importe"]), 2)
    descuento = abs(float(d["descuento_general"] or 0))
    for it in d["items"]:
        subtotal = round(float(it["subtotal"] or 0), 2)
        if subtotal < 0 and not d["es_nota_credito"]:  # un renglón de descuento que la IA dejó como ítem
            # (en una nota de crédito todos los renglones vienen en negativo: se pasan a positivo más abajo)
            descuento += -subtotal
            continue
        cantidad, precio = float(it["cantidad"] or 0), float(it["precio_unitario"] or 0)
        if cantidad <= 0:
            # Renglón sin cantidad (servicios, expensas, "gastos comunes"): 1 × el importe. Con cantidad 0 la OC
            # suma $0 y el ERP no la emite.
            cantidad, precio = 1.0, (precio if precio and abs(precio - subtotal) <= 1 else subtotal)
        elif not precio and subtotal:
            precio = round(subtotal / cantidad, 4)
        f.items.append(Item(it["codigo"].strip(), it["descripcion"].strip(), cantidad,
                            it["unidad"].strip(), precio, float(it["bonificacion_pct"] or 0),
                            subtotal, None if it["alicuota_iva"] is None else float(it["alicuota_iva"]) / 100))
    f.es_foto = any(r.suffix.lower() != ".pdf" for r in rutas)
    f.por_ia = True
    if f.letra == "A":
        for it in f.items:
            # el subtotal impreso ya viene descontado pero la IA no anotó el %: se calcula (se ve en Desc.)
            bruto = it.cantidad * it.precio
            if not it.bonif and bruto > 0 and 0 < it.subtotal < bruto - 1:
                it.bonif = round((1 - it.subtotal / bruto) * 100, 2)
    if f.es_nc:
        _nc_en_positivo(f)
        descuento = abs(descuento)
    aplicar_descuentos(f, descuento)
    texto = "\n".join(textos_ocr) + "\n" + (texto_pdf or "")
    _letra_por_codigo(f, texto)
    _controlar_numero(f, texto)
    return f, respuesta


def _letra_por_codigo(f, texto: str) -> None:
    """Si la IA no leyó la letra (el recuadro quedó cortado en el escaneo), sale del código de ARCA impreso
    ("Código 03") o del código de barras del pie (CUIT + tipo de 2 cifras + punto de venta + CAE + vto.)."""
    import re
    from .facturas import TIPOS
    if f.letra:
        return
    m = re.search(r"C[óo]d(?:igo|\.)?\s*(?:N[º°o]\s*)?0*(\d{1,2})(?!\d)", texto or "", re.I)
    codigos = [int(m.group(1))] if m else []
    codigos += [int(t) for t in re.findall(r"(?<!\d)(?:20|23|24|27|30|33|34)\d{9}(\d{2})\d{4}\d{14}\d{8}\d(?!\d)",
                                          texto or "")]
    for c in codigos:
        if c in TIPOS:
            f.letra, es_nc = TIPOS[c]
            f.es_nc = f.es_nc or es_nc
            f.avisos.append(f"La letra no se leyó: es {f.letra} según el código de ARCA ({c:02d}).")
            return


def _nc_en_positivo(f) -> None:
    """Las notas de crédito suelen venir impresas en negativo (-4.500,00). La app y el ERP las manejan en
    positivo (el ERP las resta solo): neto, IVA, otros, total y renglones van sin signo."""
    f.neto, f.otros, f.total = abs(f.neto), abs(f.otros), abs(f.total)
    f.iva = {k: abs(v) for k, v in f.iva.items()}
    for it in f.items:
        it.cantidad, it.precio, it.subtotal = abs(it.cantidad), abs(it.precio), abs(it.subtotal)


def _controlar_numero(f, texto: str) -> None:
    """Sin QR, el número sale solo de la IA y a veces le agrega o cambia un dígito (0003-01409958 en vez de
    0003-00140958). Si el OCR de la hoja leyó un único número con el mismo punto de venta y no coincide,
    vale el del OCR (el QR, si después aparece, corrige igual)."""
    import re
    nros = {(int(a), int(b)) for a, b in re.findall(r"(?<!\d)(\d{4,5})\s*-\s*(\d{8})(?!\d)", texto or "")}
    if not f.pto or (f.pto, f.nro) in nros:
        return
    mismos = [n for p, n in nros if p == f.pto]
    if len(mismos) == 1:
        antes = f.numero
        f.nro = mismos[0]
        f.avisos.append(f"Número corregido con el texto de la hoja: {antes} → {f.numero}. Revisalo.")


def probar(cfg: dict) -> str:
    """Pedido mínimo para ver que la clave y el modelo funcionan."""
    r = _pedir(cfg, [{"role": "user", "content": "Devolvé una factura vacía de prueba."}], timeout=30)
    return r.get("model", cfg.get("openai_modelo") or MODELO)

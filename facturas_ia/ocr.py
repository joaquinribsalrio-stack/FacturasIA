"""OCR gratis y sin internet con el motor que trae Windows 10/11 (Windows.Media.Ocr).

Devuelve el texto armado en renglones (palabras agrupadas por altura), igual que el texto
de un PDF, para que el mismo lector de facturas sirva para fotos.
"""
import asyncio
import statistics
import tempfile
from pathlib import Path

import cv2
import numpy as np

EXTENSIONES = (".jpg", ".jpeg", ".png", ".bmp", ".tif", ".tiff", ".webp")


def _leer_imagen(ruta: Path) -> np.ndarray:
    img = cv2.imdecode(np.fromfile(str(ruta), dtype=np.uint8), cv2.IMREAD_GRAYSCALE)
    if img is None:
        raise ValueError(f"No se pudo abrir la imagen {ruta.name}")
    return img


def _escalar(img: np.ndarray, lado: int) -> np.ndarray:
    lado = min(lado, 9500)  # límite del OCR de Windows: 10000 px
    f = lado / max(img.shape)
    return cv2.resize(img, None, fx=f, fy=f, interpolation=cv2.INTER_CUBIC if f > 1 else cv2.INTER_AREA)


def _variantes(img: np.ndarray):
    """Tratamientos a probar: en las pruebas, agrandar (sin filtros) fue lo que más ayudó en fotos."""
    grande = _escalar(img, 4000)
    yield "agrandada", grande
    yield "agrandada y nítida", cv2.addWeighted(grande, 1.6, cv2.GaussianBlur(grande, (0, 0), 3), -0.6, 0)
    yield "original", _escalar(img, max(2200, min(max(img.shape), 4000)))


def _rotar(img: np.ndarray, angulo: float) -> np.ndarray:
    h, w = img.shape[:2]
    m = cv2.getRotationMatrix2D((w / 2, h / 2), angulo, 1.0)
    cos, sin = abs(m[0, 0]), abs(m[0, 1])
    nw, nh = int(h * sin + w * cos), int(h * cos + w * sin)
    m[0, 2] += nw / 2 - w / 2
    m[1, 2] += nh / 2 - h / 2
    return cv2.warpAffine(img, m, (nw, nh), borderValue=255)


async def _reconocer(ruta_png: str):
    from winrt.windows.globalization import Language
    from winrt.windows.graphics.imaging import BitmapDecoder
    from winrt.windows.media.ocr import OcrEngine
    from winrt.windows.storage import FileAccessMode, StorageFile

    archivo = await StorageFile.get_file_from_path_async(ruta_png)
    stream = await archivo.open_async(FileAccessMode.READ)
    bitmap = await (await BitmapDecoder.create_async(stream)).get_software_bitmap_async()
    motor = None
    for tag in ("es-AR", "es-ES", "es-MX", "es"):
        if OcrEngine.is_language_supported(Language(tag)):
            motor = OcrEngine.try_create_from_language(Language(tag))
            break
    motor = motor or OcrEngine.try_create_from_user_profile_languages()
    if motor is None:
        raise RuntimeError("Windows no tiene instalado el reconocimiento de texto (OCR) en español.")
    return await motor.recognize_async(bitmap)


def _ocr(img: np.ndarray):
    with tempfile.TemporaryDirectory() as d:
        ruta = str(Path(d) / "pagina.png")
        cv2.imwrite(ruta, img)
        return asyncio.run(_reconocer(ruta))


def _renglones(resultado) -> str:
    palabras = []
    for linea in resultado.lines:
        for w in linea.words:
            r = w.bounding_rect
            palabras.append((r.x, r.y + r.height / 2, r.height, w.text))
    if not palabras:
        return ""
    tolerancia = statistics.median(p[2] for p in palabras) * 0.6
    palabras.sort(key=lambda p: p[1])
    filas: list[list] = []
    for p in palabras:
        if filas and abs(p[1] - filas[-1][0]) <= tolerancia:
            filas[-1][1].append(p)
            filas[-1][0] = sum(x[1] for x in filas[-1][1]) / len(filas[-1][1])
        else:
            filas.append([p[1], [p]])
    return "\n".join(" ".join(x[3] for x in sorted(f[1], key=lambda x: x[0])) for f in filas)


def lecturas(ruta: Path):
    """Por cada tratamiento: (nombre, texto en renglones, imagen enderezada). Generador: el que llama
    puede cortar apenas una lectura cierra todas las cuentas."""
    for nombre, img in _variantes(_leer_imagen(Path(ruta))):
        res = _ocr(img)
        angulo = res.text_angle or 0.0
        if abs(angulo) > 0.3:  # foto torcida: se endereza y se vuelve a leer
            img = _rotar(img, angulo)
            res = _ocr(img)
        yield nombre, _renglones(res), img


def _zxing(img: np.ndarray) -> str:
    try:
        import zxingcpp
    except ImportError:
        return ""
    for prueba in (img, cv2.resize(img, None, fx=2, fy=2, interpolation=cv2.INTER_CUBIC) if max(img.shape) < 3000 else None):
        if prueba is None:
            continue
        for r in zxingcpp.read_barcodes(prueba):
            if r.text:
                return r.text
    return ""


def leer_qr_imagen(img: np.ndarray) -> str:
    """Texto del QR de una foto ya enderezada ('' si no se encuentra)."""
    url = _zxing(img)
    if url:
        return url
    import time
    hasta = time.time() + 10  # OpenCV puede tardar minutos con hojas escaneadas grandes: es solo una ayuda
    for escala in (1.0, 0.5, 0.75, 1.5, 2.0):
        if time.time() > hasta or max(img.shape) * escala > 6000:
            continue
        prueba = img if escala == 1.0 else cv2.resize(img, None, fx=escala, fy=escala)
        for detector in (cv2.QRCodeDetector(), cv2.QRCodeDetectorAruco()):
            try:
                url, _, _ = detector.detectAndDecode(prueba)
            except cv2.error:
                url = ""
            if url:
                return url
    return ""

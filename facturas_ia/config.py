"""Configuración y rutas de Facturas IA.

Todos los archivos de datos viven al lado del .exe (o de main.py), así el
programa es portable: se copia la carpeta y listo.
"""
import json
import sys
from pathlib import Path


def carpeta_base() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent
    return Path(__file__).resolve().parent.parent


BASE = carpeta_base()
ARCH_CONFIG = BASE / "config.json"
ARCH_REGLAS = BASE / "equivalencias.json"
ARCH_ESTADO = BASE / "estado_cargas.json"
ARCH_COMPROBANTES = BASE / "comprobantes.json"
ARCH_COLA_MANUAL = BASE / "cola_manual.json"
CARPETA_CAPTURAS = BASE / "capturas"
CARPETA_LOGS = BASE / "logs"
ARCH_NC_PENDIENTES = BASE / "ncs_pendientes.json"  # NC que esperan que su OC tenga la factura
CARPETA_NC_PENDIENTES = BASE / "ncs_pendientes"     # copia de esos archivos
CARPETA_DRIVE = BASE / "drive_descargas"  # copia local de las facturas bajadas de Drive

DEFAULT = {
    "erp_url": "https://erpribs.netlify.app/",
    "usuario_erp": "",
    "clave_erp": "",
    "responsable": "",  # el que figura en la recepción (si está vacío, el usuario del ERP)
    "navegador_visible": False,
    "velocidad": 2,  # posición en VELOCIDADES (2 = recomendada)
    # Lectura de facturas con IA (ia.py)
    "openai_api_key": "",
    "openai_modelo": "gpt-6.1-terra",
    "ia_modo": "siempre",
    # Carpeta de Google Drive (opcional, drive.py)
    "google_client_id": "",
    "google_client_secret": "",
    "google_refresh_token": "",
    "google_cuenta": "",
    "drive_carpeta_id": "",
    "drive_carpeta_nombre": "",
    "drive_subcarpetas": {},  # {"Por cargar": id, "Cargadas": id}
    # Descarga de Mis Comprobantes (arca_descarga.py): el CUIT con el que se ingresa (la clave la pone el usuario)
    "cuit_arca": "",
}

# Cada cuánto se consulta la base del ERP después de cada paso (factor sobre las pausas) y si se espera
# a que suban los archivos antes del paso siguiente. Esta app usa siempre la recomendada.
VELOCIDADES = (
    ("Máxima", 0.5, False, ""),
    ("Rápida", 0.5, True, ""),
    ("Recomendada", 1.0, True, ""),
    ("Tranquila", 1.5, True, ""),
    ("Muy tranquila", 2.0, True, ""),
)


def velocidad(cfg: dict) -> tuple:
    """(nombre, factor de pausas, esperar archivos, descripción) según la Configuración."""
    try:
        return VELOCIDADES[max(0, min(len(VELOCIDADES) - 1, int(cfg.get("velocidad", 2))))]
    except (TypeError, ValueError):
        return VELOCIDADES[2]


def leer_json(ruta: Path, defecto):
    try:
        return json.loads(ruta.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return defecto
    except json.JSONDecodeError as e:
        raise RuntimeError(f"El archivo {ruta.name} está dañado: {e}") from e


def escribir_json(ruta: Path, datos) -> None:
    # Escritura atómica: si se corta a mitad de camino no se pierde el archivo anterior
    tmp = ruta.with_suffix(ruta.suffix + ".tmp")
    tmp.write_text(json.dumps(datos, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(ruta)


# Modelos que OpenAI dio de baja: se pasa solo al actual (si no, la lectura con IA deja de andar)
MODELOS_RETIRADOS = {"gpt-5-mini", "gpt-5-mini-2025-08-07", "gpt-5-nano", "gpt-5", "o3", "o3-mini", "o4-mini"}


def cargar_config() -> dict:
    cfg = dict(DEFAULT)
    cfg.update(leer_json(ARCH_CONFIG, {}))
    if (cfg.get("openai_modelo") or "").strip() in MODELOS_RETIRADOS:
        cfg["openai_modelo"] = DEFAULT["openai_modelo"]
    return cfg


def guardar_config(cfg: dict) -> None:
    escribir_json(ARCH_CONFIG, cfg)


def responsable(cfg: dict) -> str:
    """El que figura en la recepción: el configurado o, si no hay, el usuario del ERP."""
    return (cfg.get("responsable") or cfg.get("usuario_erp") or "").strip().upper()


def configurada(cfg: dict) -> bool:
    """Tiene lo mínimo para trabajar: usuario y clave del ERP y clave de OpenAI."""
    return all((cfg.get(k) or "").strip() for k in ("usuario_erp", "clave_erp", "openai_api_key"))

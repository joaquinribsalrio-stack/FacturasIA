"""Actualizar FacturasIA desde GitHub sin pasar el archivo a mano.

Baja el .exe de la última versión publicada al lado del actual (FacturasIA.nuevo.exe), arma un .bat que
espera a que el programa se cierre, reemplaza el .exe y lo vuelve a abrir, y cierra el programa.
"""
import subprocess
import sys
from pathlib import Path

from . import VERSION, github


def es_exe() -> bool:
    return bool(getattr(sys, "frozen", False))


def hay_nueva() -> dict | None:
    """La última versión publicada, si es más nueva que esta."""
    info = github.ultima_version()
    if info and github.version_tupla(info["version"]) > github.version_tupla(VERSION):
        return info
    return None


def bajar(info: dict, avance=None) -> Path:
    exe = Path(sys.executable)
    nuevo = exe.with_name(exe.stem + ".nuevo.exe")
    github.descargar(info["asset_id"], nuevo, avance)
    return nuevo


def reemplazar_y_reabrir(nuevo: Path) -> None:
    """Deja corriendo un .bat que, cuando el programa se cierre, pone el nuevo en su lugar y lo abre."""
    exe = Path(sys.executable)
    bat = exe.with_name("actualizar_facturasia.bat")
    bat.write_text(
        "@echo off\r\n"
        "chcp 65001 >nul\r\n"
        "set N=0\r\n"
        ":otra\r\n"
        f'move /Y "{nuevo}" "{exe}" >nul 2>&1\r\n'
        "if errorlevel 1 (\r\n"
        "  set /a N+=1\r\n"
        "  if %N% GEQ 90 goto fin\r\n"
        "  timeout /t 1 /nobreak >nul\r\n"
        "  goto otra\r\n"
        ")\r\n"
        f'start "" "{exe}"\r\n'
        ":fin\r\n"
        'del "%~f0"\r\n', encoding="utf-8")
    subprocess.Popen(["cmd", "/c", str(bat)], cwd=str(exe.parent),
                     creationflags=subprocess.CREATE_NO_WINDOW | subprocess.DETACHED_PROCESS)

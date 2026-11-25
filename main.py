"""Facturas IA: punto de entrada (también es el que empaqueta PyInstaller)."""
import ctypes
import sys

from facturas_ia.app import main

if __name__ == "__main__":
    if sys.platform == "win32":
        try:  # letra nítida con la escala de Windows (125 %, 150 %…): sin esto se ve borrosa
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:
            pass
    main()

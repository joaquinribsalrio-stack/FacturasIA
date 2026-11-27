"""Facturas IA: punto de entrada (también es el que empaqueta PyInstaller)."""
import ctypes
import sys

# Certificados de las conexiones seguras (GitHub, OpenAI, Google): los valida Windows, igual que Chrome o Edge.
# Sin esto, en algunas PCs (antivirus que revisan las conexiones, Windows sin certificados intermedios) falla
# con "CERTIFICATE_VERIFY_FAILED: unable to get local issuer certificate".
try:
    import truststore
    truststore.inject_into_ssl()
except Exception:
    pass

from facturas_ia.app import main  # noqa: E402

if __name__ == "__main__":
    if sys.platform == "win32":
        try:  # letra nítida con la escala de Windows (125 %, 150 %…): sin esto se ve borrosa
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:
            pass
    main()

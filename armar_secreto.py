"""Antes de compilar: pone el token de GitHub (github_token.txt) adentro del programa (facturas_ia/secreto.py).

Ninguno de los dos archivos se sube al repositorio. Sin github_token.txt, el .exe sale sin acceso a GitHub
(no puede actualizarse ni compartir el contador).
"""
from pathlib import Path

aqui = Path(__file__).parent
archivo = aqui / "github_token.txt"
token = archivo.read_text(encoding="utf-8").strip() if archivo.exists() else ""
(aqui / "facturas_ia" / "secreto.py").write_text(
    '"""Generado por armar_secreto.py al compilar. No se sube al repositorio."""\n'
    f"GITHUB_TOKEN = {token!r}\n", encoding="utf-8")
print("Token de GitHub:", "incluido" if token else "NO HAY (falta github_token.txt)")

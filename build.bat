@echo off
REM Genera FacturasIA.exe en esta misma carpeta (al lado de config.json y los .json de datos)
cd /d "%~dp0"
python -m pip install --quiet playwright pyinstaller pdfplumber pypdfium2 opencv-python-headless rapidfuzz pillow truststore
python armar_secreto.py
python -m PyInstaller --noconfirm --onefile --windowed --name FacturasIA --icon "%~dp0facturas_ia.ico" ^
  --collect-all playwright --collect-all pypdfium2 --collect-all pypdfium2_raw --collect-data pdfminer ^
  --distpath . --workpath build --specpath build main.py
echo.
echo Listo: FacturasIA.exe
if "%1"=="" pause

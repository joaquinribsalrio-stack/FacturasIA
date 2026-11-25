@echo off
REM Publica la versión actual en GitHub: las otras PCs la bajan con Configuración > Actualizar.
REM Antes: subir VERSION en facturas_ia\__init__.py y escribir las novedades en novedades.txt
cd /d "%~dp0"
for /f "tokens=2 delims==" %%v in ('findstr /b "VERSION" facturas_ia\__init__.py') do set V=%%v
set V=%V: =%
set V=%V:"=%
set V=%V:#=%
for /f "tokens=1" %%v in ("%V%") do set V=%%v
echo Publicando la version %V%...
call build.bat nopause
if not exist novedades.txt echo Versión %V%> novedades.txt
git add -A
git commit -m "Versión %V%"
git pull --rebase --autostash
git push
gh release create v%V% FacturasIA.exe --title "FacturasIA %V%" --notes-file novedades.txt
echo.
echo Listo: las otras PCs ya pueden actualizar desde Configuracion ^> Actualizar.
pause

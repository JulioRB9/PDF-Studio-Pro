@echo off
chcp 65001 >nul
title PDF Studio Pro - Servidor Web

REM Ubicarse siempre en la carpeta donde está guardado este archivo .bat
cd /d "%~dp0"

REM Verificar que exista el entorno virtual
if not exist "venv\Scripts\python.exe" (
    echo [ERROR] No se encontro el entorno virtual "venv" en esta carpeta.
    echo Ejecuta primero los pasos de la Seccion 2 del README.md.
    pause
    exit /b 1
)

echo ==============================================================
echo   Iniciando PDF Studio Pro...
echo   No cierres esta ventana mientras estes usando el editor.
echo ==============================================================
echo.

REM Esperar 2 segundos y abrir el navegador automaticamente
start "" /b cmd /c "timeout /t 2 /nobreak >nul && start http://localhost:8001"

REM Iniciar el servidor Python usando el entorno virtual
venv\Scripts\python.exe pdf_editor_app.py

echo.
echo El servidor se ha detenido.
pause

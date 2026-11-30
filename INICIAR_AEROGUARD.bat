@echo off
setlocal
cd /d "%~dp0"
title AeroGuard - Inicio de demostracion
set PYTHONUTF8=1

if not exist ".venv\Scripts\python.exe" (
  echo ERROR: no existe .venv\Scripts\python.exe
  echo Crea el entorno con: py -3.12 -m venv .venv
  pause
  exit /b 1
)

echo Iniciando AeroGuard...
echo Backend:  http://127.0.0.1:8000
echo Frontend: http://127.0.0.1:3000
echo Proveedor IA por defecto: deterministic (sin costo, sin claves)
echo.

.\.venv\Scripts\python.exe scripts\expo_local.py
if errorlevel 1 (
  echo.
  echo No se pudo iniciar AeroGuard. Revisa tmp\expo\backend.log y tmp\expo\frontend.log
  pause
  exit /b 1
)

start "" "http://127.0.0.1:3000"
echo.
echo AeroGuard listo. Usuario demo: admin / Admin@12345
echo Para detenerlo, cierra las ventanas de Python o usa el Administrador de tareas.
pause

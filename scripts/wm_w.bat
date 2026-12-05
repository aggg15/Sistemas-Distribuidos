@echo off
rem Lanza WM_W (Weather Control Office) en esta ventana.
rem
rem   scripts\wm_w.bat IP_CENTRAL [PUERTO_API]
rem
rem   scripts\wm_w.bat 13.49.77.131        API_Central en http://13.49.77.131:8080
rem
rem Con Docker Desktop en marcha se ejecuta en un contenedor con la imagen del
rem proyecto (WM_IMAGEN la cambia), como pide la guía de corrección; si no, con
rem Python (solo usa la biblioteca estándar).
rem
rem Secretos (nunca en Git): variables OPENWEATHER_API_KEY y WM_W_TOKEN, o los
rem ficheros data\openweather.key y data\wm_w.token. Las ciudades se guardan en
rem data\localizaciones.json y se pueden editar con WM_W en marcha: la carpeta
rem data\ del PC se monta en el contenedor.
setlocal
if "%~1"=="" (
    echo Uso: scripts\wm_w.bat IP_CENTRAL [PUERTO_API]
    exit /b 1
)
set "PUERTO=%~2"
if "%PUERTO%"=="" set "PUERTO=8080"
if not defined WM_IMAGEN set "WM_IMAGEN=antoniogg03/practica-aws:latest"

cd /d "%~dp0.."
title WM_W
if not exist data mkdir data

docker info >nul 2>&1
if errorlevel 1 (
    echo Docker no disponible: se ejecuta con Python
    python WM_W\WM_W.py --api http://%~1:%PUERTO%
    exit /b
)
rem -e NOMBRE pasa la variable del PC solo si está definida (sin escribir su valor aquí).
docker run --rm -it --name wm-w -v "%CD%\data:/app/data" ^
    -e WM_W_TOKEN -e OPENWEATHER_API_KEY %WM_IMAGEN% ^
    python WM_W/WM_W.py --api http://%~1:%PUERTO%

@echo off
rem Lanza WM_W (Weather Control Office) en esta ventana con Python: solo usa
rem la biblioteca estandar, no necesita Docker ni Kafka.
rem
rem   scripts\wm_w.bat IP_CENTRAL [PUERTO_API]
rem
rem   scripts\wm_w.bat 13.49.77.131        API_Central en http://13.49.77.131:8080
rem
rem Secretos (nunca en Git): variables OPENWEATHER_API_KEY y WM_W_TOKEN, o los
rem ficheros data\openweather.key y data\wm_w.token. Las ciudades se guardan en
rem data\localizaciones.json y se pueden editar con WM_W en marcha.
setlocal
if "%~1"=="" (
    echo Uso: scripts\wm_w.bat IP_CENTRAL [PUERTO_API]
    exit /b 1
)
set "PUERTO=%~2"
if "%PUERTO%"=="" set "PUERTO=8080"

cd /d "%~dp0.."
title WM_W
python WM_W\WM_W.py --api http://%~1:%PUERTO%

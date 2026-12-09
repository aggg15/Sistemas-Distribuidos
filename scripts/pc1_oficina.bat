@echo off
rem PC de laboratorio 1: abre una ventana por cada operario (WM_FO) y otra para
rem WM_W (Weather Control Office).
rem
rem   scripts\pc1_oficina.bat IP_AWS [NUMERO_DE_OPERARIOS]
rem
rem   scripts\pc1_oficina.bat 13.49.77.131         FO1 y FO2
rem   scripts\pc1_oficina.bat 13.49.77.131 4       FO1 a FO4
rem
rem Los operarios deben estar dados de alta en CENTRAL (scripts\central.sh da
rem de alta FO1 a FO4). WM_W necesita su token y la API key de OpenWeather
rem (variables o ficheros en data\, ver docs\release2\LABORATORIO_R2.md).
rem Para cerrarlo todo: scripts\parar_local.bat
setlocal
if "%~1"=="" (
    echo Uso: scripts\pc1_oficina.bat IP_AWS [NUMERO_DE_OPERARIOS]
    exit /b 1
)
set "IP=%~1"
set "OPERARIOS=%~2"
if "%OPERARIOS%"=="" set "OPERARIOS=2"
cd /d "%~dp0.."

if not defined WM_W_TOKEN if not exist data\wm_w.token (
    echo AVISO: falta el token de WM_W ^(data\wm_w.token^): CENTRAL rechazara sus alertas.
)
if not defined OPENWEATHER_API_KEY if not exist data\openweather.key (
    echo AVISO: falta la API key de OpenWeather ^(data\openweather.key^): WM_W no consultara el clima.
)

for /l %%n in (1,1,%OPERARIOS%) do (
    start "WM FO%%n" cmd /k scripts\operario.bat %IP% FO%%n
)
start "WM_W" cmd /k scripts\wm_w.bat %IP%

echo.
echo Listo: %OPERARIOS% operario(s) y WM_W. Para cerrarlo todo: scripts\parar_local.bat

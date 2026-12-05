@echo off
rem PC de laboratorio 2: abre una ventana por cada Monitor y cada Engine de las
rem estaciones del fichero (una por línea: ID;Ubicación).
rem
rem   scripts\pc2_estaciones.bat IP_AWS [FICHERO]
rem
rem   scripts\pc2_estaciones.bat 13.49.77.131
rem   scripts\pc2_estaciones.bat 13.49.77.131 mis_estaciones.txt
rem
rem Por defecto, las cuatro estaciones del caso base (scripts\estaciones_caso_base.txt),
rem las mismas que da de alta scripts\central.sh. Los Engines usan los puertos
rem 9100, 9101... en el mismo orden. Cada Monitor se da de alta en WM_Registry
rem desde su menú (opción 1) la primera vez.
rem Para cerrarlo todo: scripts\parar_local.bat
setlocal EnableDelayedExpansion
if "%~1"=="" (
    echo Uso: scripts\pc2_estaciones.bat IP_AWS [FICHERO]
    exit /b 1
)
set "IP=%~1"
set "FICHERO=%~f2"
cd /d "%~dp0.."
if "%~2"=="" set "FICHERO=%CD%\scripts\estaciones_caso_base.txt"
if not exist "%FICHERO%" (
    echo No existe el fichero de estaciones: %FICHERO%
    exit /b 1
)
if not exist certs\ca.pem (
    echo Falta certs\ca.pem: copiala desde la instancia de AWS ^(docs\release2\LABORATORIO_R2.md^)
    exit /b 1
)

rem Comprobación previa de la parte cloud (si hay Python).
python --version >nul 2>&1
if not errorlevel 1 (
    python scripts\comprobar_aws.py %IP%
    if errorlevel 1 (
        echo.
        echo Algun servicio de AWS no responde: revisalo antes de seguir ^(Ctrl+C para cancelar^).
        pause
    )
)

set /a PUERTO=9100
for /f "usebackq tokens=1,* delims=;" %%a in ("%FICHERO%") do (
    if not "%%a"=="" (
        echo %%a ^| %%b ^| Engine en el puerto !PUERTO!
        start "WM %%a Monitor" cmd /k scripts\monitor.bat %IP% %%a "%%b" !PUERTO!
        rem El Engine se conecta a su Monitor: se le da un momento para abrir su puerto.
        timeout /t 2 /nobreak >nul
        start "WM Engine !PUERTO!" cmd /k scripts\engine.bat %IP% !PUERTO!
        set /a PUERTO+=1
    )
)

echo.
echo Listo. En cada ventana de Monitor: opcion 1 para darse de alta en WM_Registry
echo ^(solo la primera vez^). Para cerrarlo todo: scripts\parar_local.bat

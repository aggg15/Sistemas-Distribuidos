@echo off
rem Cierra las ventanas que abrieron scripts\probar_local.bat,
rem scripts\probar_aws.bat, scripts\pc1_oficina.bat o scripts\pc2_estaciones.bat
rem y los programas que corren dentro de ellas.
rem
rem   scripts\parar_local.bat           todo menos Kafka
rem   scripts\parar_local.bat kafka     también Kafka

rem Por prefijo del título: "WM WS-" cubre cualquier estación (Monitor y Engine
rem de probar_*.bat), "WM Engine" las de engine.bat ("WM Engine 9100"...), "WM FO"
rem cualquier operario y "WM_W" la oficina meteorológica.
for %%v in ("WM Central" "WM WS-" "WM Engine" "WM FO" "WM_W") do (
    taskkill /fi "WINDOWTITLE eq %%~v*" /t /f >nul 2>&1
)

rem Cerrar la ventana no siempre para su contenedor: se paran los que lanzaron
rem monitor.bat, engine.bat y operario.bat (todos se llaman wm-...).
for /f %%c in ('docker ps -q --filter "name=wm-" 2^>nul') do docker rm -f %%c >nul 2>&1

if /i "%~1"=="kafka" (
    rem Se para de forma ordenada; en WSL 1 matarlo de golpe estropea sus datos.
    wsl.exe -e bash -lc "~/kafka_2.13-3.9.1/bin/kafka-server-stop.sh" >nul 2>&1
    timeout /t 5 /nobreak >nul
    taskkill /fi "WINDOWTITLE eq WM Kafka*" /t /f >nul 2>&1
)

echo Ventanas de prueba cerradas.

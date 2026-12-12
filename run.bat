@echo off
rem
rem vless-mgr - Docker launcher (Windows)
rem
rem   run.bat                 start the stack (build if needed) and print URLs
rem   run.bat once            run a single collection cycle and exit
rem   run.bat logs            follow collector logs
rem   run.bat status          show container status
rem   run.bat restart         rebuild + recreate the stack
rem   run.bat down            stop and remove the stack
rem   run.bat marzban-admin   create the Marzban admin user (first run only)
rem   run.bat help            this help
rem
setlocal enabledelayedexpansion
cd /d "%~dp0"

set "COMMAND=%~1"
if "%COMMAND%"=="" (set "COMMAND=up") else (shift)

rem Collect remaining arguments (compose passthrough: run.bat logs -f marzban)
set "REST="
:collect
if "%~1"=="" goto collected
set "REST=%REST% %1"
shift
goto collect
:collected

rem --- docker compose detection ---------------------------------------
set "DC="
docker compose version >nul 2>&1
if not errorlevel 1 set "DC=docker compose"
if "%DC%"=="" (
    where docker-compose >nul 2>&1
    if not errorlevel 1 set "DC=docker-compose"
)
if "%DC%"=="" (
    echo Error: Docker Compose v2 is required ^("docker compose"^). 1>&2
    exit /b 1
)

rem --- commands --------------------------------------------------------
if /i "%COMMAND%"=="help" goto usage
if /i "%COMMAND%"=="-h" goto usage
if /i "%COMMAND%"=="--help" goto usage

docker info >nul 2>&1
if errorlevel 1 (
    echo Error: the Docker daemon is not running. 1>&2
    exit /b 1
)

if /i "%COMMAND%"=="up"       goto up
if /i "%COMMAND%"=="start"    goto up
if /i "%COMMAND%"=="restart"  goto restart
if /i "%COMMAND%"=="rebuild"  goto restart
if /i "%COMMAND%"=="once"     goto once
if /i "%COMMAND%"=="logs"     goto logs
if /i "%COMMAND%"=="status"   goto status
if /i "%COMMAND%"=="ps"       goto status
if /i "%COMMAND%"=="down"     goto down
if /i "%COMMAND%"=="stop"     goto down
if /i "%COMMAND%"=="pull"     goto pull
if /i "%COMMAND%"=="marzban-admin" goto marzban_admin

echo Unknown command: %COMMAND% 1>&2
echo. 1>&2
goto usage

:up
call :bootstrap
%DC% up -d --build %REST%
if errorlevel 1 exit /b 1
call :print_urls
exit /b 0

:restart
call :bootstrap
%DC% up -d --build --force-recreate %REST%
if errorlevel 1 exit /b 1
call :print_urls
exit /b 0

:once
call :bootstrap
%DC% run --rm vless-mgr --once %REST%
exit /b %ERRORLEVEL%

:logs
%DC% logs -f --tail=100 %REST%
exit /b %ERRORLEVEL%

:status
%DC% ps
exit /b %ERRORLEVEL%

:down
%DC% down %REST%
exit /b %ERRORLEVEL%

:pull
%DC% pull %REST%
exit /b %ERRORLEVEL%

:marzban_admin
%DC% exec marzban sh -c "printf \"\n\n\" | python /code/marzban-cli.py admin create -u admin --sudo"
if errorlevel 1 exit /b 1
echo Marzban admin created ^(password: see MARZBAN_PASSWORD in .env^).
exit /b 0

rem --- helpers ---------------------------------------------------------
:bootstrap
if not exist ".env" if exist ".env.example" (
    copy /Y ".env.example" ".env" >nul
    echo Created .env from .env.example
)
if not exist "data" mkdir "data"
exit /b 0

:print_urls
set "SUB_PORT=8080"
set "PANEL_PORT=8000"
for /f "usebackq tokens=1,* delims==" %%A in (".env") do (
    if /i "%%A"=="SUB_PORT" set "SUB_PORT=%%B"
    if /i "%%A"=="MARZBAN_PANEL_PORT" set "PANEL_PORT=%%B"
)
set "SUB_PORT=%SUB_PORT:"=%"
set "PANEL_PORT=%PANEL_PORT:"=%"
echo.
echo vless-mgr is starting. Give the collector a minute for the first cycle.
echo.
echo   Web panel:
echo     http://localhost:%SUB_PORT%/
echo.
echo   Subscriptions:
echo     http://localhost:%SUB_PORT%/sub       sing-box JSON (url-test balancer)
echo     http://localhost:%SUB_PORT%/sub.txt   plain text, all alive configs
echo     http://localhost:%SUB_PORT%/best      plain text, fastest configs
echo.
echo   Marzban panel:
echo     http://localhost:%PANEL_PORT%
echo     (first run only: run.bat marzban-admin)
echo.
echo   Logs:   run.bat logs
echo   Stop:   run.bat down
echo.
exit /b 0

:usage
findstr /b "rem " "%~f0"
exit /b 0

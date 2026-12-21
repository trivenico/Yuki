@echo off
setlocal
rem Database-aware, verified backup of Yuki's local data.
rem Usage: scripts\daily_backup.bat [source_dir] [backup_dir]
set "SCRIPT_DIR=%~dp0"
for %%I in ("%SCRIPT_DIR%..") do set "REPO_ROOT=%%~fI"
if "%~1"=="" (
  if not "%YUKI_HOME%"=="" (set "SOURCE_DIR=%YUKI_HOME%") else (set "SOURCE_DIR=%REPO_ROOT%\YukiData")
) else (
  set "SOURCE_DIR=%~1"
)
if "%~2"=="" (
  if not "%YUKI_BACKUP_DIR%"=="" (set "BACKUP_DIR=%YUKI_BACKUP_DIR%") else (set "BACKUP_DIR=%REPO_ROOT%\BACKUP\YukiData")
) else (
  set "BACKUP_DIR=%~2"
)
if "%YUKI_BACKUP_RETENTION_DAYS%"=="" (set "RETENTION_DAYS=14") else (set "RETENTION_DAYS=%YUKI_BACKUP_RETENTION_DAYS%")
if "%PYTHON%"=="" (set "PYTHON_BIN=python") else (set "PYTHON_BIN=%PYTHON%")
"%PYTHON_BIN%" "%SCRIPT_DIR%backup_yuki.py" "%SOURCE_DIR%" "%BACKUP_DIR%" --retention-days "%RETENTION_DAYS%"
if errorlevel 1 exit /b 1
endlocal

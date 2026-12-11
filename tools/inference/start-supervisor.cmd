@echo off
rem Starts the local inference supervisor (chat/embeddings/reranker) detached from any console.
setlocal
set LOG_DIR=%LOCALAPPDATA%\ViipuriArch
if not exist "%LOG_DIR%" mkdir "%LOG_DIR%"
powershell.exe -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File "%~dp0inference-supervisor.ps1" >> "%LOG_DIR%\inference.log" 2>&1

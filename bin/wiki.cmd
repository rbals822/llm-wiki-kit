@echo off
rem Role: PowerShell and cmd entry for the wiki command. Git Bash uses the file without an extension.
setlocal
set "PYTHONUTF8=1"
set "PYTHONDONTWRITEBYTECODE=1"
set "WIKI_PY="
for %%P in (python python3 py) do if not defined WIKI_PY (%%P -c "" >nul 2>nul && set "WIKI_PY=%%P")
if not defined WIKI_PY echo LLM Wiki: Python 3.9+ not found. Install it from python.org and add it to PATH. 1>&2& exit /b 1
%WIKI_PY% "%~dp0..\scripts\wiki_cli.py" %*
exit /b %ERRORLEVEL%

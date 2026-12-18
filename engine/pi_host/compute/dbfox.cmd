@echo off
if not defined DBFOX_PYTHON goto bootstrap
"%DBFOX_PYTHON%" -I "%~dp0dbfox.py" %*
exit /b
:bootstrap
uv run --no-project --no-config --python 3.12 python -I "%~dp0dbfox.py" %*

@echo off
rem Builds dist\pom2_worklist.exe from pom2_worklist.py and puts a copy of config.toml beside it.
rem Run it from the AssayDev folder, after a one-time setup:
rem     python -m venv .venv
rem     .venv\Scripts\python -m pip install pyinstaller
rem Note: this overwrites dist\config.toml with the project's config.toml.

cd /d "%~dp0"
rem Remove PyInstaller's old work folder first; its own --clean sometimes fails with "Access is denied".
if exist build\pom2_worklist rmdir /s /q build\pom2_worklist
.venv\Scripts\pyinstaller --onefile --name pom2_worklist --distpath dist --workpath build --specpath build --clean --noconfirm pom2_worklist.py
if errorlevel 1 exit /b 1
copy /y config.toml dist\config.toml >nul
echo Built dist\pom2_worklist.exe with dist\config.toml beside it.

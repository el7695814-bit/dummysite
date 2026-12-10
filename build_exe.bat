@echo off
rem Builds one standalone DummySite.exe. Run once on any Windows PC that has Python 3.12+.
rem The result runs on the weak PC with NO Python installed.
chcp 65001 >nul
python -m pip install --upgrade pyinstaller cryptography
python -m unittest discover -s tests -t . -p "test_*.py"
if errorlevel 1 (
  echo Tests failed. The EXE was not built.
  exit /b 1
)
python -m PyInstaller --onedir --noconsole --name DummySite DummySite.pyw
echo.
echo Done. Copy the whole folder dist\DummySite to the weak PC and run DummySite.exe inside it.

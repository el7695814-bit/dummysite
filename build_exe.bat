@echo off
rem Builds the DummySite folder (DummySite.exe plus its libraries). Run on a Windows PC with Python 3.12+.
rem The result runs on a PC with NO Python installed.
chcp 65001 >nul
setlocal

echo [1/4] Installing build dependencies from requirements-build.txt ...
python -m pip install --upgrade -r requirements-build.txt
if errorlevel 1 goto failed

echo [2/4] Running every test module ...
python -m unittest discover -s tests -t . -p "test_*.py"
if errorlevel 1 goto failed

echo [3/4] Building the program folder with PyInstaller (--onedir) ...
python -m PyInstaller --onedir --noconsole --noconfirm --name DummySite DummySite.pyw
if errorlevel 1 goto failed

echo [4/4] Checking the result ...
if not exist "dist\DummySite\DummySite.exe" (
  echo ERROR: dist\DummySite\DummySite.exe was not created.
  goto failed
)
echo.
echo Done. Copy the whole folder dist\DummySite to the target PC and run DummySite.exe inside it.
exit /b 0

:failed
echo.
echo BUILD FAILED. Nothing was copied. Read the first error above.
exit /b 1

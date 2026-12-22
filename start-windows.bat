@echo off
rem Double-click to start PhotoStory on Windows. The first run sets things up (a minute or two).
cd /d "%~dp0"
if exist .venv\Scripts\python.exe goto packages
py -3 -m venv .venv
if errorlevel 1 (
  echo Python 3 is needed: install it from https://www.python.org/downloads/
  pause
  exit /b 1
)

:packages
rem .venv\installed.txt is a copy of the list that was last installed in full. If it's missing (setup was cut
rem short) or different (PhotoStory was updated), install again.
fc requirements.txt .venv\installed.txt >nul 2>nul
if not errorlevel 1 goto start
echo Installing what PhotoStory needs...
.venv\Scripts\python -m pip install --upgrade pip >nul
.venv\Scripts\python -m pip install -r requirements.txt
if errorlevel 1 goto failed
copy /y requirements.txt .venv\installed.txt >nul
goto start

:failed
rem An update that couldn't be downloaded needn't stop a copy that already works.
.venv\Scripts\python -c "import PIL, pillow_heif, reportlab, numpy, cv2" >nul 2>nul
if not errorlevel 1 goto start
echo Setup failed, see above. Check your internet connection, then start PhotoStory again.
pause
exit /b 1

:start
.venv\Scripts\python -m photostory
pause

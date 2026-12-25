@echo off
chcp 65001 >nul
rem Transcribe TODAS las reuniones guardadas sin transcribir (con Parakeet si no se eligio motor) y se cierra.
powershell -NoProfile -ExecutionPolicy Bypass -Command "$d = Join-Path '%~dp0' 'grabaciones'; $n = 0; Get-ChildItem -LiteralPath $d -Filter '*.meta.pendiente.json' -ErrorAction SilentlyContinue | ForEach-Object { $nuevo = $_.Name -replace '\.meta\.pendiente\.json$', '.meta.json'; if (Test-Path -LiteralPath (Join-Path $d $nuevo)) { Write-Host ('Ya existe ' + $nuevo + ', no se toca ' + $_.Name) } else { Rename-Item -LiteralPath $_.FullName -NewName $nuevo; $n++ } }; Write-Host ('Reuniones puestas en cola para transcribir: ' + $n)"
start "" "C:\whisperx\venv\Scripts\pythonw.exe" "%~dp0transcribir_vigilante.py" --una-vez
echo Transcribiendo en segundo plano. Windows avisa al terminar cada una.
if /i not "%~1"=="/q" pause

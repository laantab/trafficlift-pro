@echo off
setlocal
powershell.exe -NoProfile -Command "$ErrorActionPreference='Stop'; $desktop=[Environment]::GetFolderPath('DesktopDirectory'); $path=Join-Path $desktop 'TrafficLift Pro.url'; $shell=New-Object -ComObject WScript.Shell; $shortcut=$shell.CreateShortcut($path); $shortcut.TargetPath='https://trafficlift-pro.onrender.com/'; $shortcut.Save(); if (!(Test-Path -LiteralPath $path)) {throw 'Shortcut was not created'}; Write-Host ('Created: '+$path)"
if errorlevel 1 echo Windows could not create the shortcut. See the error above.
pause

$ErrorActionPreference = "Stop"

$ProjectRoot = Split-Path -Parent $PSScriptRoot
$PythonW = Join-Path $ProjectRoot ".venv\Scripts\pythonw.exe"
$EntryScript = Join-Path $ProjectRoot "desktop_app.py"
$DesktopDir = [Environment]::GetFolderPath("Desktop")
$ShortcutPath = Join-Path $DesktopDir "MCU智能诊断终端.lnk"

if (-not (Test-Path $PythonW)) {
    throw "未找到 $PythonW，请先确认虚拟环境已安装。"
}

$WshShell = New-Object -ComObject WScript.Shell
$Shortcut = $WshShell.CreateShortcut($ShortcutPath)
$Shortcut.TargetPath = $PythonW
$Shortcut.Arguments = "`"$EntryScript`""
$Shortcut.WorkingDirectory = $ProjectRoot
$Shortcut.Description = "MCU Log & Manual RAG Terminal (DeepSeek)"
$IconPath = Join-Path $ProjectRoot "app\static\app_icon.ico"
$Shortcut.IconLocation = if (Test-Path $IconPath) { "$IconPath,0" } else { "$env:SystemRoot\System32\shell32.dll,21" }
$Shortcut.Save()

Write-Host "桌面快捷方式已创建: $ShortcutPath" -ForegroundColor Green

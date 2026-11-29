# Registra (ou atualiza) a tarefa "PriceMonitor" no Agendador de Tarefas do Windows:
# sobe o app oculto ao fazer logon, reinicia se cair e cria o atalho na área de trabalho.
# Uso, na pasta do projeto:  powershell -ExecutionPolicy Bypass -File scripts\install_startup.ps1

$ErrorActionPreference = "Stop"

$Root = Split-Path -Parent $PSScriptRoot
$Pythonw = Join-Path $Root ".venv\Scripts\pythonw.exe"
$TaskName = "PriceMonitor"
$User = "$env:USERDOMAIN\$env:USERNAME"

if (-not (Test-Path $Pythonw)) {
    throw "Ambiente Python não encontrado em .venv. Rode 'uv sync' na pasta do projeto antes."
}
if (-not (Test-Path (Join-Path $Root ".env"))) {
    Write-Warning "Sem .env: o app vai usar os valores padrão (SerpApi e Mercado Livre desligados)."
}

# pythonw = sem janela de console; WorkingDirectory faz o app achar o .env e a pasta data\
$action = New-ScheduledTaskAction -Execute $Pythonw -Argument "-m app" -WorkingDirectory $Root
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $User
$settings = New-ScheduledTaskSettingsSet `
    -Hidden `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -StartWhenAvailable `
    -MultipleInstances IgnoreNew `
    -RestartCount 3 `
    -RestartInterval (New-TimeSpan -Minutes 1) `
    -ExecutionTimeLimit ([TimeSpan]::Zero)  # o padrão (72h) mataria o app
$principal = New-ScheduledTaskPrincipal -UserId $User -LogonType Interactive -RunLevel Limited

Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger `
    -Settings $settings -Principal $principal -Force `
    -Description "Price Monitor: monitor de preços local em http://127.0.0.1:8765" | Out-Null

$Shortcut = Join-Path ([Environment]::GetFolderPath("Desktop")) "Abrir Price Monitor.url"
Set-Content -Path $Shortcut -Encoding ASCII -Value "[InternetShortcut]`r`nURL=http://127.0.0.1:8765/"

Start-ScheduledTask -TaskName $TaskName
Write-Host "Tarefa '$TaskName' registrada e iniciada. Abra http://127.0.0.1:8765"
Write-Host "Logs: $Root\data\logs\app.log"

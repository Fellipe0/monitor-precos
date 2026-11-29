# Remove os atalhos do Price Monitor (e a tarefa de logon de versões anteriores, se existir).
# Não apaga data\ (banco e logs).
# Uso:  powershell -ExecutionPolicy Bypass -File scripts\uninstall.ps1

if (Get-ScheduledTask -TaskName "PriceMonitor" -ErrorAction SilentlyContinue) {
    Stop-ScheduledTask -TaskName "PriceMonitor"
    Unregister-ScheduledTask -TaskName "PriceMonitor" -Confirm:$false
    Write-Host "Tarefa 'PriceMonitor' removida."
}

$Desktop = [Environment]::GetFolderPath("Desktop")
$Shortcuts = @(
    (Join-Path ([Environment]::GetFolderPath("Programs")) "Price Monitor.lnk"),
    (Join-Path $Desktop "Price Monitor.lnk"),
    (Join-Path $Desktop "Abrir Price Monitor.url")
)
foreach ($Shortcut in $Shortcuts) {
    if (Test-Path $Shortcut) { Remove-Item $Shortcut }
}
Write-Host "Atalhos removidos."

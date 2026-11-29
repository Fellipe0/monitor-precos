# Remove a tarefa "PriceMonitor" e o atalho da área de trabalho. Não apaga data\ (banco e logs).
# Uso:  powershell -ExecutionPolicy Bypass -File scripts\uninstall_startup.ps1

$TaskName = "PriceMonitor"

if (Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue) {
    Stop-ScheduledTask -TaskName $TaskName
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
    Write-Host "Tarefa '$TaskName' removida."
} else {
    Write-Host "Tarefa '$TaskName' não estava registrada."
}

$Shortcut = Join-Path ([Environment]::GetFolderPath("Desktop")) "Abrir Price Monitor.url"
if (Test-Path $Shortcut) { Remove-Item $Shortcut }

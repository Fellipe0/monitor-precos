# Instala o atalho "Price Monitor" (abre o app em janela própria) no menu Iniciar e na área de
# trabalho. O monitor roda só com o app aberto: não há tarefa de inicialização.
# Uso, na pasta do projeto:  powershell -ExecutionPolicy Bypass -File scripts\install.ps1

$ErrorActionPreference = "Stop"

$Root = Split-Path -Parent $PSScriptRoot
$Pythonw = Join-Path $Root ".venv\Scripts\pythonw.exe"
$Desktop = [Environment]::GetFolderPath("Desktop")

if (-not (Test-Path $Pythonw)) {
    throw "Ambiente Python não encontrado em .venv. Rode 'uv sync' na pasta do projeto antes."
}
if (-not (Test-Path (Join-Path $Root ".env"))) {
    Write-Warning "Sem .env: o app vai usar os valores padrão (SerpApi e Mercado Livre desligados)."
}

# Versões anteriores rodavam o monitor sempre, por uma tarefa ao fazer logon.
if (Get-ScheduledTask -TaskName "PriceMonitor" -ErrorAction SilentlyContinue) {
    Stop-ScheduledTask -TaskName "PriceMonitor"
    Unregister-ScheduledTask -TaskName "PriceMonitor" -Confirm:$false
    Write-Host "Tarefa de inicialização antiga removida."
}
$OldShortcut = Join-Path $Desktop "Abrir Price Monitor.url"
if (Test-Path $OldShortcut) { Remove-Item $OldShortcut }

$Shell = New-Object -ComObject WScript.Shell
foreach ($Folder in [Environment]::GetFolderPath("Programs"), $Desktop) {
    $Link = $Shell.CreateShortcut((Join-Path $Folder "Price Monitor.lnk"))
    $Link.TargetPath = $Pythonw
    $Link.Arguments = "-m app.desktop"
    $Link.WorkingDirectory = $Root
    $Link.IconLocation = "$Root\app\web\static\icon.ico,0"
    $Link.Description = "Monitor de preços"
    $Link.Save()
}

Write-Host "Pronto. Abra o 'Price Monitor' pelo menu Iniciar ou pela área de trabalho."
Write-Host "Os preços são verificados enquanto o app estiver aberto. Logs: $Root\data\logs\app.log"

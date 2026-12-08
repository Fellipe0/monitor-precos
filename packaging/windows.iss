; Instalador do Windows (Inno Setup 6), a partir da pasta do PyInstaller:
;   iscc /DAppVersion=0.1.0 packaging\windows.iss
; Instala para o usuário, sem pedir administrador. Desinstalar mantém os dados
; (%LOCALAPPDATA%\PriceMonitor: banco, logs, .env e o Chromium baixado).

#ifndef AppVersion
  #error Passe a versão: iscc /DAppVersion=0.1.0 packaging\windows.iss
#endif

[Setup]
AppId={{053D63FC-111A-4B83-8E83-C6115ED210A8}
AppName=Price Monitor
AppVersion={#AppVersion}
AppPublisher=Price Monitor
AppPublisherURL=https://github.com/Fellipe0/monitor-precos
DefaultDirName={autopf}\Price Monitor
DefaultGroupName=Price Monitor
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir=..\dist
OutputBaseFilename=PriceMonitor-{#AppVersion}-setup
SetupIconFile=..\app\web\static\icon.ico
UninstallDisplayIcon={app}\PriceMonitor.exe
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
; Atualização pelo app (app/services/updater.py): o próprio app reabre no fim (/RELAUNCH=1), e o
; Windows não precisa reabrir o que fechou.
RestartApplications=no

[Languages]
Name: "brazilianportuguese"; MessagesFile: "compiler:Languages\BrazilianPortuguese.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"

[InstallDelete]
; Atualização: arquivos da versão anterior que a nova não traz mais não ficam para trás.
Type: filesandordirs; Name: "{app}\_internal"

[Files]
Source: "..\dist\PriceMonitor\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\Price Monitor"; Filename: "{app}\PriceMonitor.exe"
Name: "{autodesktop}\Price Monitor"; Filename: "{app}\PriceMonitor.exe"; Tasks: desktopicon
; Sem janela, para o PC que fica ligado servindo os outros: mostra o código e o QR code num terminal.
Name: "{autoprograms}\Price Monitor (servidor)"; Filename: "{app}\PriceMonitor.exe"; Parameters: "--servidor"

[Run]
Filename: "{app}\PriceMonitor.exe"; Description: "{cm:LaunchProgram,Price Monitor}"; Flags: nowait postinstall skipifsilent
; "Atualizar agora" no app roda este instalador em modo silencioso com /RELAUNCH=1: abre a versão
; nova quando termina. Instalação e dados continuam nas mesmas pastas.
Filename: "{app}\PriceMonitor.exe"; Flags: nowait; Check: Relaunch

[Code]
function Relaunch: Boolean;
begin
  Result := WizardSilent and (ExpandConstant('{param:relaunch|0}') = '1');
end;

; =====================================================================
;  A.Idio Book - instalador (Inno Setup 6). MARCO 9.
;  Compile pelo scripts\build.ps1, que roda o PyInstaller antes.
; =====================================================================
;
;  DUAS REGRAS QUE NAO PODEM SER "SIMPLIFICADAS" DEPOIS. As duas vem de
;  decisao dele em 2026-09-27 ("centralizar tudo do app na pasta de
;  instalacao, nao usar nada do appdata"):
;
;  1. NAO INSTALAR EM C:\Program Files. Os dados do app moram em
;     {app}\dados, e sob UAC nao se escreve la — o app cairia na rede de
;     seguranca (%LOCALAPPDATA%) no primeiro boot e a decisao dele nao
;     valeria nada na pratica. Dai PrivilegesRequired=lowest + DefaultDirName
;     em {localappdata}\Programs. De quebra, instalar deixa de pedir UAC,
;     que e um passo a menos pra quem nao e tecnico.
;
;  2. O DESINSTALADOR NAO PODE APAGAR {app} INTEIRO. Com os dados la
;     dentro, isso levaria junto o catalogo, as pronuncias, o progresso de
;     leitura e — o que nao volta — os MP3 que ele mandou GUARDAR. Por isso
;     aqui NAO existe um [UninstallDelete] com Type: filesandordirs em
;     {app}: o Inno remove so o que ele mesmo instalou, e {app}\dados fica.
;     Se alguem acrescentar essa linha "pra limpar direito", esta apagando
;     arquivo do usuario.

#define Nome        "A.Idio Book"
; A versao vem do build.ps1 por /DVersao, lida de aidiobook/__init__.py — que e
; a FONTE UNICA dela. O default abaixo e so pra quem compilar o .iss na mao;
; ha teste prendendo que ele concorda com o __version__.
#ifndef Versao
  #define Versao    "1.5.3"
#endif
#define Autor       "Projeto pessoal"
#define ExeJanela   "A.Idio Book.exe"
#define Dist        "..\build\dist\A.Idio Book"

[Setup]
; AppId fixo: e o que faz a proxima versao ATUALIZAR em vez de instalar do
; lado. Nao mude nunca.
AppId={{7C4E1E8A-7B3D-4F1A-9E2C-A1D05B4F8E31}
AppName={#Nome}
AppVersion={#Versao}
AppPublisher={#Autor}
DefaultDirName={localappdata}\Programs\{#Nome}
DefaultGroupName={#Nome}
; A pagina de pasta FICA VISIVEL de proposito: agora que o cache de audio
; mora junto do programa, a escolha do diretorio e a escolha do DISCO. Um
; livro de 10 h ocupa ~1,7 GB e o teto padrao e 8 GB.
DisableDirPage=no
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir=..\build
OutputBaseFilename=A.Idio Book Setup {#Versao}
; ~1,2 GB de .onnx comprime pouco (o instalador sai em ~1,01 GB) e leva ~5 min.
; `ISCC /DRapido` troca por lzma2/fast pra iterar no .iss sem esperar isso —
; e teste, nunca a entrega. (Cuidado: `/O` do ISCC e diretorio de SAIDA, nao
; override de opcao; tentar `/Ocompression=...` cria uma pasta com esse nome.)
#ifdef Rapido
Compression=lzma2/fast
#else
Compression=lzma2
#endif
SolidCompression=yes
WizardStyle=modern
; ~1,2 GB de modelo de voz: avisar antes e melhor do que falhar no meio.
ExtraDiskSpaceRequired=0
UninstallDisplayName={#Nome}
UninstallDisplayIcon={app}\{#ExeJanela}
; Fecha o app se ele estiver aberto ao atualizar, em vez de pedir reboot.
CloseApplications=yes
RestartApplications=no

[Languages]
Name: "brazilianportuguese"; MessagesFile: "compiler:Languages\BrazilianPortuguese.isl"

[Tasks]
Name: "desktopicon"; Description: "Criar um atalho na área de trabalho"; GroupDescription: "Atalhos:"

[Files]
Source: "{#Dist}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
; O manual dele, em portugues e sem jargao. Fica na pasta do programa porque
; e la que ele vai procurar quando algo der errado — nao num site.
Source: "..\LEIA-ME.txt"; DestDir: "{app}"; Flags: ignoreversion
; Os textos de licenca dos componentes copyleft (GPL-3 e AGPL-3). Entregar o
; binario a ele E distribuicao, e copyleft obriga a acompanhar a licenca e a
; oferta de fonte — o `CLAUDE.md` dizia "sem distribuicao" e estava errado.
Source: "..\licencas\*"; DestDir: "{app}\licencas"; Flags: ignoreversion recursesubdirs

[InstallDelete]
; UM arquivo, pelo nome. NAO use `Type: filesandordirs` com `{app}` aqui — ver
; a regra 2 no topo: isso levaria {app}\dados junto.
;
; O `versao.txt` era o carimbo que o PATCH conferia. O patch saiu em 2026-10-30
; (atualizar agora e rodar este instalador por cima), e o carimbo que a 1.2.0
; deixou ficaria dizendo "1.2.0" para sempre numa pasta 1.3.0.
Type: files; Name: "{app}\versao.txt"

[Icons]
Name: "{group}\{#Nome}"; Filename: "{app}\{#ExeJanela}"
Name: "{group}\Como usar o {#Nome}"; Filename: "{app}\LEIA-ME.txt"
Name: "{group}\Licencas"; Filename: "{app}\licencas\LEIA-ME.txt"
Name: "{group}\Desinstalar o {#Nome}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{#Nome}"; Filename: "{app}\{#ExeJanela}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#ExeJanela}"; Description: "Abrir o {#Nome} agora"; Flags: nowait postinstall skipifsilent

[Code]
{ O pywebview usa o WebView2, que ja vem no Windows 11. Se faltar, o app NAO
  quebra — ele cai no navegador padrao (ver ui/janela.py). Entao aqui e aviso,
  nunca bloqueio: impedir a instalacao por causa de um fallback que funciona
  seria trocar um incomodo por um app que nao instala. }
function WebView2Instalado(): Boolean;
var
  Versao: String;
begin
  Result :=
    RegQueryStringValue(HKLM, 'SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}', 'pv', Versao) or
    RegQueryStringValue(HKCU, 'SOFTWARE\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}', 'pv', Versao);
end;

{ Pasta fora do perfil do usuario (ex.: D:\A.Idio Book) costuma herdar do
  disco a permissao "Usuarios autenticados: modificar". Os dados moram na
  pasta dados do programa, e ai OUTRA conta do Windows deste PC poderia ler ou mexer no
  progresso, nos MP3 e na lista de celulares conectados — e se cadastrar como
  um celular (auditoria de 2026-12-05). Dentro do perfil (o padrao,
  LOCALAPPDATA\Programs) so a conta dele entra. Aviso e nao bloqueio: quem e
  o unico usuario do PC escolhe outro disco sem problema nenhum. }
function DentroDoPerfil(Pasta: String): Boolean;
var
  Perfil: String;
begin
  Perfil := GetEnv('USERPROFILE');
  Result := (Perfil <> '') and
    (Pos(Lowercase(AddBackslash(Perfil)), Lowercase(AddBackslash(Pasta))) = 1);
end;

function NextButtonClick(CurPageID: Integer): Boolean;
begin
  Result := True;
  if (CurPageID = wpSelectDir) and (not DentroDoPerfil(WizardDirValue())) then
    Result := SuppressibleMsgBox(
      'Esta pasta fica fora da sua pasta de usuário do Windows.' + #13#13 +
      'Se outras pessoas usam este computador com contas próprias, elas podem ' +
      'conseguir ver ou alterar os dados do {#Nome}: progresso de leitura, MP3 ' +
      'guardados e celulares conectados.' + #13#13 +
      'Se só você usa este computador, pode continuar sem problema.' + #13#13 +
      'Instalar nesta pasta mesmo assim?',
      mbConfirmation, MB_YESNO, IDYES) = IDYES;
end;

procedure CurStepChanged(CurStep: TSetupStep);
begin
  if (CurStep = ssPostInstall) and (not WebView2Instalado()) then
    MsgBox('Não encontrei o WebView2 neste computador.' + #13#13 +
           'O programa vai funcionar mesmo assim: ele abre no seu navegador ' +
           'em vez de abrir em janela própria. Para ter a janela própria, ' +
           'instale o "Microsoft Edge WebView2 Runtime".',
           mbInformation, MB_OK);
end;

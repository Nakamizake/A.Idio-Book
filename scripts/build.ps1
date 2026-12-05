# =====================================================================
#  A.Idio Book - gera o executavel e o instalador. MARCO 9.
# =====================================================================
#  Rode:   scripts\build.ps1            (tudo)
#          scripts\build.ps1 -SoExe     (so o PyInstaller, pra iterar)
#          scripts\build.ps1 -Rapido    (compressao fraca; teste, nao entrega)
#
#  Saida:  build\dist\A.Idio Book\      one-dir, ~1,2 GB
#          build\A.Idio Book Setup *.exe
#
#  ATENCAO: este arquivo e UTF-8 **COM BOM**, e tem que continuar sendo.
#  O Windows PowerShell 5.1 le .ps1 sem BOM na codepage ANSI, e ai o travessao
#  de um comentario ou de uma mensagem vira `â€”` — cujo 0x94 e uma ASPA
#  tipografica, que FECHA a string e quebra o parser. Nao e erro de execucao:
#  o script nao chega a rodar uma linha. Foi o que aconteceu com a verificacao
#  de precondicao abaixo (nasceu quebrada e so rodou em 2026-10-02) e,
#  provavelmente, com o `get_ocr.ps1` que ele tentou rodar e "nao funcionou".
#  `tests/test_empacotamento.py` prende a regra.
#
#  O CRITERIO do M9 nao e "compilou": e instalar num usuario Windows LIMPO,
#  SEM Python, e o programa abrir e FALAR. Este stack tem defeito que so
#  aparece no exe (ver o docstring do .spec) e defeito que so aparece sem
#  console (ver main.py) — os dois ja morderam aqui.
# =====================================================================
param(
    [switch] $SoExe,
    [switch] $Rapido
)
$ErrorActionPreference = "Stop"

$raiz = Resolve-Path (Join-Path $PSScriptRoot "..")
$python = Join-Path $raiz ".venv\Scripts\python.exe"
$dist = Join-Path $raiz "build\dist\A.Idio Book"

if (-not (Test-Path $python)) { throw "venv nao encontrado em $python" }

function Rodar {
    <#
    .SYNOPSIS
      Roda um executavel e falha pelo CODIGO DE SAIDA, nunca pelo stderr.

    .DESCRIPTION
      O PyInstaller escreve as linhas `INFO:` dele em **stderr**, e o pytest
      as vezes tambem. Com `$ErrorActionPreference = "Stop"`, a primeira
      dessas linhas vira `NativeCommandError` e **aborta o script** — o build
      morria na primeira linha do PyInstaller, que era `INFO: PyInstaller
      6.22.3`. Ou seja: o script parava por causa de uma mensagem de sucesso.

      Para programa nativo, o unico sinal de fracasso confiavel e
      `$LASTEXITCODE`. Isto aqui baixa o `ErrorActionPreference` so durante a
      chamada e confere o codigo depois.
    #>
    param(
        [Parameter(Mandatory)] [string] $Exe,
        [Parameter(Mandatory)] [string[]] $Argumentos,
        [Parameter(Mandatory)] [string] $OQue
    )
    $anterior = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try { & $Exe @Argumentos } finally { $ErrorActionPreference = $anterior }
    if ($LASTEXITCODE -ne 0) { throw "$OQue falhou (codigo $LASTEXITCODE)" }
}

# ---------------------------------------------------------------------
#  0. A suite, antes de tudo
# ---------------------------------------------------------------------
Write-Host "== testes ==" -ForegroundColor Cyan
Rodar -Exe $python -Argumentos @("-m", "pytest", "-q") -OQue "a suite"

# ---------------------------------------------------------------------
#  1. PyInstaller
# ---------------------------------------------------------------------
Write-Host "`n== PyInstaller (one-dir) ==" -ForegroundColor Cyan
Rodar -Exe $python -OQue "o PyInstaller" -Argumentos @(
    "-m", "PyInstaller", "--noconfirm",
    "--distpath", (Join-Path $raiz "build\dist"),
    "--workpath", (Join-Path $raiz "build\work"),
    (Join-Path $PSScriptRoot "aidiobook.spec")
)

# Dados de teste nao viajam no instalador. Isto acontece porque rodar o exe
# daqui cria `dados\` ao lado dele — o modo portatil funcionando.
$dadosDeTeste = Join-Path $dist "dados"
if (Test-Path $dadosDeTeste) {
    Write-Host "  removendo $dadosDeTeste (sobra dos testes locais)"
    Remove-Item $dadosDeTeste -Recurse -Force
}

$s = Get-ChildItem $dist -Recurse -File | Measure-Object -Property Length -Sum
Write-Host ("  one-dir: {0:N0} MB em {1:N0} arquivos" -f ($s.Sum / 1MB), $s.Count)

# ---------------------------------------------------------------------
#  2. Fumaca no exe, antes de gastar 10 min comprimindo
# ---------------------------------------------------------------------
Write-Host "`n== fumaca: o exe fala? ==" -ForegroundColor Cyan

# Os DOIS idiomas, nao um. Desde que `poda_dados.py` corta dicionario de
# espeak por idioma, `pt_dict` e `en_dict` sao os unicos que viajam — e o
# caminho ingles (deteccao de idioma -> troca de voz -> en_dict) passa
# exatamente pelo que a poda mexeu. Testar so portugues deixaria metade do
# pacote sem cobertura no unico teste que roda no exe de verdade.
$amostras = @{
    "pt" = "O Prologo. Era uma vez, numa aldeia distante, um velho relojoeiro chamado Yacob."
    "en" = "Chapter One. There was once, in a distant village, an old watchmaker named Jacob."
}
foreach ($idioma in @("pt", "en")) {
    $amostra = Join-Path $env:TEMP "aidiobook_fumaca_$idioma.txt"
    Set-Content $amostra -Encoding utf8 -Value $amostras[$idioma]
    Rodar -Exe (Join-Path $dist "A.Idio Book (diagnostico).exe") -OQue "a sintese em $idioma pelo exe" `
          -Argumentos @("render", $amostra, "--limite", "1")
    Remove-Item $amostra -Force -ErrorAction SilentlyContinue
}

# O `dados\` nasce dentro do one-dir porque o modo portatil e esse mesmo (ver
# paths.py). Sai antes do Inno: senao o cache dos testes viajaria no instalador.
Remove-Item (Join-Path $dist "dados") -Recurse -Force -ErrorAction SilentlyContinue
Write-Host "  ok, falou nos dois idiomas" -ForegroundColor Green

if ($SoExe) { Write-Host "`n-SoExe: parando antes do instalador."; exit 0 }

# ---------------------------------------------------------------------
#  3. Inno Setup
# ---------------------------------------------------------------------
$iscc = @(
    "$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe",
    "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe",
    "$env:ProgramFiles\Inno Setup 6\ISCC.exe"
) | Where-Object { Test-Path $_ } | Select-Object -First 1
if (-not $iscc) { throw "ISCC.exe (Inno Setup 6) nao encontrado. https://jrsoftware.org/isdl.php" }

Write-Host "`n== Inno Setup ==" -ForegroundColor Cyan

# O Inno escreve o .exe de saida DIRETO, e falha na hora se alguem o estiver
# segurando — tipicamente uma janela do instalador anterior ainda aberta na
# tela, ou um antivirus varrendo o arquivo de 1 GB que acabou de nascer.
# Descobrir isso aqui custa um segundo; descobrir no fim custa a compressao
# inteira. Aconteceu em 2026-10-02, com o instalador aberto na maquina.
# A versao sai de aidiobook/__init__.py, que e a FONTE UNICA dela. Ate
# 2026-10-03 o .iss tinha a dele ("1.0.0") e o pacote dizia outra ("0.1.0") —
# duas verdades sobre o que foi entregue. Agora o .iss recebe por /DVersao e um
# teste prende que os dois concordam.
$init = Get-Content (Join-Path $raiz "aidiobook\__init__.py") -Raw -Encoding utf8
$achado = [regex]::Match($init, '__version__\s*=\s*["'']([^"'']+)["'']')
if (-not $achado.Success) { throw "nao consegui ler __version__ de aidiobook/__init__.py" }
$versao = $achado.Groups[1].Value
Write-Host ("  versao: {0}" -f $versao)

$saida = Join-Path $raiz ("build\A.Idio Book Setup " + $versao + ".exe")
if (Test-Path $saida) {
    try {
        $h = [System.IO.File]::Open($saida, 'Open', 'ReadWrite', 'None')
        $h.Close()
    }
    catch {
        throw ("nao da pra escrever em $saida — algum processo esta com ele " +
               "aberto. Feche a janela do instalador (ou espere o antivirus) " +
               "e rode de novo.")
    }
}

# `-Rapido` troca a compressao por lzma2/fast la no .iss. Tem que ser por
# /D (define do preprocessador): o /O do ISCC e diretorio de SAIDA, e um
# `/Ocompression=lzma2/fast` cria literalmente uma pasta "compression=lzma2".
$parametros = @("/DVersao=$versao")
if ($Rapido) { $parametros += "/DRapido" }
$parametros += (Join-Path $PSScriptRoot "installer.iss")
Rodar -Exe $iscc -Argumentos $parametros -OQue "o Inno Setup"

# Sem patch desde 2026-10-30 (decisao dele): atualizar e rodar o instalador
# completo da versao nova por cima, na mesma pasta. Um patch serve so pra UMA
# versao de origem, e cada versao nova pediria um patch por versao anterior.
# O AppId fixo do installer.iss e o que faz o instalador atualizar no lugar.

Get-ChildItem (Join-Path $raiz "build") -Filter "*.exe" |
    Select-Object Name, @{n = 'MB'; e = { [math]::Round($_.Length / 1MB, 1) } } |
    Format-Table -AutoSize
Write-Host "Pronto." -ForegroundColor Green

# =====================================================================
#  A.Idio Book - baixa o modulo de OCR (M8)
# =====================================================================
#  Rode uma vez:   scripts\get_ocr.ps1
#
#  Monta modules\ocr\ com:
#    - tesseract.exe + DLLs  (extraido do instalador do UB Mannheim)
#    - tessdata\por.traineddata + eng.traineddata
#
#  A pasta modules\ocr\ E o interruptor do recurso: com ela presente e
#  completa, `ingest/registry.py` passa a mandar os livros `scan` pro
#  OcrPdfReader. Sem ela, esses livros so aparecem etiquetados. Nao ha
#  nada pra configurar depois.
#
#  E idempotente: arquivo que ja existe com o tamanho certo e pulado.
#
#  Isto NAO viola a restricao "100% offline": e setup de desenvolvimento.
#  Em runtime o app nunca baixa nada - no M9 estes arquivos vao dentro do
#  installer_ocr.iss.
#
#  ⚠️  Precisa do 7-Zip pra extrair o instalador do Tesseract (ele e um
#      NSIS, nao um .zip). Se nao tiver: https://www.7-zip.org
# =====================================================================
param(
    # SHA-256 do instalador do Tesseract, obtido FORA deste canal.
    # Sem ele o script se recusa a baixar o binario (ver o motivo abaixo).
    [string] $HashInstalador = ""
)

$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"

$dest = Join-Path $PSScriptRoot "..\modules\ocr"
$tessdata = Join-Path $dest "tessdata"
New-Item -ItemType Directory -Force -Path $tessdata | Out-Null

# ---------------------------------------------------------------------
#  De onde vem cada coisa
# ---------------------------------------------------------------------
# O unico build oficial de Windows e o do UB Mannheim (o projeto Tesseract
# nao publica binario de Windows). O numero da versao faz parte da URL,
# entao ele envelhece: se a baixada falhar com 404, veja a lista em
# https://digi.bib.uni-mannheim.de/tesseract/ e atualize aqui.
$tesseractUrl = "https://digi.bib.uni-mannheim.de/tesseract/tesseract-ocr-w64-setup-5.5.0.20241111.exe"

# `tessdata` padrao (nao o `_fast` nem o `_best`): o `_fast` perde acento em
# corpo pequeno e o `_best` custa ~3x o tempo por pagina. Trocar isto e uma
# das coisas a MEDIR na pagina real dele antes de decidir.
# Commit FIXO, nao `main`. Um `main` e referencia MOVEL: o conteudo debaixo
# dela muda sem aviso e um force-push troca o que este script baixa. O
# GitHub publica o blob sha1 de cada arquivo (API `git/trees`), e e contra
# esse valor PUBLICADO PELA ORIGEM que conferimos aqui — autenticidade, nao
# so reprodutibilidade. Pra atualizar, pegue commit e oids novos em
# api.github.com/repos/tesseract-ocr/tessdata/git/trees/<commit>
$tessdataCommit = "ced78752cc61322fb554c280d13360b35b8684e4"
$tessdataBase = "https://raw.githubusercontent.com/tesseract-ocr/tessdata/$tessdataCommit"

# blob sha1 do git = sha1("blob <tamanho>" + NUL + conteudo). Nao e o sha256
# do arquivo: e o que o GitHub publica pra arquivo fora do LFS.
$tessdataBlob = @{
    "por" = "992bb0f4cd4d36cae179b9497bec56873e82eaf2"
    "eng" = "f4744c201359d02ced6914c77f0de68ee9bbdd74"
}
$idiomas = @("por", "eng")

function BlobSha1 {
    # O hash que o git — e portanto a API do GitHub — da ao conteudo.
    param([string] $Caminho)
    $dados = [System.IO.File]::ReadAllBytes($Caminho)
    $cabeca = [System.Text.Encoding]::ASCII.GetBytes("blob " + $dados.Length + [char]0)
    $tudo = New-Object byte[] ($cabeca.Length + $dados.Length)
    [Array]::Copy($cabeca, $tudo, $cabeca.Length)
    [Array]::Copy($dados, 0, $tudo, $cabeca.Length, $dados.Length)
    $sha1 = [System.Security.Cryptography.SHA1]::Create()
    try { return ([BitConverter]::ToString($sha1.ComputeHash($tudo))).Replace("-", "").ToLower() }
    finally { $sha1.Dispose() }
}

function ConferirHash {
    param(
        [string] $Caminho,
        [string] $Esperado,
        [ValidateSet("sha256", "blob")] [string] $Forma,
        [switch] $ApagarSeFalhar
    )

    if ($Forma -eq "blob") { $obtido = BlobSha1 -Caminho $Caminho }
    else { $obtido = (Get-FileHash $Caminho -Algorithm SHA256).Hash.ToLower() }

    if ($obtido -ne $Esperado.ToLower()) {
        if ($ApagarSeFalhar) { Remove-Item $Caminho -Force -ErrorAction SilentlyContinue }
        throw ("hash NAO BATE em " + (Split-Path $Caminho -Leaf) + " (" + $Forma + "). " +
               "esperado " + $Esperado + ", obtido " + $obtido + ". Nao use este arquivo.")
    }
}

function Baixar {
    param(
        [string] $Url,
        [string] $Out,
        [long] $BytesMinimos = 1024,
        [string] $Hash = "",
        [ValidateSet("sha256", "blob")] [string] $Forma = "sha256"
    )

    if (Test-Path $Out) {
        $tam = (Get-Item $Out).Length
        if ($tam -ge $BytesMinimos) {
            # Confere TAMBEM o que ja esta no disco: hash que so protege
            # maquina nova nao protege nada, porque nunca esta nova.
            if ($Hash) { ConferirHash -Caminho $Out -Esperado $Hash -Forma $Forma }
            Write-Host ("  ja existe: {0} ({1:N1} MB)" -f (Split-Path $Out -Leaf), ($tam / 1MB))
            return
        }
        Write-Host ("  incompleto, refazendo: {0}" -f (Split-Path $Out -Leaf))
        Remove-Item $Out -Force
    }

    Write-Host ("  baixando {0} ..." -f (Split-Path $Out -Leaf)) -NoNewline
    $tmp = "$Out.part"
    try { Invoke-WebRequest -Uri $Url -OutFile $tmp -UseBasicParsing }
    catch {
        if (Test-Path $tmp) { Remove-Item $tmp -Force }
        throw "falhou baixar $Url`n$($_.Exception.Message)"
    }

    $tam = (Get-Item $tmp).Length
    # Antes do nome final: arquivo com hash errado nunca existe com o nome
    # que o resto do projeto procura.
    if ($Hash) { ConferirHash -Caminho $tmp -Esperado $Hash -Forma $Forma -ApagarSeFalhar }
    if ($tam -lt $BytesMinimos) {
        Remove-Item $tmp -Force
        # Tipico quando a URL muda: 200 com uma pagina de erro em HTML.
        throw "veio com so $tam bytes - a URL provavelmente mudou: $Url"
    }
    Move-Item $tmp $Out -Force
    Write-Host (" ok ({0:N1} MB)" -f ($tam / 1MB))
}

# ---------------------------------------------------------------------
#  1. Os idiomas (pequeno, e o que costuma funcionar em qualquer rede)
# ---------------------------------------------------------------------
Write-Host ""
Write-Host "== tessdata (por + eng) =="
foreach ($idioma in $idiomas) {
    Baixar -Url "$tessdataBase/$idioma.traineddata" `
           -Out (Join-Path $tessdata "$idioma.traineddata") -BytesMinimos 1MB `
           -Hash $tessdataBlob[$idioma] -Forma blob
}

# ---------------------------------------------------------------------
#  2. O binario
# ---------------------------------------------------------------------
Write-Host ""
Write-Host "== Tesseract (binario do UB Mannheim) =="
$exeFinal = Join-Path $dest "tesseract.exe"
if (Test-Path $exeFinal) {
    Write-Host "  ja existe: tesseract.exe"
}
else {
    $sevenZip = @(
        "$env:ProgramFiles\7-Zip\7z.exe",
        "${env:ProgramFiles(x86)}\7-Zip\7z.exe"
    ) | Where-Object { Test-Path $_ } | Select-Object -First 1
    if (-not $sevenZip) {
        throw "7-Zip nao encontrado. O instalador do Tesseract e um NSIS e precisa dele pra ser extraido sem instalar nada no sistema. https://www.7-zip.org"
    }

    $instalador = Join-Path $env:TEMP "tesseract-setup.exe"
    # Este e o UNICO artefato do projeto que e codigo NATIVO baixado, e a
    # origem (digi.bib.uni-mannheim.de) nao publica hash nenhum. Aceitar sem
    # conferir e rodar um .exe de procedencia nao verificada na maquina dele.
    # Entao o hash vem de FORA, pela mao de quem roda: baixe pelo navegador,
    # rode `Get-FileHash <arquivo> -Algorithm SHA256`, confira na pagina do UB
    # Mannheim, e passe em -HashInstalador. Depois disso, fixe o valor aqui.
    if (-not $HashInstalador) {
        throw ("o instalador do Tesseract nao tem hash publicado pela origem, e " +
               "este script NAO baixa codigo nativo sem conferir. Rode de novo " +
               "com -HashInstalador <sha256>, obtido fora deste canal.")
    }
    Baixar -Url $tesseractUrl -Out $instalador -BytesMinimos 10MB -Hash $HashInstalador

    Write-Host "  extraindo (sem instalar nada no sistema) ..." -NoNewline
    $tmpDir = Join-Path $env:TEMP "tesseract-extraido"
    if (Test-Path $tmpDir) { Remove-Item $tmpDir -Recurse -Force }
    & $sevenZip x $instalador "-o$tmpDir" -y | Out-Null
    if ($LASTEXITCODE -ne 0) { throw "7-Zip falhou ao extrair o instalador" }

    # O NSIS despeja tudo na raiz do extraido; o que interessa e o .exe, as
    # DLLs ao lado dele e NADA da pasta tessdata dele (ficamos com a nossa,
    # que tem o portugues).
    $origem = Get-ChildItem $tmpDir -Recurse -Filter "tesseract.exe" |
              Select-Object -First 1
    if (-not $origem) { throw "tesseract.exe nao apareceu no instalador extraido" }
    Copy-Item (Join-Path $origem.DirectoryName "*") $dest -Recurse -Force `
              -Exclude "tessdata"
    Remove-Item $tmpDir -Recurse -Force
    Write-Host " ok"
}

# ---------------------------------------------------------------------
#  3. O wrapper Python
# ---------------------------------------------------------------------
Write-Host ""
Write-Host "== pytesseract + Pillow =="
& (Join-Path $PSScriptRoot "..\.venv\Scripts\python.exe") -m pip install --quiet "pytesseract==0.3.13" "Pillow==12.3.0"
if ($LASTEXITCODE -ne 0) { throw "pip falhou" }
Write-Host "  ok"

$total = (Get-ChildItem $dest -Recurse -File | Measure-Object -Property Length -Sum).Sum
Write-Host ""
Write-Host ("Pronto. {0:N0} MB em {1}" -f ($total / 1MB), (Resolve-Path $dest))
Write-Host ""
Write-Host "Confira com:"
Write-Host "    python -c ""from aidiobook.ingest import ocr_reader; print(ocr_reader.disponivel())"""
Write-Host "e depois OCRe um livro de verdade:"
Write-Host "    python main.py dump <um livro scan> --capitulos"

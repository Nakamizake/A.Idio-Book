# =====================================================================
#  A.Idio Book - baixa os modelos de voz candidatos do bake-off (M1)
# =====================================================================
#  Rode uma vez:   scripts\get_voices.ps1
#
#  Baixa para models\tts\ (~1 GB no total):
#    - Kokoro-82M: 1 modelo ONNX + 1 banco de vozes (todas as vozes juntas)
#    - Piper: 1 .onnx + 1 .onnx.json POR VOZ (4 pt_BR + 4 en_US)
#
#  E idempotente: arquivo que ja existe com o tamanho certo e pulado. Pode
#  interromper e rodar de novo.
#
#  DICA: se voce ja tem estes modelos em outro projeto, copie-os para
#  models\tts\ antes de rodar: o script confere o SHA-256 e nao baixa de novo.
#
#  Isto NAO viola a restricao "100% offline": e setup de desenvolvimento.
#  Em runtime o app nunca baixa nada - os modelos vencedores vao dentro do
#  instalador (M9).
# =====================================================================
$ErrorActionPreference = "Stop"

# Sem isto o Invoke-WebRequest gasta mais tempo desenhando a barra de
# progresso do que baixando - chega a ser 10x mais lento em arquivo grande.
$ProgressPreference = "SilentlyContinue"

$dest = Join-Path $PSScriptRoot "..\models\tts"
New-Item -ItemType Directory -Force -Path $dest | Out-Null

# ---------------------------------------------------------------------
#  Catalogo do que baixar, com SHA-256 conferido
# ---------------------------------------------------------------------
#  Por que hash e nao tamanho (auditoria de 2026-10-02): a versao anterior
#  deste script conferia byte EXATO nos dois arquivos do Kokoro e minimo de
#  1 MB nas vozes Piper. Tamanho nao e integridade - encher um arquivo
#  substituido ate bater o byte certo e trivial, e nas Piper bastava passar
#  de 1 MB. Um asset trocado na origem entrava num instalador de 522 MB sem
#  nada perceber.
#
#  ATENCAO as duas naturezas diferentes de garantia aqui:
#
#  1. As 16 Piper tem AUTENTICIDADE DE ORIGEM. O HuggingFace publica o sha256
#     do conteudo em `lfs.oid` (API `/api/models/<repo>/tree/main/<pasta>`), e
#     os 8 .onnx foram conferidos contra o valor publicado: os 8 batem. Os 8
#     .onnx.json nao sao LFS, entao a origem publica o blob sha1 do git
#     (`sha1("blob <n>\0" + conteudo)`) - recalculado e conferido, os 8 batem.
#     Se um desses mudar na origem, o hash aqui discorda do servidor e da pra
#     saber QUEM mudou.
#
#  2. O Kokoro e CONFIANCA NO PRIMEIRO USO, e isso e uma limitacao real, nao
#     um detalhe. A API do GitHub devolve `digest: null` pros assets deste
#     release (e anterior ao suporte a digest), e nao existe segunda origem
#     byte-identica pra corroborar: o `model.onnx` do `onnx-community` tem
#     325.532.232 bytes contra 325.532.387 destes, 155 bytes de diferenca de
#     metadado. Ou seja: o hash abaixo prova que o arquivo e o MESMO que foi
#     auditado e usado pra gerar o audio que ele aprovou de ouvido - prova
#     reprodutibilidade, nao procedencia. Se o que baixei em 2026-08 ja
#     estivesse adulterado, este pino canoniza a adulteracao.
#
#     O que limita o dano desse caso: o `voices-v1.0.bin` NAO e codigo. O
#     `kokoro_onnx` carrega com `np.load` sem `allow_pickle`, e o numpy tem
#     isso como False por padrao desde a 1.16.3 - um blob trocado nao
#     desserializa codigo. E o `.onnx` entra numa sessao sem operador
#     customizado (ver `tts/resources.py`).
#
#  Trocar de modelo (a variante `fp16`, por exemplo) exige vir aqui e por o
#  hash novo. Isso e de proposito: e o unico momento em que alguem para e
#  pensa de onde o arquivo veio.
$kokoroBase = "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0"
$kokoro = @(
    @{ nome = "kokoro-v1.0.onnx"; url = "$kokoroBase/kokoro-v1.0.onnx"; bytes = 325532387
       sha256 = "7d5df8ecf7d4b1878015a32686053fd0eebe2bc377234608764cc0ef3636a6c5" },
    @{ nome = "voices-v1.0.bin";  url = "$kokoroBase/voices-v1.0.bin";  bytes = 28214398
       sha256 = "bca610b8308e8d99f32e6fe4197e7ec01679264efed0cac9140fe9c29f1fbf7d" }
)

# Vozes do Piper: "locale/nome/qualidade". As pt_BR sao as 4 que existem no
# repositorio; as en_US ficam em `high` onde ha (lessac, ryan) e `medium`
# onde nao ha (amy, hfc_female so tem medium publicado).
$piperBase = "https://huggingface.co/rhasspy/piper-voices/resolve/main"
$piper = @(
    @{ dir = "pt/pt_BR/faber/medium"; voz = "pt_BR-faber-medium"
       sha256 = "858555e3a064209c57088fe6bd70c4c3dc54d03eaa00c45d5ecaf43a33f95aa7"
       shaJson = "7e694de195ae3fc36dd732c445eb04fb49b649854893cb5506b978f0d50a1d6f" },
    @{ dir = "pt/pt_BR/edresson/low"; voz = "pt_BR-edresson-low"
       sha256 = "de4cecee38b30bb1a6378a337af605d59f0c377df702c6a6752870db8991cd84"
       shaJson = "f138992d2e777d1e3aa0bbb14c2d324307b0f342c1bcf20978765b3bea506c56" },
    @{ dir = "pt/pt_BR/cadu/medium"; voz = "pt_BR-cadu-medium"
       sha256 = "765f0809a6ea9035d4a6d0d008dbf8876e68b2dd32029312672fa8f405bdb535"
       shaJson = "5fe03aa3d4901880554905b12075713cd552598c8a350455a1ec73f8b4e6be19" },
    @{ dir = "pt/pt_BR/jeff/medium"; voz = "pt_BR-jeff-medium"
       sha256 = "3a6f4c46355813c2b7bbc4d16b6d13d60ed72074b952a393baace82a7d0c94b5"
       shaJson = "7bf8145b572b36806f5ce0f1d3322b6711975bc7d0473e8d36fced4a9ec0030d" },
    @{ dir = "en/en_US/lessac/high"; voz = "en_US-lessac-high"
       sha256 = "4cabf7c3a638017137f34a1516522032d4fe3f38228a843cc9b764ddcbcd9e09"
       shaJson = "db42b97d9859f257bc1561b8ed980e7fb2398402050a74ddd6cbec931a92412f" },
    @{ dir = "en/en_US/ryan/high"; voz = "en_US-ryan-high"
       sha256 = "b3990d7606e183ec8dbfba70a4607074f162de1a0c412e0180d1ff60bb154eca"
       shaJson = "c6d3b98f08315cb4bebf0d49d50fc4ff491b503c64b940cd3d5ca28543b48011" },
    @{ dir = "en/en_US/amy/medium"; voz = "en_US-amy-medium"
       sha256 = "b3a6e47b57b8c7fbe6a0ce2518161a50f59a9cdd8a50835c02cb02bdd6206c18"
       shaJson = "95a23eb4d42909d38df73bb9ac7f45f597dbfcde2d1bf9526fdeaf5466977d77" },
    @{ dir = "en/en_US/hfc_female/medium"; voz = "en_US-hfc_female-medium"
       sha256 = "914c473788fc1fa8b63ace1cdcdb44588f4ae523d3ab37df1536616835a140b7"
       shaJson = "03f1fa0622b80463283592d97aca9f6e89aec345a5c56b7257723e0093c58b6c" }
)

# ---------------------------------------------------------------------
#  Download com verificacao
# ---------------------------------------------------------------------
function Conferir {
    param(
        [string] $Caminho,
        [string] $Esperado,
        [string] $Arquivo,
        [switch] $ApagarSeFalhar
    )

    $obtido = (Get-FileHash $Caminho -Algorithm SHA256).Hash.ToLower()
    if ($obtido -ne $Esperado.ToLower()) {
        if ($ApagarSeFalhar) { Remove-Item $Caminho -Force -ErrorAction SilentlyContinue }
        throw ("SHA-256 NAO BATE em " + $Arquivo + ".`n" +
               "  esperado: " + $Esperado + "`n" +
               "  obtido:   " + $obtido + "`n" +
               "Nao use este arquivo. Ou a origem mudou o artefato, ou o " +
               "download foi adulterado. Confira o catalogo no topo deste " +
               "script antes de atualizar qualquer hash.")
    }
}

function Baixar {
    param(
        [string] $Url,
        [string] $Arquivo,
        [long]   $BytesEsperados = 0,
        [long]   $BytesMinimos = 1024,
        [string] $Sha256 = ""
    )

    $out = Join-Path $dest $Arquivo

    if (Test-Path $out) {
        $tam = (Get-Item $out).Length
        # Tamanho conhecido e batendo, ou tamanho desconhecido e plausivel:
        # considera baixado. Arquivo truncado por download interrompido cai
        # no else e e refeito.
        if (($BytesEsperados -gt 0 -and $tam -eq $BytesEsperados) -or
            ($BytesEsperados -eq 0 -and $tam -ge $BytesMinimos)) {
            # O que ja esta no disco TAMBEM e conferido - senao o hash so
            # protegeria maquina nova, e nunca esta. Rodar este script passa
            # a ser uma verificacao de integridade do que ja existe.
            if ($Sha256) { Conferir -Caminho $out -Esperado $Sha256 -Arquivo $Arquivo }
            Write-Host ("  ja existe: {0} ({1:N1} MB)" -f $Arquivo, ($tam / 1MB))
            return
        }
        Write-Host ("  incompleto, refazendo: {0} ({1:N1} MB)" -f $Arquivo, ($tam / 1MB))
        Remove-Item $out -Force
    }

    Write-Host ("  baixando {0} ..." -f $Arquivo) -NoNewline
    # .part para nunca deixar arquivo truncado com o nome final: se a
    # conexao cair no meio, a proxima rodada nao acha o arquivo e refaz.
    $tmp = "$out.part"
    try {
        Invoke-WebRequest -Uri $Url -OutFile $tmp -UseBasicParsing
    }
    catch {
        if (Test-Path $tmp) { Remove-Item $tmp -Force }
        throw "falhou baixar $Arquivo de $Url`n$($_.Exception.Message)"
    }

    $tam = (Get-Item $tmp).Length
    if ($tam -lt $BytesMinimos) {
        Remove-Item $tmp -Force
        # Tipico quando a URL mudou: o servidor devolve 200 com uma pagina de
        # erro HTML, e sem esta checagem o "modelo" de 4 KB so quebraria la
        # na frente, dentro do onnxruntime.
        throw "$Arquivo veio com so $tam bytes - a URL provavelmente mudou."
    }

    # Confere ANTES de dar o nome final: arquivo com hash errado nunca chega
    # a existir com o nome que o resto do projeto procura.
    if ($Sha256) { Conferir -Caminho $tmp -Esperado $Sha256 -Arquivo $Arquivo -ApagarSeFalhar }

    Move-Item $tmp $out -Force
    Write-Host (" ok ({0:N1} MB)" -f ($tam / 1MB))
}

# ---------------------------------------------------------------------
Write-Host ""
Write-Host "== Kokoro-82M (modelo unico, todas as vozes no .bin) =="
foreach ($k in $kokoro) {
    Baixar -Url $k.url -Arquivo $k.nome -BytesEsperados $k.bytes -Sha256 $k.sha256
}

Write-Host ""
Write-Host "== Piper (um par .onnx/.onnx.json por voz) =="
foreach ($p in $piper) {
    Write-Host ("- {0}" -f $p.voz)
    Baixar -Url "$piperBase/$($p.dir)/$($p.voz).onnx"      -Arquivo "$($p.voz).onnx"      -BytesMinimos 1MB -Sha256 $p.sha256
    Baixar -Url "$piperBase/$($p.dir)/$($p.voz).onnx.json" -Arquivo "$($p.voz).onnx.json" -BytesMinimos 512 -Sha256 $p.shaJson
}

$total = (Get-ChildItem $dest -File | Measure-Object -Property Length -Sum).Sum
Write-Host ""
Write-Host ("Pronto. {0:N0} MB em {1}" -f ($total / 1MB), (Resolve-Path $dest))
Write-Host ""
Write-Host "Proximo passo (o gate do projeto):"
Write-Host "    python scripts\bakeoff.py"
Write-Host "e depois ESCUTAR os .wav em saida\bakeoff\ - o criterio e"
Write-Host '"eu ouviria um livro inteiro nessa voz", em portugues.'

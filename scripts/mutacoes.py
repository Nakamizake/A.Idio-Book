"""Prova que os testes REPROVAM codigo errado — um teste dos testes.

## Por que isto existe

Teste que passa nao prova nada se ele passaria de qualquer jeito. Duas vezes
neste projeto um teste ficou verde com a coisa que ele devia prender
**desligada**: o teste do `.iss` e o da trava anti-rede aceitavam a chamada
COMENTADA (`pass  # exigir_pacote_sem_rede(...)`), porque procuravam a palavra
em vez do codigo. Mutacao e o jeito de pegar isso: estraga o codigo de
proposito, roda a suite, e exige que ela FALHE.

## Protocolo (cada linha custou um erro)

1. Verde primeiro — rodar a suite limpa antes de mutar.
2. Escrever a mutacao e **conferir no disco** que ela chegou. Sem isso eu ja
   reportei "REPROVOU" com o subprocesso lendo o codigo certo.
3. A conferencia e `conteudo != original`, nao `trecho_velho not in conteudo`:
   mutacao que ACRESCENTA texto (por exemplo por "h11" nos excludes) mantem o
   trecho velho no arquivo, e a conferencia errada dava falso alarme.
4. A conferencia vai **dentro** do `try`, senao o `assert` aborta antes do
   `finally` e o arquivo fica mutado no disco. Aconteceu.
5. Gravar com a quebra de linha QUE O ARQUIVO JA TINHA. O repo e misto (o
   `glifos.py`, o `cache.py` e o `catalog.py` sao LF; o resto, CRLF), os
   trechos aqui usam `\\n`, e a conferencia por `read_text` normaliza as
   duas — entao forcar CRLF convertia arquivo LF sem nenhum aviso.

Uso:
    .venv/Scripts/python.exe scripts/mutacoes.py
Sai 0 se TODAS as mutacoes foram reprovadas. Deixa os arquivos como estavam.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

CRLF = "\r\n"
RAIZ = Path(__file__).resolve().parent.parent
PY = RAIZ / ".venv" / "Scripts" / "python.exe"
EMPACOTAMENTO = "tests/test_empacotamento.py"
SERVIDOR = "tests/test_server.py"
CHAMADAS = "tests/test_ui_chamadas.py"
PLAYER = "tests/test_player.py"
GLIFOS = "tests/test_glifos.py"
LEITURA = "tests/test_leitura.py"

# (rotulo, arquivo, trecho certo, trecho estragado, arquivo de teste que deve pegar)
MUTACOES: list[tuple[str, str, str, str, str]] = [
    # --- a poda dos dados de idioma ---
    (
        "poda sem efeito (devolve tudo)",
        "scripts/poda_dados.py",
        "    return ficam, [(nome, contas[nome][0], contas[nome][1]) for nome, _ in regras]",
        "    return datas, [(nome, contas[nome][0], contas[nome][1]) for nome, _ in regras]",
        EMPACOTAMENTO,
    ),
    (
        "babel: esquece os locales regionais (pt_BR, en_US)",
        "scripts/poda_dados.py",
        "        return nome not in manter_locale and not nome.startswith(prefixos_idioma)",
        "        return nome not in manter_locale",
        EMPACOTAMENTO,
    ),
    (
        "idiomas escritos no codigo em vez de lidos do voice.yaml",
        "scripts/poda_dados.py",
        "    idiomas = idiomas_do_catalogo(cfg)",
        '    idiomas = ["pt", "en"]',
        EMPACOTAMENTO,
    ),
    (
        "espeak: poda qualquer arquivo, nao so os *_dict",
        "scripts/poda_dados.py",
        '            and dest.endswith("_dict")\n',
        "",
        EMPACOTAMENTO,
    ),
    (
        "ferramentaria onnx inclui o capi (que carrega a inferencia)",
        "scripts/poda_dados.py",
        'FERRAMENTARIA_ONNX = ("transformers", "tools", "quantization", "datasets", "backend")',
        'FERRAMENTARIA_ONNX = ("transformers", "tools", "quantization", "datasets", "capi")',
        EMPACOTAMENTO,
    ),
    (
        "rede de seguranca de volta na chave errada (o defeito de 2026-10-01)",
        "scripts/modelos_catalogo.py",
        '    for padrao in (voz_cfg.get("por_idioma") or {}).values():\n        padrao = padrao or {}',
        '    for _i in ("pt", "en"):\n        padrao = voz_cfg.get(_i) or {}',
        EMPACOTAMENTO,
    ),
    # --- a trava anti-rede ---
    (
        "trava anti-rede vira no-op",
        "scripts/nada_de_rede.py",
        "    achados = conferir(puros, binarios)\n    if achados:",
        "    achados = conferir(puros, binarios)\n    if False:",
        EMPACOTAMENTO,
    ),
    (
        "trava anti-rede nao olha o httpx",
        "scripts/nada_de_rede.py",
        'PROIBIDOS = ("httpx", "httpcore", "certifi")',
        'PROIBIDOS = ("httpcore", "certifi")',
        EMPACOTAMENTO,
    ),
    (
        "h11 entra nos excludes (mataria o servidor da UI)",
        "scripts/aidiobook.spec",
        '        "rdflib.contrib",',
        '        "rdflib.contrib",\n        "h11",',
        EMPACOTAMENTO,
    ),
    (
        "spec deixa de excluir o rdflib.contrib (a raiz do httpx)",
        "scripts/aidiobook.spec",
        '        "rdflib.contrib",\n',
        "",
        EMPACOTAMENTO,
    ),
    (
        "spec escreve a trava mas nao CHAMA (o defeito de verdade)",
        "scripts/aidiobook.spec",
        "exigir_pacote_sem_rede(a.pure, a.binaries)  # noqa: F821",
        "pass  # exigir_pacote_sem_rede(a.pure, a.binaries)",
        EMPACOTAMENTO,
    ),
    # --- as travas da UI (2026-10-02) ---
    (
        "/ws deixa de conferir o Host (o buraco anti-DNS-rebinding)",
        "aidiobook/ui/server.py",
        '        if not _host_ok(websocket.headers.get("host")):\n'
        "            await websocket.close(code=4400)\n"
        "            return\n",
        "",
        SERVIDOR,
    ),
    (
        "podar volta a ser chamado sem corpo (o 405 da tela Exportar)",
        "aidiobook/ui/web/telas/exportar.js",
        'App.api("/api/disco/podar", {})',
        'App.api("/api/disco/podar")',
        CHAMADAS,
    ),
    # --- entrega: versao unica e o que o instalador apaga ---
    (
        "instalador volta a apagar {app} inteiro (leva os MP3 guardados)",
        "scripts/installer.iss",
        'Type: files; Name: "{app}\\versao.txt"',
        'Type: filesandordirs; Name: "{app}"',
        EMPACOTAMENTO,
    ),
    (
        "a versao do .iss volta a divergir da do pacote",
        "scripts/installer.iss",
        '  #define Versao    "1.3.0"',
        '  #define Versao    "1.2.0"',
        EMPACOTAMENTO,
    ),
    (
        "retomar rebobina pelo cursor do FEEDER (joga o ouvinte pra frente)",
        "aidiobook/player/engine.py",
        "            self._saltar(self._indice_audivel())",
        "            self._saltar(self._indice)",
        PLAYER,
    ),
    (
        "a retomada nao e empurrada pro player vivo (salva e nao vale)",
        "aidiobook/ui/runtime.py",
        "                player.ajustar_retomada(self.cfg.app.retomada)",
        "                pass  # player.ajustar_retomada(self.cfg.app.retomada)",
        SERVIDOR,
    ),
    # --- os PDFs dos Classicos (glifos sem tabela de caracteres) ---
    (
        "espaco sintetico do MuPDF traduzido como se fosse letra",
        "aidiobook/library/glifos.py",
        '                        if ch == " " and _chave(c.get("origin", (0.0, 0.0))) not in desenhados:',
        '                        if False:',
        GLIFOS,
    ),
    (
        "sem o criterio do /FirstChar (decodifica o Wingdings do Hamlet)",
        "aidiobook/library/glifos.py",
        '        return tipo == "int" and int(valor) < _PRIMEIRO_CODIGO_IMPRIMIVEL',
        "        return True",
        GLIFOS,
    ),
    (
        "pagina boa tambem passa pela recuperacao (rawdict 2x em todo livro)",
        "aidiobook/library/glifos.py",
        "        if not tabelas:\n            return pagina.get_text(\"dict\"), 0",
        "        if False:\n            return pagina.get_text(\"dict\"), 0",
        GLIFOS,
    ),
    (
        "cache de parse ignora a marca e serve o texto de quadrados",
        "aidiobook/ingest/cache.py",
        '    if int(dados.get("glifos", 0)) >= GLIFOS or dados.get("ocr"):',
        "    if True:",
        GLIFOS,
    ),
    # --- onde ele parou, o que ja leu ---
    (
        "abrir nao posiciona o player no ponto salvo",
        "aidiobook/ui/runtime.py",
        "        self._posicionar(player, bid)",
        "        pass  # self._posicionar(player, bid)",
        LEITURA,
    ),
    (
        "abrir e fechar sem ouvir regrava a posicao",
        "aidiobook/ui/runtime.py",
        "        if ouvido < OUVIU_S and a.pos.sentence_ord == self._ord_carregado:\n            return",
        "        if False:\n            return",
        LEITURA,
    ),
    (
        "saltar pelo seletor conta como capitulo lido",
        "aidiobook/ui/runtime.py",
        "        natural = anterior is not None and 0 <= i - anterior <= SALTO_NATURAL",
        "        natural = anterior is not None and 0 <= i - anterior",
        LEITURA,
    ),
    (
        "player parado no fim remarca o livro como lido depois de recomecar",
        "aidiobook/ui/runtime.py",
        '        if estado == "fim" and anterior is None:\n            return\n',
        "",
        LEITURA,
    ),
    # --- 1.3.0: o grifo do que foi ouvido, e "lido" marcado na mao ---
    (
        "a frase em curso e grifada antes de terminar",
        "aidiobook/ui/runtime.py",
        'range(anterior, i + 1 if estado == "fim" else i)',
        "range(anterior, i + 1)",
        LEITURA,
    ),
    (
        "o fim do livro regrava o grifo a cada volta do vigia",
        "aidiobook/ui/runtime.py",
        "        if len(terminou) == 1 and terminou[0] == self._ultima_grifada:\n            return\n",
        "",
        LEITURA,
    ),
    (
        "intervalos que so encostam nao se fundem (uma linha por frase)",
        "aidiobook/library/catalog.py",
        "                (book_id, ate + 1, de - 1),",
        "                (book_id, ate, de),",
        LEITURA,
    ),
    (
        "recomecar deixa os grifos",
        "aidiobook/library/catalog.py",
        '("progresso", "capitulos_lidos", "concluidos", "ouvidas")',
        '("progresso", "capitulos_lidos", "concluidos")',
        LEITURA,
    ),
    (
        "todos os capitulos lidos nao concluem o livro",
        "aidiobook/ui/runtime.py",
        "            return self._catalogo.marcar_concluido(bid)\n        return False",
        "            return False\n        return False",
        LEITURA,
    ),
    (
        "desfazer 'marcar o livro' apaga o que ele tinha ouvido",
        "aidiobook/library/catalog.py",
        "                [(book_id, int(idx), agora) for idx in set(capitulos)],",
        "                [],",
        LEITURA,
    ),
    (
        "salto depois do fim do livro nao muda a frase que a tela mostra",
        "aidiobook/player/engine.py",
        "                self._geracao = self._ring.limpar()\n                self._render.acompanhar(alvo)\n                return",
        "                self._render.acompanhar(alvo)\n                return",
        PLAYER,
    ),
]


def _ler(caminho: Path) -> str:
    """Leitura universal: o repo e CRLF e os trechos acima usam \\n."""
    return caminho.read_text(encoding="utf-8")


def _quebra(caminho: Path) -> str:
    """A quebra de linha que o arquivo usa hoje (item 5 do protocolo)."""
    return CRLF if b"\r\n" in caminho.read_bytes() else "\n"


def _gravar(caminho: Path, texto: str, quebra: str) -> None:
    """Monta TODOS os bytes antes de abrir a saida (licao 105a: `wb` zera o
    arquivo na abertura, e uma excecao depois disso apaga o original)."""
    dados = texto.replace(CRLF, "\n").replace("\n", quebra).encode("utf-8")
    caminho.write_bytes(dados)


def rodar_suite(arquivo: str) -> tuple[bool, list[str]]:
    r = subprocess.run(
        [str(PY), "-m", "pytest", arquivo, "-o", "addopts=", "-q"],
        cwd=str(RAIZ),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    falhados = [
        ln.split(" - ")[0]
        for ln in r.stdout.splitlines()
        if ln.startswith(("FAILED", "ERROR"))
    ]
    return r.returncode == 0, falhados


def main() -> int:
    verde, _ = rodar_suite(EMPACOTAMENTO)
    if not verde:
        print("!! a suite JA esta vermelha sem mutacao nenhuma. Conserte antes.")
        return 2
    print("suite limpa: verde. Mutando:\n")

    falhas: list[str] = []
    for rotulo, rel, certo, estragado, arquivo_teste in MUTACOES:
        caminho = RAIZ / rel
        original = _ler(caminho)
        bytes_originais = caminho.read_bytes()
        quebra = _quebra(caminho)
        if certo not in original:
            print(f"{'!! NAO ACHEI':>12}  {rotulo}")
            print("              (o codigo mudou: atualize o trecho nesta lista)")
            falhas.append(rotulo)
            continue
        _gravar(caminho, original.replace(certo, estragado, 1), quebra)
        try:
            assert _ler(caminho) != original, f"a mutacao nao chegou ao disco: {rotulo}"
            passou, falhados = rodar_suite(arquivo_teste)
            print(f"{'!! PASSOU' if passou else 'REPROVOU':>12}  {rotulo}")
            for ln in falhados[:3]:
                print("              " + ln)
            if passou:
                falhas.append(rotulo)
        finally:
            _gravar(caminho, original, quebra)
            # Byte a byte, nao `_ler`: o `read_text` normaliza a quebra de linha
            # e aprovaria um arquivo LF que voltou CRLF.
            assert caminho.read_bytes() == bytes_originais, f"restauracao falhou: {rel}"

    print()
    if falhas:
        print(f"{len(falhas)} mutacao(oes) NAO foi pega pelos testes:")
        for f in falhas:
            print(f"  - {f}")
        return 1
    print(f"todas as {len(MUTACOES)} mutacoes reprovadas. Os testes prendem o que dizem prender.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

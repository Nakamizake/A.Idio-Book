"""Bloco de texto -> frases. A unidade que o TTS sintetiza e a UI destaca.

Adapta a ideia de `LucyChan/lucy/brain/text_utils.py`, mas o problema aqui e
outro: la o texto vinha de um LLM, ja pontuado e curto. Aqui vem de um PDF de
1968 digitalizado, com abreviacao, iniciais de nome, numero com ponto decimal e
dialogo em travessao.

## Por que nao `re.split(r'[.!?]')`

Porque produz isto, que da pra ver lendo em voz alta:

    "Dr." / "Mendes chegou."          <- abreviacao
    "J." / "R." / "R." / "Tolkien"    <- iniciais
    "O livro custa R$ 3." / "50."     <- decimal
    "Ele hesitou." / ".." <- reticencias picadas

Cada um desses vira uma chamada de TTS separada, com pausa entre elas. No ouvido
soa como gagueira. E o defeito nao aparece em teste de unidade ingenuo — aparece
depois de 40 minutos ouvindo.

## Duas coisas que o resto do app depende daqui

1. **`char_start` e offset dentro do `Block.text`**, e `text[char_start:][:len]`
   tem que devolver a frase exatamente. E o que faz o destaque da UI cair em
   cima da palavra certa. Por isso a segmentacao **fatia**, nunca reconstroi:
   qualquer `.strip()` ou `" ".join()` no meio desalinharia o offset.
2. **Frase muito longa e cortada** (`MAX_CHARS`). Nao e estetica: o player
   sintetiza frase a frase, e uma frase de 1.200 caracteres e ~40 s de audio
   que precisa sair inteiro antes do primeiro som. Com o Kokoro a RTF 0,63, sao
   ~25 s de silencio no play. O corte cai em virgula/ponto-e-virgula, que ja
   sao pausa natural.
"""

from __future__ import annotations

import re

# Frase acima disto e cortada numa pontuacao interna. Ver item 2 do docstring.
MAX_CHARS = 400
# ...mas so se sobrar frase de verdade dos dois lados do corte.
MIN_PEDACO = 60

# Abreviacoes que terminam em ponto SEM terminar a frase. Sem acento e com, que
# o texto pode vir de OCR que comeu o acento.
_ABREVIACOES = {
    # tratamento
    "sr", "sra", "srta", "dr", "dra", "prof", "profa", "exmo", "exma",
    "sr.a", "d", "v.exa", "v.sa",
    # academico / editorial
    "ed", "org", "trad", "rev", "vol", "cap", "pag", "pags", "pp", "p",
    "fig", "figs", "tab", "op", "cit", "ibid", "et", "al", "apud", "n",
    "no", "nos", "num", "art", "inc", "ltda", "cia", "av", "r", "km", "kg",
    # latinas e correntes
    "etc", "ex", "obs", "cf", "esq", "dir", "seg", "min", "aprox",
    # ingles
    "mr", "mrs", "ms", "st", "jr", "vs", "eg", "ie", "e.g", "i.e",
    "dept", "univ", "co", "corp", "approx", "ca",
    # meses abreviados (data em epigrafe: "12 de jan. de 1968")
    "jan", "fev", "mar", "abr", "mai", "jun", "jul", "ago", "set", "out",
    "nov", "dez", "feb", "apr", "aug", "sep", "sept", "oct", "dec",
}

# Candidato a fim de frase: pontuacao final + espaco. O que vem depois e
# decidido em `_e_fim_de_frase`, nao aqui — a regex so acha os candidatos.
_CANDIDATO = re.compile(r"([.!?…]+)([\"'»)\]]*)(\s+)")

# Ultima "palavra" antes do ponto, pra testar contra `_ABREVIACOES`.
_PALAVRA_ANTES = re.compile(r"([\w.]+)$", re.UNICODE)

# Quantos caracteres olhar pra tras ao procurar essa palavra. So a ultima
# interessa e a maior entrada de `_ABREVIACOES` tem 6 letras, entao 40 sobra.
# Existe por desempenho, nao por gosto: fatiar `texto[:fim]` copiava o bloco
# INTEIRO a cada candidato a fim de frase, o que e O(n²) no tamanho do bloco.
# Em prosa isso e invisivel (paragrafos sao curtos), mas o `txt_reader` so
# quebra bloco em linha em branco — um `.txt` grande sem nenhuma linha em
# branco vira um bloco unico e o ingest fica horas sem dar sinal de vida.
JANELA_PALAVRA = 40

# Pontuacao onde e aceitavel cortar uma frase longa demais.
_PAUSA_INTERNA = re.compile(r"[,;:](\s+)")

# Comeco plausivel de frase nova: maiuscula, aspas, travessao de fala, algarismo
# ou reticencia. Minuscula depois de ponto e quase sempre abreviacao que
# escapou da lista.
# Sem `^` de proposito: e usado com `match(texto, pos)`, que ja ancora em `pos`
# — e o `^` do Python casa so no inicio REAL da string, entao com `pos > 0` ele
# reprovaria toda frase a partir da segunda.
_COMECO_DE_FRASE = re.compile(r"[\"'«(\[]*(?:[A-ZÁÀÂÃÉÊÍÓÔÕÚÜÇ0-9]|[—–])")


def _e_abreviacao(texto: str, fim: int) -> bool:
    """A palavra que termina em `fim` (exclusivo) e abreviacao ou inicial?"""
    m = _PALAVRA_ANTES.search(texto, max(0, fim - JANELA_PALAVRA), fim)
    if not m:
        return False
    palavra = m.group(1).rstrip(".").casefold()
    if not palavra:
        return False
    if palavra in _ABREVIACOES:
        return True
    # Inicial de nome: "J. R. R. Tolkien", "H. P. Lovecraft". Uma letra so
    # seguida de ponto nunca e fim de frase em prosa.
    return len(palavra) == 1 and palavra.isalpha()


def _e_fim_de_frase(texto: str, m: re.Match[str]) -> bool:
    pontuacao = m.group(1)
    inicio_pontuacao = m.start(1)

    # Numero com ponto: "3.14", "1.000", "cap. 2.3". So vale para ponto simples.
    if pontuacao == "." and inicio_pontuacao > 0:
        antes = texto[inicio_pontuacao - 1]
        depois = texto[m.end() : m.end() + 1]
        if antes.isdigit() and depois.isdigit():
            return False

    if pontuacao == "." and _e_abreviacao(texto, inicio_pontuacao):
        return False

    # `match(texto, pos)` e nao `texto[m.end():]` pelo mesmo motivo da janela
    # em `_e_abreviacao`: fatiar aqui copiava o SUFIXO inteiro do bloco a cada
    # candidato, e num bloco unico e gigante isso e a metade mais cara do custo
    # quadratico. O `^` da regex ancora em `pos`, entao o resultado e o mesmo.
    if m.end() >= len(texto):
        return True
    return bool(_COMECO_DE_FRASE.match(texto, m.end()))


def segmentar(texto: str) -> list[tuple[int, str]]:
    """`[(char_start, frase)]`. Os offsets indexam `texto` sem ajuste nenhum.

    Devolve tuplas e nao `Sentence` porque este modulo nao sabe (nem deve saber)
    idioma, ordinal global nem normalizacao — quem monta a `Sentence` e o
    leitor, que tem esse contexto.
    """
    if not texto or not texto.strip():
        return []

    cortes: list[int] = []
    for m in _CANDIDATO.finditer(texto):
        if _e_fim_de_frase(texto, m):
            # O corte fica DEPOIS da pontuacao e das aspas, antes do espaco:
            # a frase leva o proprio ponto (o TTS precisa dele pra entoacao) e
            # nao leva o espaco (que desalinharia o destaque).
            cortes.append(m.end(2))

    frases: list[tuple[int, str]] = []
    inicio = 0
    for corte in [*cortes, len(texto)]:
        bruto = texto[inicio:corte]
        deslocamento = len(bruto) - len(bruto.lstrip())
        conteudo = bruto.strip()
        if conteudo:
            frases.extend(_quebrar_longa(inicio + deslocamento, conteudo))
        inicio = corte

    return frases


def _quebrar_longa(base: int, frase: str) -> list[tuple[int, str]]:
    """Parte uma frase acima de `MAX_CHARS` na pontuacao interna mais central.

    Escolhe a pausa mais proxima do meio (e nao a primeira) porque cortar logo
    no inicio deixa um pedaco minusculo seguido de outro gigante — que e o
    problema de latencia de novo, so que disfarcado.
    """
    if len(frase) <= MAX_CHARS:
        return [(base, frase)]

    alvo = len(frase) // 2
    melhor: int | None = None
    for m in _PAUSA_INTERNA.finditer(frase):
        corte = m.end(1)
        if corte < MIN_PEDACO or len(frase) - corte < MIN_PEDACO:
            continue
        if melhor is None or abs(corte - alvo) < abs(melhor - alvo):
            melhor = corte

    if melhor is None:
        # Sem pontuacao interna utilizavel (lista de nomes, formula corrida).
        # Deixar passar inteira e melhor que cortar no meio de uma palavra.
        return [(base, frase)]

    esquerda = frase[:melhor].rstrip()
    direita_bruta = frase[melhor:]
    deslocamento = len(direita_bruta) - len(direita_bruta.lstrip())
    direita = direita_bruta.strip()
    return _quebrar_longa(base, esquerda) + _quebrar_longa(
        base + melhor + deslocamento, direita
    )

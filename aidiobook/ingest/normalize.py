"""`Sentence.text` -> `Sentence.speech`. O que se le vs. o que se fala.

Adapta a ideia de `LucyChan/lucy/audio/text_normalize.py` para prosa de livro.
Duas regras governam o modulo:

1. **Nunca altera `Sentence.text`.** O destaque da UI cai sobre o texto
   original; se a normalizacao mexesse nele, "1975" viraria vinte e tantos
   caracteres na tela e o livro deixaria de parecer o livro.
2. **Na duvida, nao mexe.** Uma expansao errada e pior que nenhuma: "Dr." lido
   como "dê-erre" e estranho, mas "1975" virando "mil novecentos e setenta e
   cinco" quando era o numero de uma casa e simplesmente errado, e ele nao tem
   como saber que o livro nao dizia aquilo.

## Por que so o portugues expande numero

O `espeak-ng` (que fonemiza tanto o Kokoro quanto o Piper) le numero em ingles
muito bem — e o ingles e a lingua nativa dele. Em portugues o resultado e
irregular, principalmente com ano e ordinal. Entao: **PT expande aqui, EN fica
com o engine.** Escrever meia implementacao inglesa pra ter simetria seria pior
que delegar pra quem ja faz melhor.

## `config/pronuncias.yaml` nao e refinamento

O M1 mostrou que ate a `pm_santa`, que foi aprovada no trecho dos Capelinos,
erra nome proprio inventado. A ficcao dele e cheia deles. O dicionario e a
valvula de escape: uma linha no YAML conserta um nome pra sempre, sem tocar em
codigo. Por isso ele e carregado uma vez e aplicado a **palavra inteira**, com
`\\b` — trocar substring transformaria "Capelinos" dentro de "Capelinosaurus".
"""

from __future__ import annotations

import logging
import re
from pathlib import Path

log = logging.getLogger(__name__)

# --------------------------------------------------------------------------- #
#  Abreviacoes
# --------------------------------------------------------------------------- #
# So o que e inequivoco. "n." pode ser "numero" ou "nota"; fica de fora.
_ABREVIACOES_PT = {
    "sr.": "senhor",
    "sra.": "senhora",
    "srta.": "senhorita",
    "dr.": "doutor",
    "dra.": "doutora",
    "prof.": "professor",
    "profa.": "professora",
    "etc.": "etcetera",
    "pág.": "pagina",
    "pag.": "pagina",
    "págs.": "paginas",
    "cap.": "capitulo",
    "séc.": "seculo",
    "sec.": "seculo",
    "ed.": "edicao",
    "vol.": "volume",
    "obs.": "observacao",
    "ex.": "exemplo",
    "av.": "avenida",
    "ltda.": "limitada",
}

_ABREVIACOES_EN = {
    "mr.": "Mister",
    "mrs.": "Missus",
    "dr.": "Doctor",
    "prof.": "Professor",
    "vs.": "versus",
    "etc.": "et cetera",
}

# "p. ex." e "e. g." tem espaco no meio: nao da pra tratar como token.
_MULTITOKEN = (
    (re.compile(r"\bp\.\s*ex\.", re.IGNORECASE), "por exemplo"),
    (re.compile(r"\be\.\s*g\.", re.IGNORECASE), "por exemplo"),
    (re.compile(r"\bi\.\s*e\.", re.IGNORECASE), "isto e"),
    (re.compile(r"\bd\.\s*C\.", re.IGNORECASE), "depois de Cristo"),
    (re.compile(r"\ba\.\s*C\.", re.IGNORECASE), "antes de Cristo"),
)

_TOKEN_ABREV = re.compile(r"\b[\wáéíóúâêôãõçÁÉÍÓÚÂÊÔÃÕÇ]{1,6}\.", re.UNICODE)

# --------------------------------------------------------------------------- #
#  URL / e-mail
# --------------------------------------------------------------------------- #
# Ler uma URL inteira em voz alta ("agá-tê-tê-pê-dois-pontos-barra-barra...") e
# insuportavel e nao informa nada. Fica so o dominio.
_URL = re.compile(r"\bhttps?://(?:www\.)?([^\s/]+)\S*", re.IGNORECASE)
_EMAIL = re.compile(r"\b[\w.+-]+@([\w-]+(?:\.[\w-]+)+)\b")

# --------------------------------------------------------------------------- #
#  Numeros
# --------------------------------------------------------------------------- #
_UNIDADES = (
    "zero", "um", "dois", "tres", "quatro", "cinco", "seis", "sete", "oito",
    "nove", "dez", "onze", "doze", "treze", "catorze", "quinze", "dezesseis",
    "dezessete", "dezoito", "dezenove",
)
_DEZENAS = (
    "", "", "vinte", "trinta", "quarenta", "cinquenta", "sessenta", "setenta",
    "oitenta", "noventa",
)
_CENTENAS = (
    "", "cento", "duzentos", "trezentos", "quatrocentos", "quinhentos",
    "seiscentos", "setecentos", "oitocentos", "novecentos",
)
_ORDINAIS = (
    "", "primeiro", "segundo", "terceiro", "quarto", "quinto", "sexto",
    "setimo", "oitavo", "nono", "decimo",
)

# Numero solto. Separador de milhar some antes (ver `_limpar_milhar`).
_NUMERO = re.compile(r"\b\d{1,9}\b")
_MILHAR = re.compile(r"(?<=\d)[.\u00a0\u2009 ](?=\d{3}\b)")
_ORDINAL = re.compile(r"\b(\d{1,2})\s*[ºª°]")
_PORCENTO = re.compile(r"\b(\d{1,3})\s*%")

# Romano em titulo de capitulo/parte. Fora desse contexto NAO se mexe: "I" e
# pronome em ingles, "C" e nota musical, e "Luis XV" ja e lido certo pelo
# engine na maioria das vezes. O ganho aqui e "Capitulo XIV" -> "catorze".
_ROMANO_EM_TITULO = re.compile(
    r"\b(cap[ií]tulo|chapter|parte|part|livro|book|se[cç][aã]o|ato)\s+"
    r"([IVXLCDM]{1,7})\b",
    re.IGNORECASE,
)
_VALOR_ROMANO = {"I": 1, "V": 5, "X": 10, "L": 50, "C": 100, "D": 500, "M": 1000}


def romano_para_int(s: str) -> int | None:
    """"XIV" -> 14. `None` se nao for romano valido (evita estragar sigla)."""
    s = s.upper()
    if not s or any(c not in _VALOR_ROMANO for c in s):
        return None
    total = 0
    anterior = 0
    for c in reversed(s):
        valor = _VALOR_ROMANO[c]
        total += -valor if valor < anterior else valor
        anterior = max(anterior, valor)
    # Volta e confere: so aceita a forma canonica. "IIII" e "VX" viram None em
    # vez de virar 4 e 5, porque provavelmente nao eram romanos pra comecar.
    return total if total and int_para_romano(total) == s else None


def int_para_romano(n: int) -> str:
    pares = (
        (1000, "M"), (900, "CM"), (500, "D"), (400, "CD"), (100, "C"),
        (90, "XC"), (50, "L"), (40, "XL"), (10, "X"), (9, "IX"), (5, "V"),
        (4, "IV"), (1, "I"),
    )
    saida = []
    for valor, letra in pares:
        while n >= valor:
            saida.append(letra)
            n -= valor
    return "".join(saida)


def por_extenso(n: int) -> str:
    """Cardinal em portugues, 0 a 999.999.999.

    Serve ano tambem: em portugues ano e lido como cardinal comum
    ("mil novecentos e setenta e cinco"), diferente do ingles.
    """
    if n < 0:
        return "menos " + por_extenso(-n)
    if n < 20:
        return _UNIDADES[n]
    if n < 100:
        dez, uni = divmod(n, 10)
        return _DEZENAS[dez] + (f" e {_UNIDADES[uni]}" if uni else "")
    if n < 1000:
        cem, resto = divmod(n, 100)
        if n == 100:
            return "cem"
        return _CENTENAS[cem] + (f" e {por_extenso(resto)}" if resto else "")
    if n < 1_000_000:
        mil, resto = divmod(n, 1000)
        cabeca = "mil" if mil == 1 else f"{por_extenso(mil)} mil"
        if not resto:
            return cabeca
        # "e" antes de resto pequeno ou redondo: "mil e vinte", "mil e cem";
        # mas "mil duzentos e trinta" (sem "e"). E a regra da lingua falada.
        ligacao = " e " if resto < 100 or resto % 100 == 0 else " "
        return cabeca + ligacao + por_extenso(resto)
    milhao, resto = divmod(n, 1_000_000)
    cabeca = "um milhao" if milhao == 1 else f"{por_extenso(milhao)} milhoes"
    return cabeca + (f" e {por_extenso(resto)}" if resto else "")


def ordinal_por_extenso(n: int, feminino: bool = False) -> str:
    """1 -> "primeiro". Acima de 10 devolve o cardinal: "vigesimo primeiro" e
    raro em prosa e facil de errar; o cardinal soa pior mas nunca esta errado.
    """
    if 1 <= n <= 10:
        palavra = _ORDINAIS[n]
        return palavra[:-1] + "a" if feminino else palavra
    return por_extenso(n)


# --------------------------------------------------------------------------- #
#  Dicionario de pronuncia
# --------------------------------------------------------------------------- #
def carregar_pronuncias(caminho: str) -> tuple[tuple[str, str], ...]:
    """`config/pronuncias.yaml` -> pares (regex de palavra, substituicao).

    Ausente ou invalido devolve vazio: o dicionario e uma melhoria, e um erro de
    digitacao dele nesse arquivo nao pode impedir o livro de ser lido.

    ## Le o disco TODA vez, de proposito

    Isto ja teve um `@lru_cache(maxsize=4)` pela string do caminho, e o caminho
    e a chave errada: o arquivo muda debaixo do processo o tempo todo, porque a
    tela de Ajustes reescreve este mesmo `pronuncias.yaml` a cada "Salvar".
    Resultado medido em 2026-09-27 — gravar funcionava (o disco mudava) e o app
    continuava usando a lista da PRIMEIRA leitura ate ser reiniciado. Ele apagou
    "padrinho", o arquivo ficou sem "padrinho", e a tela continuou mostrando e a
    voz continuou falando.

    A suite nao pegava porque cada teste usa um `tmp_path` novo: caminho
    diferente, cache frio, defeito invisivel. Um cache por caminho so mente
    quando o MESMO caminho e lido duas vezes com conteudos diferentes — que e
    exatamente o que o app faz e o que os testes nao faziam.

    Trocar a chave por (caminho, mtime, tamanho) resolveria e ainda deixaria uma
    fresta: no Windows o carimbo de tempo anda de ~15 ms em ~15 ms, entao duas
    gravacoes do mesmo tamanho dentro do mesmo tique ficariam indistinguiveis.
    Nao vale a fresta — **a leitura custa 0,45 ms** (medido neste arquivo) e
    acontece uma vez por livro aberto e uma por tela de Ajustes. Cache aqui
    economizava nada e podia mentir.
    """
    p = Path(caminho)
    if not p.exists():
        return ()
    try:
        import yaml

        with p.open("r", encoding="utf-8") as fh:
            dados = yaml.safe_load(fh)
    except Exception as erro:  # noqa: BLE001 - YAML dele, editado a mao
        log.warning("pronuncias.yaml ignorado (%s)", erro)
        return ()

    if not isinstance(dados, dict):
        return ()
    palavras = dados.get("palavras") or dados
    if not isinstance(palavras, dict):
        return ()
    return tuple((str(k), str(v)) for k, v in palavras.items() if k and v)


def aplicar_pronuncias(texto: str, pares: tuple[tuple[str, str], ...]) -> str:
    """Troca cada palavra pela pronuncia dela, sem interpretar nada.

    A substituicao entra como **funcao**, e nao como string, porque uma string
    de troca do `re.sub` e template: um `\\1` ou um `\\g` no valor levantaria
    `re.error` no meio do parse e o livro inteiro deixaria de abrir. E o arquivo
    onde isso mora e o `pronuncias.yaml`, editado a mao (e pela UI do M6) —
    exatamente o lugar onde a regra "o YAML dele nunca derruba o app" vale.
    """
    for palavra, fala in pares:
        texto = re.sub(
            rf"\b{re.escape(palavra)}\b",
            lambda _m, troca=fala: troca,
            texto,
            flags=re.IGNORECASE,
        )
    return texto


# --------------------------------------------------------------------------- #
#  A funcao publica
# --------------------------------------------------------------------------- #
def normalizar(texto: str, *, lang: str = "pt", pronuncias: tuple[tuple[str, str], ...] = ()) -> str:
    """`text` -> `speech`. Ver as duas regras no topo do modulo."""
    if not texto or not texto.strip():
        return texto

    t = texto
    if pronuncias:
        t = aplicar_pronuncias(t, pronuncias)

    t = _URL.sub(lambda m: m.group(1), t)
    t = _EMAIL.sub(lambda m: f"e-mail em {m.group(1)}", t)

    for padrao, troca in _MULTITOKEN:
        t = padrao.sub(troca, t)

    t = _expandir_abreviacoes(t, lang)
    t = _ROMANO_EM_TITULO.sub(_trocar_romano, t)

    if lang == "pt":
        t = _MILHAR.sub("", t)
        t = _PORCENTO.sub(lambda m: f"{por_extenso(int(m.group(1)))} por cento", t)
        t = _ORDINAL.sub(_trocar_ordinal, t)
        t = _NUMERO.sub(lambda m: por_extenso(int(m.group(0))), t)

    return re.sub(r" {2,}", " ", t).strip()


def _expandir_abreviacoes(texto: str, lang: str) -> str:
    tabela = _ABREVIACOES_EN if lang == "en" else _ABREVIACOES_PT

    def troca(m: re.Match[str]) -> str:
        return tabela.get(m.group(0).casefold(), m.group(0))

    return _TOKEN_ABREV.sub(troca, texto)


def _trocar_ordinal(m: re.Match[str]) -> str:
    feminino = m.group(0).rstrip().endswith("ª")
    return ordinal_por_extenso(int(m.group(1)), feminino)


def _trocar_romano(m: re.Match[str]) -> str:
    valor = romano_para_int(m.group(2))
    if valor is None:
        return m.group(0)
    return f"{m.group(1)} {por_extenso(valor)}"

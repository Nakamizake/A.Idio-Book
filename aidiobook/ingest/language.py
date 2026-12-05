"""Portugues ou ingles? — decidido por livro, corrigido por paragrafo.

O problema real nao e "detectar idioma": e **nao trocar de voz sem motivo**. Os
Classicos e os Capelinos do acervo dele tem citacao em ingles no meio do
portugues, epigrafe, nome de obra, palavra solta em italico. Um detector rodando
frase a frase troca a voz nessas horas, e o resultado e uma narracao que muda de
pessoa no meio do paragrafo e volta na frase seguinte.

A defesa e a mesma que um leitor humano usa: **o livro tem um idioma**. Trocar
exige evidencia forte, nao empate.

- `prior_do_livro` le uma amostra grande e fixa o idioma do livro.
- `idioma_do_paragrafo` so contraria o prior se o paragrafo tiver texto
  suficiente (`MIN_CHARS_OVERRIDE`) **e** a confianca passar de `MIN_CONFIANCA`.
  Paragrafo curto herda, sempre.

## Sobre o detector

O PLANO escolheu `lingua-language-detector` restrito a `{PORTUGUESE, ENGLISH}`.
Ele e bom e e a escolha certa quando esta instalado. Mas este modulo **funciona
sem ele**, por uma razao concreta: `ingest` inteiro e testado headless, e travar
a suite num pacote de ~100 MB pra distinguir duas linguas que qualquer lista de
palavras funcionais separa seria caro a toa.

O fallback conta palavras funcionais (`que`, `nao`, `com` contra `the`, `and`,
`of`) e caracteres exclusivos do portugues (`ç`, `ã`, `õ`). Para PT vs EN em
paragrafo de livro isso acerta praticamente sempre — o caso dificil de deteccao
de idioma e distinguir portugues de espanhol, e espanhol nao esta em jogo aqui.
"""

from __future__ import annotations

import logging
import re
from functools import lru_cache

log = logging.getLogger(__name__)

IDIOMAS = ("pt", "en")
PADRAO = "pt"

# Amostra pro prior do livro. 20k chars sao ~10 paginas: o suficiente pra que
# uma citacao longa em ingles nao domine, e barato o bastante pra rodar sempre.
CHARS_PRIOR = 20_000

# Um paragrafo menor que isto NAO pode contrariar o prior. E o numero que impede
# o flip-flop: "Yes, of course." tem 16 chars e viraria uma frase falada por
# outra voz no meio de um dialogo em portugues.
MIN_CHARS_OVERRIDE = 40
# ...e nem so de caractere vive a evidencia. Medido no Springer do acervo: 890
# frases de um livro INGLES sairam marcadas como portugues, e todas eram formula
# ou pontilhado de sumario —
#     "9.8 Torque . . . . . . . . . . . . . . . . . . . . ."
#     "A 1/4 A2 x + A2 y + A2 z 1/4 ..."
# Passam de 40 caracteres com folga e nao tem lingua nenhuma dentro. Deteccao de
# idioma precisa de PALAVRA, e o limiar de caractere nao percebia a diferenca.
MIN_PALAVRAS_OVERRIDE = 8
# Confianca minima pra contrariar o prior. Empate mantem o idioma do livro.
MIN_CONFIANCA = 0.65

_PALAVRAS = {
    # Com e sem acento de proposito: metade do acervo veio de OCR, e OCR de
    # livro dos anos 60 come acento com frequencia.
    "pt": {
        "de", "que", "nao", "não", "uma", "com", "por", "para", "como", "mas",
        "ele", "ela", "seu", "sua", "dos", "das", "seus", "isso", "mais",
        "quando", "muito", "ja", "já", "seja", "pelo", "seria", "foi", "era",
        "entao", "então", "ate", "até", "tambem", "também", "num", "numa",
        "aos", "nas", "nos", "sao", "são", "pela", "esse", "essa", "aquele",
    },
    "en": {
        "the", "and", "of", "to", "in", "that", "it", "is", "was", "for",
        "with", "as", "his", "her", "they", "this", "which", "from", "have",
        "but", "not", "are", "were", "their", "would", "there", "been", "what",
        "when", "who", "will", "one", "all", "she", "he", "had", "you",
    },
}

# Caracteres que praticamente so aparecem em portugues (dentro do par PT/EN).
_SO_PT = re.compile(r"[çãõáâêôàÇÃÕÁÂÊÔÀ]")
_TOKEN = re.compile(r"[^\W\d_]+", re.UNICODE)


def normalizar(codigo: str) -> str:
    """'pt-BR' / 'PORTUGUESE' / '' -> 'pt'. Fora do par PT/EN cai no padrao."""
    c = (codigo or "").strip().lower().replace("_", "-").split("-")[0]
    if c.startswith("port") or c == "pt":
        return "pt"
    if c.startswith("eng") or c == "en":
        return "en"
    return PADRAO if c not in IDIOMAS else c


@lru_cache(maxsize=1)
def _detector():  # noqa: ANN202 - o tipo vem de um pacote opcional
    """O `lingua` restrito a PT/EN, ou `None` se o pacote nao esta instalado."""
    try:
        from lingua import Language, LanguageDetectorBuilder
    except ImportError:
        log.debug("lingua nao instalado; usando o detector heuristico PT/EN")
        return None
    try:
        return (
            LanguageDetectorBuilder.from_languages(Language.PORTUGUESE, Language.ENGLISH)
            .with_preloaded_language_models()
            .build()
        )
    except Exception as erro:  # noqa: BLE001 - nunca vale derrubar o parse por isto
        log.warning("lingua falhou ao inicializar (%s); usando o heuristico", erro)
        return None


def detectar(texto: str) -> tuple[str, float]:
    """`(idioma, confianca 0..1)` de um trecho qualquer. Nunca levanta."""
    if not texto or not texto.strip():
        return PADRAO, 0.0

    detector = _detector()
    if detector is not None:
        try:
            valores = detector.compute_language_confidence_values(texto)
            if valores:
                melhor = valores[0]
                return normalizar(melhor.language.iso_code_639_1.name), float(melhor.value)
        except Exception as erro:  # noqa: BLE001
            log.debug("lingua falhou em um trecho (%s); caindo no heuristico", erro)

    return _heuristico(texto)


def _heuristico(texto: str) -> tuple[str, float]:
    """Palavras funcionais + acentuacao exclusiva. Ver o docstring do modulo."""
    tokens = [t.casefold() for t in _TOKEN.findall(texto)]
    if not tokens:
        return PADRAO, 0.0

    pt = sum(1 for t in tokens if t in _PALAVRAS["pt"])
    en = sum(1 for t in tokens if t in _PALAVRAS["en"])
    # Acento exclusivo do portugues vale por varias palavras funcionais: "ç" e
    # "ã" nao aparecem em ingles, entao uma ocorrencia ja e evidencia forte.
    pt += 2 * len(_SO_PT.findall(texto))

    total = pt + en
    if total == 0:
        # Nenhum sinal (nome proprio, numero, texto muito curto): sem opiniao.
        return PADRAO, 0.0
    if pt >= en:
        return "pt", pt / total
    return "en", en / total


def prior_do_livro(texto: str) -> str:
    """Idioma do livro a partir de uma amostra. E o default de todo paragrafo."""
    idioma, _ = detectar(texto[:CHARS_PRIOR])
    return idioma


def idioma_do_paragrafo(texto: str, prior: str) -> str:
    """Idioma de um paragrafo, so contrariando o prior com evidencia.

    Quatro portas em serie, e o paragrafo precisa passar em todas: tamanho
    minimo em caracteres, minimo em PALAVRAS, idioma diferente e confianca
    acima do limiar. Falhar em qualquer uma devolve o prior — que e o
    comportamento seguro, porque manter a voz e sempre menos estranho que
    troca-la sem motivo.
    """
    if len(texto.strip()) < MIN_CHARS_OVERRIDE:
        return prior
    if sum(1 for t in _TOKEN.findall(texto) if len(t) > 1) < MIN_PALAVRAS_OVERRIDE:
        return prior
    idioma, confianca = detectar(texto)
    if idioma == prior or confianca < MIN_CONFIANCA:
        return prior
    return idioma

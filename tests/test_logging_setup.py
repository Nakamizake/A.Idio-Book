"""O log e o unico instrumento de diagnostico na maquina dele.

Ele esta a quilometros daqui e nao e desenvolvedor: quando algo der errado, o
`aidiobook.log` e tudo o que vai existir. Um arquivo rotativo de 1 MB x 3 cheio
de aviso inofensivo e o mesmo que nao ter log — o erro de verdade sai pela outra
ponta antes de alguem poder ler.
"""

from __future__ import annotations

import logging

import pytest

from aidiobook.logging_setup import SemRuidoDoFonemizador


def registro(nome: str, msg: str, *args: object) -> logging.LogRecord:
    return logging.LogRecord(nome, logging.WARNING, __file__, 1, msg, args, None)


@pytest.mark.parametrize(
    "msg",
    [
        # As duas formas que o phonemizer emite (resumo e por linha).
        "words count mismatch on %s%% of the lines (%s/%s)",
        "words count mismatch on line %s (expected %s words but get %s)",
    ],
)
def test_o_aviso_de_contagem_de_palavras_e_calado(msg):
    """Medido em 1.500 frases reais: 12% das frases disparam isto.

    E o espeak acertando o portugues — `"para que"` vira uma palavra fonetica
    (`pˌaɾækj`, a elisao de "pra-que") e o travessao de fala nao gera fonema
    nenhum. Conferi a saida das duas familias: nada se perde, so a CONTAGEM
    diverge. O que se perde e o log, afogado.
    """
    assert not SemRuidoDoFonemizador().filter(registro("phonemizer", msg, 100.0, 1, 1))


def test_o_aviso_de_TROCA_DE_IDIOMA_sobrevive():
    """O contrapeso, e o motivo de isto ser um filtro e nao `setLevel(ERROR)`.

    Troca de idioma e o espeak decidindo ler uma palavra noutra lingua — sinal
    de qualidade de verdade, e justamente o que explicaria "essa palavra saiu
    esquisita". Calar o logger inteiro levaria os dois avisos juntos.
    """
    f = SemRuidoDoFonemizador()
    assert f.filter(
        registro("phonemizer", "%s utterances containing language switches on lines %s", 3, "1, 2")
    )
    assert f.filter(registro("phonemizer", 'extra phones may appear in the "%s" phoneset', "pt-br"))


def test_erro_nosso_nunca_e_filtrado():
    assert SemRuidoDoFonemizador().filter(
        registro("aidiobook.player.engine", "nao consegui abrir o dispositivo de audio")
    )


def test_o_filtro_fica_no_logger_do_phonemizer_e_nao_na_raiz():
    """No logger dele, pra valer mesmo se alguem instalar outro handler depois.

    `configurar()` e idempotente e a suite tambem instala handlers; preso a um
    handler nosso, o filtro sumiria no primeiro `basicConfig` de terceiro.
    """
    from aidiobook import logging_setup

    logging_setup._configurado = False
    try:
        logging_setup.configurar(console=False)
        filtros = logging.getLogger("phonemizer").filters
        assert any(isinstance(f, SemRuidoDoFonemizador) for f in filtros)
    finally:
        logging.getLogger("phonemizer").filters.clear()
        raiz = logging.getLogger()
        for h in list(raiz.handlers):
            raiz.removeHandler(h)
        logging_setup._configurado = False

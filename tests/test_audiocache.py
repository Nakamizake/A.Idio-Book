"""Testes do `player/audiocache.py`. Nada aqui abre alto-falante.

Dois defeitos que estes testes travam e que so apareceriam depois de horas de
uso: **retomada** (o render morre no meio de um capitulo de 40 min e recomeca do
zero) e **poda** (o cache come o disco dele em silencio, ou apaga justamente o
que custou mais caro pra gerar).
"""

from __future__ import annotations

import json

import numpy as np
import pytest

from aidiobook.player import audiocache
from aidiobook.player.audiocache import CacheDeAudio, Passo
from aidiobook.tts.base import para_int16

TAXA = 24000


def onda(segundos: float, freq: float = 220.0) -> np.ndarray:
    n = int(TAXA * segundos)
    return (0.4 * np.sin(2 * np.pi * freq * np.arange(n) / TAXA)).astype(np.float32)


@pytest.fixture
def cache(tmp_path) -> CacheDeAudio:
    c = CacheDeAudio(
        "livro123",
        chave_perfil="kokoro-pm_santa-1.00x-abcd1234",
        sample_rate=TAXA,
        parser_versao=1,
        raiz=tmp_path,
    )
    c.preparar(pausas={"frase": 120, "paragrafo": 400})
    return c


# --------------------------------------------------------------------------- #
#  Camada A: shards + indice
# --------------------------------------------------------------------------- #
def test_grava_e_le_a_mesma_frase(cache):
    audio = onda(0.5)
    with cache.abrir_capitulo(1) as e:
        e.gravar(7, audio)

    volta = cache.ler(1, 7)
    assert volta is not None
    assert len(volta) == len(audio)
    assert np.max(np.abs(volta - audio)) < 1e-3  # perda so do int16


def test_frase_que_nao_existe_devolve_none(cache):
    with cache.abrir_capitulo(1) as e:
        e.gravar(0, onda(0.1))
    assert cache.ler(1, 99) is None


def test_seek_e_por_ord_nao_por_posicao_no_arquivo(cache):
    """O `ord` e global e denso no livro; o capitulo 3 nao comeca em 0."""
    with cache.abrir_capitulo(3) as e:
        for ordem, dur in [(500, 0.2), (501, 0.4), (502, 0.1)]:
            e.gravar(ordem, onda(dur))

    do_meio = cache.ler(3, 501)
    assert len(do_meio) == pytest.approx(TAXA * 0.4, abs=2)


def test_capitulos_diferentes_nao_se_misturam(cache):
    with cache.abrir_capitulo(1) as e:
        e.gravar(0, onda(0.2))
    with cache.abrir_capitulo(2) as e:
        e.gravar(1, onda(0.3))
    assert cache.ler(1, 1) is None
    assert cache.ler(2, 0) is None


def test_o_indice_guarda_amostras_e_nao_bytes(cache):
    with cache.abrir_capitulo(1) as e:
        e.gravar(0, onda(1.0))
        trecho = e.gravar(1, onda(0.5))
    assert trecho.inicio == TAXA
    assert trecho.n == TAXA // 2
    assert trecho.offset_bytes == TAXA * 2


# --------------------------------------------------------------------------- #
#  Retomada — o motivo de o indice mandar no PCM
# --------------------------------------------------------------------------- #
def test_reabrir_ve_o_que_ja_esta_gravado(cache):
    with cache.abrir_capitulo(1) as e:
        e.gravar(0, onda(0.2))
        e.gravar(1, onda(0.2))

    with cache.abrir_capitulo(1) as e:
        assert e.ja_tem(0) and e.ja_tem(1)
        assert not e.ja_tem(2)
        e.gravar(2, onda(0.2))

    assert len(cache.indice(1)) == 3


def test_pcm_com_bytes_alem_do_indice_e_truncado(cache):
    """Queda de energia no meio da gravacao de uma frase.

    Sem o truncamento, a proxima frase seria gravada DEPOIS do lixo e todo o
    indice seguinte apontaria pro lugar errado — o capitulo inteiro sairia
    embaralhado, e so depois de horas de audio.
    """
    with cache.abrir_capitulo(1) as e:
        e.gravar(0, onda(0.2))

    pcm = cache.caminho / "cap0001.pcm"
    with pcm.open("ab") as fh:
        fh.write(para_int16(onda(0.3)).tobytes())  # meia frase, sem linha de indice

    with cache.abrir_capitulo(1) as e:
        e.gravar(1, onda(0.1))

    assert cache.ler(1, 0) is not None
    assert len(cache.ler(1, 1)) == pytest.approx(TAXA * 0.1, abs=2)
    assert pcm.stat().st_size == cache.indice(1).amostras * 2


def test_linha_de_indice_truncada_e_descartada(cache):
    """Queda no meio de escrever a linha do indice — o outro lado do mesmo caso."""
    with cache.abrir_capitulo(1) as e:
        e.gravar(0, onda(0.2))
        e.gravar(1, onda(0.2))

    idx = cache.caminho / "cap0001.idx.jsonl"
    texto = idx.read_text(encoding="utf-8")
    idx.write_text(texto[: -len('"n": 4800}\n')] + '{"o": 2, "s": 96', encoding="utf-8")

    lido = cache.indice(1)
    assert 0 in lido and 2 not in lido


def test_indice_de_capitulo_que_nunca_foi_renderizado_e_vazio(cache):
    assert len(cache.indice(42)) == 0


# --------------------------------------------------------------------------- #
#  Camada B: MP3
# --------------------------------------------------------------------------- #
def test_mp3_sai_com_a_duracao_das_frases_mais_as_pausas(cache):
    import soundfile as sf

    with cache.abrir_capitulo(1) as e:
        for ordem in range(3):
            e.gravar(ordem, onda(1.0))

    trilha = [Passo(0, 120), Passo(1, 120), Passo(2, 400)]
    destino = cache.escrever_mp3(1, trilha)

    info = sf.info(destino)
    esperado = 3.0 + (0.12 + 0.12 + 0.40)
    # O MP3 acrescenta padding de codec (~0,05 s); a tolerancia e por isso.
    assert info.duration == pytest.approx(esperado, abs=0.15)
    assert info.channels == 1
    assert info.samplerate == TAXA


def test_mp3_respeita_a_ordem_da_trilha_e_nao_a_do_arquivo(cache):
    """Um re-render parcial grava frases fora de ordem no `.pcm`."""
    import soundfile as sf

    with cache.abrir_capitulo(1) as e:
        e.gravar(1, onda(0.5, freq=880))  # a segunda frase foi gravada primeiro
        e.gravar(0, onda(2.0, freq=220))

    destino = cache.escrever_mp3(1, [Passo(0, 0), Passo(1, 0)])
    audio, _ = sf.read(destino, dtype="float32")
    # Os primeiros 2 s tem que ser a frase LONGA (ord 0), nao a curta.
    assert np.mean(np.abs(audio[: TAXA])) > np.mean(np.abs(audio[int(TAXA * 2.2) :]))


def test_frase_faltando_no_cache_nao_aborta_o_capitulo(cache, caplog):
    """Perder uma frase e ruim; perder as outras 500 e pior."""
    with cache.abrir_capitulo(1) as e:
        e.gravar(0, onda(0.5))
        e.gravar(2, onda(0.5))

    with caplog.at_level("WARNING"):
        destino = cache.escrever_mp3(1, [Passo(0, 0), Passo(1, 0), Passo(2, 0)])
    assert destino.exists()
    assert "1 frases sem audio" in caplog.text


def test_mp3_e_gravado_por_arquivo_temporario(cache):
    """Interromper no meio nao pode deixar um MP3 pela metade parecendo pronto."""
    with cache.abrir_capitulo(1) as e:
        e.gravar(0, onda(0.3))
    cache.escrever_mp3(1, [Passo(0, 0)])
    assert cache.tem_mp3(1)
    assert not list(cache.caminho.glob("*.tmp"))


def test_mp3_mono_48kbps_cabe_no_orcamento_do_plano(cache):
    """~216 MB para um livro de 10 h — o numero do §5 do PLANO."""
    with cache.abrir_capitulo(1) as e:
        e.gravar(0, onda(10.0))
    destino = cache.escrever_mp3(1, [Passo(0, 0)])
    kbps = destino.stat().st_size * 8 / 10 / 1000
    assert 40 <= kbps <= 60


def test_descartar_pcm_deixa_o_mp3(cache):
    """Camada B completa -> camada A descartada (§5)."""
    with cache.abrir_capitulo(1) as e:
        e.gravar(0, onda(1.0))
    cache.escrever_mp3(1, [Passo(0, 0)])

    liberado = cache.descartar_pcm(1)
    assert liberado > 0
    assert cache.tem_mp3(1)
    assert cache.ler(1, 0) is None


# --------------------------------------------------------------------------- #
#  Identidade do cache
# --------------------------------------------------------------------------- #
def test_perfis_diferentes_nao_compartilham_pasta(tmp_path):
    a = CacheDeAudio("l", chave_perfil="kokoro-pm_santa-1.00x-aaa", sample_rate=TAXA, parser_versao=1, raiz=tmp_path)
    b = CacheDeAudio("l", chave_perfil="kokoro-pm_alex-1.00x-bbb", sample_rate=TAXA, parser_versao=1, raiz=tmp_path)
    assert a.caminho != b.caminho


def test_versao_do_parser_entra_no_caminho(tmp_path):
    """Se o cleaner mudar, os `ord` mudam de lugar e o indice mentiria."""
    a = CacheDeAudio("l", chave_perfil="k", sample_rate=TAXA, parser_versao=1, raiz=tmp_path)
    b = CacheDeAudio("l", chave_perfil="k", sample_rate=TAXA, parser_versao=2, raiz=tmp_path)
    assert a.caminho != b.caminho


def test_manifesto_diz_com_que_voz_aquilo_foi_gerado(tmp_path):
    c = CacheDeAudio(
        "l",
        chave_perfil="k",
        sample_rate=TAXA,
        parser_versao=1,
        raiz=tmp_path,
        descricao={"titulo": "Saga dos Capelinos"},
    )
    c.preparar(pausas={"frase": 120, "paragrafo": 400})
    dados = json.loads(c.manifesto.read_text(encoding="utf-8"))
    assert dados["titulo"] == "Saga dos Capelinos"
    assert dados["pausas_ms"]["paragrafo"] == 400
    assert dados["sample_rate"] == TAXA


def test_preparar_duas_vezes_nao_quebra(cache):
    cache.preparar()
    cache.preparar()
    assert cache.manifesto.exists()


# --------------------------------------------------------------------------- #
#  Poda (cache.limite_gb)
# --------------------------------------------------------------------------- #
@pytest.fixture
def gb_pequeno(monkeypatch):
    """1 'GB' = 1 KB durante o teste.

    Escrever gigabytes de verdade so pra conferir a ORDEM da poda tornaria a
    suite inutilizavel — e a ordem e o que importa aqui, nao a aritmetica.
    """
    monkeypatch.setattr(audiocache, "BYTES_POR_GB", 1024)


def escrever(p, n_bytes: int) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(b"\0" * n_bytes)


def test_poda_nao_faz_nada_se_couber_no_limite(tmp_path, gb_pequeno):
    escrever(tmp_path / "l/perfil/cap0001.pcm", 100)
    resultado = audiocache.podar(1, raiz=tmp_path)
    assert resultado.liberado_bytes == 0
    assert (tmp_path / "l/perfil/cap0001.pcm").exists()


def test_poda_come_primeiro_o_pcm_que_ja_tem_mp3(tmp_path, gb_pequeno):
    """Custa zero: o MP3 toca igual e faz seek igual."""
    escrever(tmp_path / "l/p/cap0001.pcm", 3000)
    escrever(tmp_path / "l/p/cap0001.idx.jsonl", 50)
    escrever(tmp_path / "l/p/cap0001.mp3", 50)
    escrever(tmp_path / "l/p/cap0002.pcm", 1000)  # sem MP3

    audiocache.podar(2, raiz=tmp_path)
    assert not (tmp_path / "l/p/cap0001.pcm").exists()
    assert not (tmp_path / "l/p/cap0001.idx.jsonl").exists()  # o indice vai junto
    assert (tmp_path / "l/p/cap0001.mp3").exists()
    assert (tmp_path / "l/p/cap0002.pcm").exists()  # re-sintetizar e o mais caro


def test_poda_so_toca_no_pcm_sem_mp3_em_ultimo_caso(tmp_path, gb_pequeno):
    escrever(tmp_path / "l/p/cap0001.pcm", 5000)
    audiocache.podar(1, raiz=tmp_path)
    assert not (tmp_path / "l/p/cap0001.pcm").exists()


def test_poda_de_cache_inexistente_nao_quebra(tmp_path, gb_pequeno):
    assert audiocache.podar(1, raiz=tmp_path / "nao_existe").liberado_bytes == 0


ID_A = "a" * 64  # book_id tem forma fixa: SHA-256 hex (ver library/scanner.py)
ID_B = "b" * 64


def test_limpar_livro_apaga_todas_as_vozes_dele(tmp_path):
    escrever(tmp_path / f"{ID_A}/kokoro-santa/cap0001.pcm", 100)
    escrever(tmp_path / f"{ID_A}/kokoro-alex/cap0001.pcm", 100)
    escrever(tmp_path / f"{ID_B}/kokoro-santa/cap0001.pcm", 100)

    liberado = audiocache.limpar_livro(ID_A, raiz=tmp_path)
    assert liberado == 200
    assert not (tmp_path / ID_A).exists()
    assert (tmp_path / ID_B).exists()


def test_limpar_livro_que_nunca_foi_renderizado(tmp_path):
    assert audiocache.limpar_livro("c" * 64, raiz=tmp_path) == 0


@pytest.mark.parametrize(
    "book_id",
    ["", "..", "../parse", r"..\parse", "l", ID_A + "x", "A" * 64, "a" * 63],
)
def test_limpar_livro_recusa_book_id_que_nao_e_sha256(tmp_path, book_id):
    """O `rmtree` so pode cair na pasta de UM livro.

    Vale principalmente para o M6: ali o `book_id` vem de uma requisicao, e
    `../parse` levaria junto o cache de parse — que para livro OCRado e a
    unica copia do texto.
    """
    escrever(tmp_path / f"{ID_A}/kokoro-santa/cap0001.pcm", 100)
    escrever(tmp_path / "parse/livro.json.gz", 100)

    assert audiocache.limpar_livro(book_id, raiz=tmp_path) == 0
    assert (tmp_path / f"{ID_A}/kokoro-santa/cap0001.pcm").exists()
    assert (tmp_path / "parse/livro.json.gz").exists()

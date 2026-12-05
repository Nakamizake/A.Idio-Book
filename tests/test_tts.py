"""Testes do `tts/`. Nenhum carrega modelo nem abre alto-falante.

O que da pra testar headless aqui e justamente o que mais quebra em producao:
o roteamento de voz por idioma, o teto de threads, o fallback de provider e o
descarregamento por ociosidade. A qualidade da voz nao se testa com assert —
isso foi o bake-off do M1, feito no ouvido.
"""

from __future__ import annotations

import json
import os
import time

import numpy as np
import pytest

from aidiobook.settings import Config, VozDeIdioma
from aidiobook.tts import base, registry, resources


# --------------------------------------------------------------------------- #
#  base: audio puro
# --------------------------------------------------------------------------- #
def onda(n: int, amplitude: float = 0.5) -> np.ndarray:
    return (amplitude * np.sin(np.linspace(0, 40, n))).astype(np.float32)


def test_aparar_silencio_corta_as_duas_pontas():
    miolo = onda(4000)
    audio = np.concatenate([np.zeros(2000, dtype=np.float32), miolo, np.zeros(3000, dtype=np.float32)])
    aparado = base.aparar_silencio(audio)
    assert len(aparado) < len(audio)
    assert abs(aparado[0]) > 1e-3
    assert abs(aparado[-1]) > 1e-3


def test_aparar_silencio_de_audio_todo_silencioso_nao_devolve_vazio():
    """n_samples=0 no indice o player leria como 'o capitulo acabou'."""
    aparado = base.aparar_silencio(np.zeros(5000, dtype=np.float32))
    assert len(aparado) == base.MIN_AMOSTRAS


def test_aparar_silencio_e_idempotente():
    """O Kokoro ja apara por conta propria; aplicar de novo nao pode comer nada."""
    audio = np.concatenate([np.zeros(500, dtype=np.float32), onda(3000)])
    uma = base.aparar_silencio(audio)
    duas = base.aparar_silencio(uma)
    assert len(uma) == len(duas)


def test_aparar_silencio_de_array_vazio():
    assert len(base.aparar_silencio(np.zeros(0, dtype=np.float32))) == 0


def test_silencio_tem_a_duracao_pedida():
    assert len(base.silencio(400, 24000)) == 9600
    assert len(base.silencio(0, 24000)) == 0


def test_int16_ida_e_volta_preserva_o_sinal():
    original = onda(1000)
    volta = base.de_int16(base.para_int16(original))
    assert np.max(np.abs(volta - original)) < 1e-3


def test_int16_clipa_em_vez_de_dar_a_volta():
    """Sem clip, um pico acima de 1.0 vira estalo: o int16 estoura pro negativo."""
    estourado = np.array([1.5, -1.8, 0.0], dtype=np.float32)
    convertido = base.para_int16(estourado)
    assert convertido[0] > 32000
    assert convertido[1] < -32000


def test_reamostrar_muda_o_numero_de_amostras_na_proporcao():
    audio = onda(22050)
    saida = base.reamostrar(audio, 22050, 24000)
    assert len(saida) == 24000


def test_reamostrar_para_a_mesma_taxa_nao_toca_no_audio():
    audio = onda(1000)
    assert base.reamostrar(audio, 24000, 24000) is audio


def test_fala_calcula_a_duracao():
    f = base.Fala(np.zeros(48000, dtype=np.float32), 24000)
    assert f.segundos == pytest.approx(2.0)
    assert not f.vazia
    assert base.Fala(np.zeros(0, dtype=np.float32), 24000).vazia


# --------------------------------------------------------------------------- #
#  resources: a restricao no. 2
# --------------------------------------------------------------------------- #
def test_opcoes_de_sessao_poem_o_teto_de_threads():
    so = resources.opcoes_sessao(4)
    assert so.intra_op_num_threads == 4
    assert so.inter_op_num_threads == 1


def test_teto_de_threads_nunca_e_zero():
    """threads: 0 no YAML significaria 'o ORT decide', que e todos os nucleos."""
    assert resources.opcoes_sessao(0).intra_op_num_threads == 1


def test_provider_cpu_e_so_cpu():
    assert resources.provedores("cpu") == [resources.PROVIDER_CPU]


def test_dml_indisponivel_cai_pra_cpu_sem_quebrar(monkeypatch):
    """Wheel sem DirectML nao pode virar 'o app nao abre'."""
    import onnxruntime as ort

    monkeypatch.setattr(ort, "get_available_providers", lambda: [resources.PROVIDER_CPU])
    assert resources.provedores("dml") == [resources.PROVIDER_CPU]


def test_dml_disponivel_mantem_cpu_como_fallback_por_operador(monkeypatch):
    import onnxruntime as ort

    monkeypatch.setattr(
        ort,
        "get_available_providers",
        lambda: [resources.PROVIDER_DML, resources.PROVIDER_CPU],
    )
    assert resources.provedores("dml") == [resources.PROVIDER_DML, resources.PROVIDER_CPU]


def test_fixar_ambiente_respeita_o_que_ele_ja_exportou(monkeypatch):
    monkeypatch.setenv("OMP_NUM_THREADS", "12")
    resources.fixar_ambiente(4)
    assert os.environ["OMP_NUM_THREADS"] == "12"


def test_prioridade_normal_nao_mexe_no_processo():
    assert resources.aplicar_prioridade("normal") is False


# --------------------------------------------------------------------------- #
#  registry: roteamento por idioma, com um engine de mentira
# --------------------------------------------------------------------------- #
class EngineFalso:
    """Implementa o Protocol sem carregar nada. Registra o que foi pedido."""

    def __init__(self, sample_rate: int = 24000, nome: str = "falso") -> None:
        self.sample_rate = sample_rate
        self.nome = nome
        self.chamadas: list[tuple[str, str, float, str]] = []
        self.descarregou = 0

    def sintetizar(self, texto, *, voz, velocidade, idioma="pt"):
        self.chamadas.append((texto, voz, velocidade, idioma))
        return base.Fala(onda(self.sample_rate // 2), self.sample_rate)

    def descarregar(self) -> None:
        self.descarregou += 1


@pytest.fixture
def cfg() -> Config:
    return Config()


def test_engine_falso_satisfaz_o_protocol():
    assert isinstance(EngineFalso(), base.TTSEngine)


def test_o_padrao_do_projeto_e_kokoro_pm_santa_em_portugues(cfg):
    escolha = registry.Sintetizador(cfg).escolher("pt")
    assert (escolha.engine, escolha.voz) == ("kokoro", "pm_santa")


def test_ingles_tem_velocidade_propria(cfg):
    """No M1 as vozes inglesas soaram corridas em 1.0 e as portuguesas nao."""
    s = registry.Sintetizador(cfg)
    assert s.escolher("en").velocidade == pytest.approx(0.9)
    assert s.escolher("pt").velocidade == pytest.approx(1.0)


def test_idioma_desconhecido_cai_no_portugues_em_vez_de_travar(cfg):
    """Uma citacao em frances no meio do livro nao pode parar a leitura."""
    assert registry.Sintetizador(cfg).escolher("fr").voz == "pm_santa"


def test_pt_br_e_pt_sao_o_mesmo_idioma(cfg):
    s = registry.Sintetizador(cfg)
    assert s.escolher("pt-BR") == s.escolher("pt")


def test_velocidade_forcada_vale_para_todos_os_idiomas(cfg):
    s = registry.Sintetizador(cfg, velocidade=1.5)
    assert s.escolher("pt").velocidade == 1.5
    assert s.escolher("en").velocidade == 1.5


def test_voz_forcada_puxa_o_engine_dela_do_catalogo(cfg):
    """`hfc_female` e Piper; pedir a voz sem trocar o engine daria erro de modelo."""
    s = registry.Sintetizador(cfg, idioma_principal="en", vozes={"en": "en_US-hfc_female-medium"})
    escolha = s.escolher("en")
    assert (escolha.engine, escolha.voz) == ("piper", "en_US-hfc_female-medium")


def test_voz_fora_do_catalogo_e_aceita_mas_avisa(cfg, caplog):
    s = registry.Sintetizador(cfg, vozes={"pt": "pm_inexistente"})
    with caplog.at_level("WARNING"):
        escolha = s.escolher("pt")
    assert escolha.voz == "pm_inexistente"
    assert "bake-off" in caplog.text


@pytest.mark.parametrize(
    "voz",
    ["../../../Startup/x", r"..\..\Startup\x", "..", ".", "-x", "pm/santa", "c:evil"],
)
def test_voz_forcada_com_nome_de_caminho_e_ignorada(cfg, caplog, voz):
    """Voz vira nome de pasta no cache — `..` escreveria fora do LOCALAPPDATA.

    Hoje so viria do `--voz`; no M6 vem de requisicao. A leitura segue com a
    voz do YAML: um nome invalido e erro de quem chamou, nao motivo pra parar
    o livro no meio.
    """
    s = registry.Sintetizador(cfg, vozes={"pt": voz})
    with caplog.at_level("WARNING"):
        escolha = s.escolher("pt")
    assert escolha.voz == "pm_santa"
    assert "invalido" in caplog.text
    assert ".." not in registry.Sintetizador(cfg, vozes={"pt": voz}).perfil(["pt"]).chave()


def test_voz_invalida_no_yaml_da_erro_em_vez_de_virar_pasta(cfg):
    """Sem voz forcada nao ha pra onde cair — melhor dizer do que inventar."""
    cfg.voz.por_idioma["pt"].voz = "../../parse"
    with pytest.raises(base.TTSIndisponivel, match="voice.yaml"):
        registry.Sintetizador(cfg)


def test_nome_seguro_aceita_as_vozes_de_verdade():
    for voz in ("pm_santa", "af_heart", "en_US-hfc_female-medium", "kokoro", "piper"):
        assert registry.nome_seguro(voz)


def test_kokoro_e_24k_sem_carregar_modelo(cfg):
    assert registry.taxa_nominal("kokoro", "pm_santa", cfg) == 24000


def test_taxa_do_piper_sai_do_json_ao_lado_do_modelo(cfg, tmp_path):
    (tmp_path / "v.onnx.json").write_text(json.dumps({"audio": {"sample_rate": 16000}}))
    cfg.voz.piper.pasta_modelos = str(tmp_path)
    assert registry.taxa_nominal("piper", "v", cfg) == 16000


def test_json_do_piper_ausente_nao_quebra(cfg, tmp_path):
    cfg.voz.piper.pasta_modelos = str(tmp_path)
    assert registry.taxa_nominal("piper", "sumida", cfg) == registry.TAXA_PIPER_PADRAO


def test_engine_desconhecido_no_yaml_da_erro_que_diz_o_que_fazer(cfg):
    with pytest.raises(base.TTSIndisponivel, match="voice.yaml"):
        registry.make_tts(cfg, engine="espeak_maluco")


def test_piper_sem_voz_e_recusado(cfg):
    """No Piper a voz E o modelo; construir sem voz nao significa nada."""
    with pytest.raises(base.TTSIndisponivel):
        registry.make_tts(cfg, engine="piper")


# --------------------------------------------------------------------------- #
#  registry: sintese roteada
# --------------------------------------------------------------------------- #
def test_frase_inglesa_num_livro_portugues_usa_a_voz_inglesa(cfg, monkeypatch):
    criados: dict[str, EngineFalso] = {}
    monkeypatch.setattr(
        registry, "make_tts", lambda _c, *, engine, voz="": criados.setdefault(
            f"{engine}:{voz}", EngineFalso(nome=f"{engine}:{voz}")
        )
    )
    s = registry.Sintetizador(cfg, idioma_principal="pt")
    s.falar("Bom dia.", idioma="pt")
    s.falar("Good morning.", idioma="en")

    motor = criados["kokoro:pm_santa"]
    assert [c[1] for c in motor.chamadas] == ["pm_santa", "af_heart"]
    assert [c[3] for c in motor.chamadas] == ["pt", "en"]


def test_audio_de_outra_taxa_chega_reamostrado_pra_taxa_do_cache(cfg, monkeypatch):
    """Um arquivo PCM tem UMA taxa: sem isto o indice do cache mentiria."""
    piper = EngineFalso(sample_rate=22050, nome="piper")
    kokoro = EngineFalso(sample_rate=24000, nome="kokoro")
    monkeypatch.setattr(
        registry,
        "make_tts",
        lambda _c, *, engine, voz="": piper if engine == "piper" else kokoro,
    )
    cfg.voz.por_idioma["en"] = VozDeIdioma(engine="piper", voz="en_US-hfc_female-medium")

    s = registry.Sintetizador(cfg, idioma_principal="pt")
    assert s.sample_rate == 24000
    fala = s.falar("Good morning.", idioma="en")
    assert fala.sample_rate == 24000
    assert len(fala.audio) == pytest.approx(24000 * (11025 / 22050), rel=0.01)


def test_engine_real_devolve_vazio_sem_carregar_modelo_nenhum(cfg):
    """Frase vazia sai antes do `_motor()` — de proposito, nos dois engines.

    E o que garante que um bloco so de pontuacao (resto de limpeza de PDF) nao
    custa 310 MB de carga pra devolver zero amostra.
    """
    from aidiobook.tts.kokoro_engine import KokoroEngine
    from aidiobook.tts.piper_engine import PiperEngine

    k = KokoroEngine(cfg.voz.kokoro, threads=1)
    p = PiperEngine(cfg.voz.piper, "inexistente", threads=1)
    assert k.sintetizar("  ", voz="pm_santa", velocidade=1.0).vazia
    assert p.sintetizar("", voz="inexistente", velocidade=1.0).vazia
    assert not k.carregado and not p.carregado


def test_uma_instancia_de_piper_por_voz(cfg, monkeypatch):
    """Kokoro serve todas as vozes com um modelo; Piper e um modelo por voz."""
    feitos: list[str] = []

    def contar(_c, *, engine, voz=""):
        feitos.append(f"{engine}:{voz}")
        return EngineFalso()

    monkeypatch.setattr(registry, "make_tts", contar)
    cfg.voz.por_idioma["pt"] = VozDeIdioma(engine="piper", voz="pt_BR-faber-medium")
    cfg.voz.por_idioma["en"] = VozDeIdioma(engine="piper", voz="en_US-hfc_female-medium")

    s = registry.Sintetizador(cfg, idioma_principal="pt")
    s.falar("oi", idioma="pt")
    s.falar("hi", idioma="en")
    s.falar("de novo", idioma="pt")
    assert feitos == ["piper:pt_BR-faber-medium", "piper:en_US-hfc_female-medium"]


def test_descarregar_solta_todos_os_engines(cfg, monkeypatch):
    motor = EngineFalso()
    monkeypatch.setattr(registry, "make_tts", lambda _c, **_k: motor)
    s = registry.Sintetizador(cfg)
    s.falar("oi", idioma="pt")
    s.descarregar()
    assert motor.descarregou == 1
    s.descarregar()  # idempotente: nao existe mais engine pra soltar
    assert motor.descarregou == 1


def test_vigia_descarrega_depois_do_tempo_configurado(cfg, monkeypatch):
    """O caso que interessa e aquele em que NAO ha proxima frase.

    Ele pausou o livro e foi abrir o Blender; se o descarregamento dependesse
    da proxima chamada, o modelo ficaria carregado pra sempre — e com
    `provider: dml` isso e VRAM presa.
    """
    motor = EngineFalso()
    monkeypatch.setattr(registry, "make_tts", lambda _c, **_k: motor)
    monkeypatch.setattr(registry, "INTERVALO_VIGIA_S", 0.01)
    cfg.desempenho.inferencia.descarregar_modelo_apos_min = 0.001  # ~60 ms

    s = registry.Sintetizador(cfg)
    s.falar("oi", idioma="pt")
    prazo = time.monotonic() + 3.0
    while motor.descarregou == 0 and time.monotonic() < prazo:
        time.sleep(0.02)
    s.fechar()
    assert motor.descarregou == 1


def test_vigia_desligado_com_zero_minutos(cfg, monkeypatch):
    motor = EngineFalso()
    monkeypatch.setattr(registry, "make_tts", lambda _c, **_k: motor)
    cfg.desempenho.inferencia.descarregar_modelo_apos_min = 0
    s = registry.Sintetizador(cfg)
    s.falar("oi", idioma="pt")
    assert s._vigia is None
    s.fechar()


# --------------------------------------------------------------------------- #
#  Perfil — a identidade do cache de audio
# --------------------------------------------------------------------------- #
def test_trocar_a_voz_troca_a_chave_do_cache(cfg):
    """Senao o livro trocaria de narrador no meio do capitulo."""
    a = registry.Sintetizador(cfg).perfil(["pt"])
    b = registry.Sintetizador(cfg, vozes={"pt": "pm_alex"}).perfil(["pt"])
    assert a.chave() != b.chave()


def test_trocar_a_velocidade_troca_a_chave_do_cache(cfg):
    a = registry.Sintetizador(cfg).perfil(["pt"])
    b = registry.Sintetizador(cfg, velocidade=1.5).perfil(["pt"])
    assert a.chave() != b.chave()


def test_trocar_so_a_voz_INGLESA_tambem_troca_a_chave(cfg):
    """A frase inglesa vai pro mesmo arquivo PCM que a portuguesa."""
    s = registry.Sintetizador(cfg, idioma_principal="pt")
    antes = s.perfil(["pt", "en"]).chave()
    cfg.voz.por_idioma["en"] = VozDeIdioma(engine="kokoro", voz="af_bella")
    depois = registry.Sintetizador(cfg, idioma_principal="pt").perfil(["pt", "en"]).chave()
    assert antes != depois


def test_a_chave_e_estavel_entre_chamadas(cfg):
    s = registry.Sintetizador(cfg)
    assert s.perfil(["pt", "en"]).chave() == s.perfil(["pt", "en"]).chave()


def test_a_chave_comeca_legivel(cfg):
    """Abrir %LOCALAPPDATA% e entender o que esta ali tem que ser possivel."""
    chave = registry.Sintetizador(cfg).perfil(["pt"]).chave()
    assert chave.startswith("kokoro-pm_santa-1.00x-")


def test_o_perfil_inclui_o_idioma_principal_mesmo_sem_pedir(cfg):
    perfil = registry.Sintetizador(cfg, idioma_principal="pt").perfil(["en"])
    assert {e.idioma for e in perfil.escolhas} == {"pt", "en"}
    assert perfil.principal.idioma == "pt"

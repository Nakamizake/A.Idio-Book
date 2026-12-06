"""O player segue a saida de audio padrao do sistema.

Sem alto-falante: o `sounddevice` e trocado por um falso que registra os
streams abertos e as reinicializacoes do PortAudio, e a "saida padrao" e uma
variavel que o teste troca. `conferir_padrao()` e chamado direto, no lugar da
thread vigia, pra nada depender de relogio.
"""

from __future__ import annotations

import sys
import types

import numpy as np
import pytest

from aidiobook.player import engine
from aidiobook.player import saida_do_sistema as sistema


class _Stream:
    def __init__(self, sd: _SdFalso, **kw) -> None:
        self.kw = kw
        self.tocando = False
        self.fechado = False
        sd.streams.append(self)

    def start(self) -> None:
        self.tocando = True

    def stop(self) -> None:
        self.tocando = False

    def close(self) -> None:
        self.fechado = True


class _SdFalso(types.ModuleType):
    def __init__(self) -> None:
        super().__init__("sounddevice")
        self.streams: list[_Stream] = []
        self.reinicios = 0
        self.falhar_abertura = 0

    def OutputStream(self, **kw) -> _Stream:  # noqa: N802 - nome da API real
        if self.falhar_abertura:
            self.falhar_abertura -= 1
            raise RuntimeError("dispositivo indisponivel")
        return _Stream(self, **kw)

    def _terminate(self) -> None:
        self.reinicios += 1

    def _initialize(self) -> None:
        pass


@pytest.fixture
def sd(monkeypatch: pytest.MonkeyPatch) -> _SdFalso:
    falso = _SdFalso()
    monkeypatch.setitem(sys.modules, "sounddevice", falso)
    # O PortAudio e global no processo; cada teste comeca "recem-importado".
    monkeypatch.setattr(engine, "_pa_conhece", None)
    monkeypatch.setattr(engine, "_pa_reiniciado", False)
    return falso


class _Sistema:
    def __init__(self, atual: str | None) -> None:
        self.atual = atual

    def __call__(self) -> str | None:
        return self.atual


def _abrir(disp: engine.DispositivoSounddevice, callback=None) -> None:
    disp.abrir(
        sample_rate=24000,
        blocksize=2400,
        callback=callback or (lambda n: np.zeros(n, dtype=np.float32)),
    )


def _dispositivo(sistema_: _Sistema, **kw) -> engine.DispositivoSounddevice:
    disp = engine.DispositivoSounddevice(padrao_do_sistema=sistema_, **kw)
    disp.VIGIAR_PADRAO_S = 3600  # a thread existe, mas quem confere e o teste
    return disp


def test_trocar_a_saida_do_windows_leva_o_livro_junto(sd: _SdFalso) -> None:
    saida = _Sistema("fone")
    disp = _dispositivo(saida)
    _abrir(disp, callback=lambda n: np.full(n, 0.5, dtype=np.float32))
    try:
        assert len(sd.streams) == 1 and sd.streams[0].kw["device"] is None
        assert sd.reinicios == 1  # o padrao pode ter mudado entre o boot e o play

        assert disp.conferir_padrao() is False  # nada mudou: nada se mexe
        assert len(sd.streams) == 1

        saida.atual = "alto-falante"
        assert disp.conferir_padrao() is True
        velho, novo = sd.streams
        assert velho.fechado and not velho.tocando
        assert novo.tocando and novo.kw["device"] is None
        assert sd.reinicios == 2  # sem reiniciar, o PortAudio abriria o fone de novo

        # O stream novo puxa do MESMO callback: o ring segue de onde estava.
        saida_placa = np.zeros((4, 1), dtype=np.float32)
        novo.kw["callback"](saida_placa, 4, None, None)
        assert saida_placa[:, 0].tolist() == [0.5] * 4
    finally:
        disp.fechar()


def test_dispositivo_ESCOLHIDO_nao_segue_o_sistema(sd: _SdFalso) -> None:
    saida = _Sistema("fone")
    disp = _dispositivo(saida, nome="Fone de estudio")
    _abrir(disp)
    try:
        assert sd.streams[0].kw["device"] == "Fone de estudio"
        assert sd.reinicios == 0
        saida.atual = "alto-falante"
        assert disp.conferir_padrao() is False
        assert len(sd.streams) == 1
    finally:
        disp.fechar()


def test_fechado_nao_reabre_quando_a_saida_muda(sd: _SdFalso) -> None:
    saida = _Sistema("fone")
    disp = _dispositivo(saida)
    _abrir(disp)
    disp.fechar()
    saida.atual = "alto-falante"
    assert disp.conferir_padrao() is False
    assert len(sd.streams) == 1 and sd.streams[0].fechado


def test_reabrir_depois_da_pausa_longa_ja_vai_pra_saida_nova(sd: _SdFalso) -> None:
    """O vigia do player fecha o stream depois de 30 s pausado. Se a saida
    mudou nesse meio tempo, o proximo play tem que reler a lista do PortAudio
    — senao abre o dispositivo velho e so corrige 1,5 s depois."""
    saida = _Sistema("fone")
    disp = _dispositivo(saida)
    _abrir(disp)
    disp.fechar()
    saida.atual = "alto-falante"
    _abrir(disp)
    try:
        assert sd.reinicios == 2
        assert len(sd.streams) == 2 and sd.streams[1].tocando
    finally:
        disp.fechar()


def test_sem_resposta_do_sistema_nada_muda(sd: _SdFalso) -> None:
    """`None` e "nao sei" (fora do Windows, ou o Core Audio falhou): toca no
    padrao do PortAudio como sempre tocou, sem reiniciar nada."""
    disp = _dispositivo(_Sistema(None))
    _abrir(disp)
    try:
        assert sd.reinicios == 0 and len(sd.streams) == 1
        assert disp.conferir_padrao() is False
    finally:
        disp.fechar()


def test_saida_nova_que_falha_ao_abrir_e_tentada_de_novo(sd: _SdFalso) -> None:
    """Um fone USB recem-ligado pode demorar a aceitar stream. Falhar uma vez
    nao pode deixar o livro mudo pra sempre."""
    saida = _Sistema("fone")
    disp = _dispositivo(saida)
    _abrir(disp)
    try:
        saida.atual = "usb"
        sd.falhar_abertura = 1
        assert disp.conferir_padrao() is False
        assert not disp.aberto
        assert disp.conferir_padrao() is True  # mesma saida, stream caido: tenta
        assert disp.aberto and sd.streams[-1].tocando
    finally:
        disp.fechar()


def test_fora_do_windows_a_pergunta_responde_nao_sei(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sistema.sys, "platform", "linux")
    assert sistema.id_da_saida_padrao() is None


def test_core_audio_que_falha_vira_nao_sei(monkeypatch: pytest.MonkeyPatch) -> None:
    def quebra() -> str:
        raise OSError("COM indisponivel")

    monkeypatch.setattr(sistema.sys, "platform", "win32")
    monkeypatch.setattr(sistema, "_ler_no_windows", quebra)
    assert sistema.id_da_saida_padrao() is None


@pytest.mark.skipif(sys.platform != "win32", reason="Core Audio so existe no Windows")
def test_no_windows_a_leitura_real_nao_levanta() -> None:
    # Numa maquina sem placa de som a resposta honesta e None; com placa, um id.
    atual = sistema.id_da_saida_padrao()
    assert atual is None or (isinstance(atual, str) and atual)
    assert sistema.id_da_saida_padrao() == atual  # estavel enquanto nao trocar

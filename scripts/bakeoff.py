"""Bake-off de vozes - o GATE do M1.

Sintetiza os MESMOS trechos (scripts/trechos/) com TODAS as vozes candidatas e
grava em saida/bakeoff/. Depois disso o trabalho nao e mais do computador:

    o criterio de aprovacao e "eu ouviria um livro inteiro nessa voz",
    em portugues, ouvido por uma pessoa.

Nenhum numero deste script aprova ou reprova uma voz. RTF e RAM so servem pra
descartar quem passar no ouvido mas nao couber na restricao no. 2 (nao
monopolizar a maquina) - e pra saber, ja, se o pre-render em lote e viavel.

Uso:
    .venv\\Scripts\\python.exe scripts\\bakeoff.py
    .venv\\Scripts\\python.exe scripts\\bakeoff.py --idioma pt --velocidade 1.25

Depois: abra saida/bakeoff/pt-epico/ e ouca os arquivos em sequencia.
"""

from __future__ import annotations

import argparse
import contextlib
import gc
import json
import os
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RAIZ))

from aidiobook.settings import load_config  # noqa: E402

CFG = load_config()
THREADS = max(1, CFG.desempenho.inferencia.threads)

# ANTES de importar onnxruntime (direta ou indiretamente). Algumas builds do
# onnxruntime e algumas das libs matematicas que ele carrega so leem estas
# variaveis no import; depois disso e tarde. As SessionOptions abaixo sao o
# controle de verdade - isto aqui e cinto e suspensorio.
os.environ.setdefault("OMP_NUM_THREADS", str(THREADS))
os.environ.setdefault("OPENBLAS_NUM_THREADS", str(THREADS))

import numpy as np  # noqa: E402
import onnxruntime as ort  # noqa: E402
import psutil  # noqa: E402
import soundfile as sf  # noqa: E402

DIR_TRECHOS = RAIZ / "scripts" / "trechos"
DIR_SAIDA = RAIZ / "saida" / "bakeoff"
DIR_MODELOS = RAIZ / "models" / "tts"


# --------------------------------------------------------------------------- #
#  Candidatos (PLANO.md secao 7)
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class Candidato:
    engine: str  # kokoro | piper
    voz: str
    idioma: str  # pt | en

    @property
    def rotulo(self) -> str:
        return f"{self.engine}-{self.voz}"


# O Kokoro so tem TRES vozes portuguesas no voices-v1.0.bin (pf_dora, pm_alex,
# pm_santa) contra 20+ americanas, e nao sao vozes treinadas separadamente: sao
# do mesmo modelo multilingue. E o principal motivo de o Piper estar na
# disputa mesmo sendo um modelo mais antigo.
CANDIDATOS = [
    Candidato("kokoro", "pf_dora", "pt"),
    Candidato("kokoro", "pm_alex", "pt"),
    Candidato("kokoro", "pm_santa", "pt"),
    Candidato("piper", "pt_BR-faber-medium", "pt"),
    Candidato("piper", "pt_BR-edresson-low", "pt"),
    Candidato("piper", "pt_BR-cadu-medium", "pt"),
    Candidato("piper", "pt_BR-jeff-medium", "pt"),
    Candidato("kokoro", "af_heart", "en"),
    Candidato("kokoro", "af_bella", "en"),
    Candidato("kokoro", "am_michael", "en"),
    Candidato("piper", "en_US-lessac-high", "en"),
    Candidato("piper", "en_US-ryan-high", "en"),
    Candidato("piper", "en_US-amy-medium", "en"),
    Candidato("piper", "en_US-hfc_female-medium", "en"),
]

# Codigo de idioma do espeak-ng, que os dois engines usam por baixo.
ESPEAK = {"pt": "pt-br", "en": "en-us"}


# --------------------------------------------------------------------------- #
#  Medicao
# --------------------------------------------------------------------------- #
class PicoDeRAM:
    """Amostra o RSS do processo numa thread ate ser parado.

    Medir so no fim nao serve: o pico acontece DURANTE a inferencia e o
    onnxruntime ja devolveu os buffers quando `create()` retorna.
    """

    def __init__(self, intervalo: float = 0.05) -> None:
        self._proc = psutil.Process()
        self._intervalo = intervalo
        self._parar = threading.Event()
        self._thread: threading.Thread | None = None
        self.pico_mb = 0.0

    def __enter__(self) -> PicoDeRAM:
        self.pico_mb = self._proc.memory_info().rss / 1024 / 1024
        self._thread = threading.Thread(target=self._amostrar, daemon=True)
        self._thread.start()
        return self

    def _amostrar(self) -> None:
        while not self._parar.wait(self._intervalo):
            try:
                mb = self._proc.memory_info().rss / 1024 / 1024
            except psutil.Error:
                return
            if mb > self.pico_mb:
                self.pico_mb = mb

    def __exit__(self, *_exc: object) -> None:
        self._parar.set()
        if self._thread:
            self._thread.join(timeout=1.0)


def _opcoes_sessao() -> ort.SessionOptions:
    """SessionOptions com o teto de threads de performance.yaml.

    Sem isto o onnxruntime abre uma thread por nucleo. Numa maquina que esta
    renderizando no Blender ao mesmo tempo isso e exatamente o comportamento
    que a restricao no. 2 do projeto proibe - e mediria um RTF que o app real
    nunca vai ter.
    """
    so = ort.SessionOptions()
    so.intra_op_num_threads = THREADS
    so.inter_op_num_threads = 1
    return so


# --------------------------------------------------------------------------- #
#  Engines
# --------------------------------------------------------------------------- #
def _carregar_kokoro():
    from kokoro_onnx import Kokoro

    sessao = ort.InferenceSession(
        str(DIR_MODELOS / "kokoro-v1.0.onnx"),
        sess_options=_opcoes_sessao(),
        providers=["CPUExecutionProvider"],
    )
    return Kokoro.from_session(sessao, str(DIR_MODELOS / "voices-v1.0.bin"))


def _carregar_piper(voz: str):
    from piper import PiperVoice
    from piper.config import PiperConfig

    modelo = DIR_MODELOS / f"{voz}.onnx"
    with (DIR_MODELOS / f"{voz}.onnx.json").open("r", encoding="utf-8") as fh:
        conf = PiperConfig.from_dict(json.load(fh))

    # PiperVoice.load() cria a InferenceSession com um SessionOptions() vazio,
    # sem jeito de passar o teto de threads. Como PiperVoice e um dataclass,
    # montamos a sessao aqui. O M4 vai precisar da mesma manobra.
    return PiperVoice(
        config=conf,
        session=ort.InferenceSession(
            str(modelo),
            sess_options=_opcoes_sessao(),
            providers=["CPUExecutionProvider"],
        ),
    )


def _sintetizar_kokoro(engine, texto: str, voz: str, idioma: str, velocidade: float):
    amostras, taxa = engine.create(texto, voice=voz, speed=velocidade, lang=ESPEAK[idioma])
    return np.asarray(amostras, dtype=np.float32), taxa


def _sintetizar_piper(engine, texto: str, velocidade: float):
    from piper import SynthesisConfig

    # length_scale e o INVERSO da velocidade: 2.0 = metade da velocidade.
    conf = SynthesisConfig(
        length_scale=1.0 / velocidade,
        noise_scale=CFG.voz.piper.ruido,
        noise_w_scale=CFG.voz.piper.ruido_w,
    )
    pedacos = [ch.audio_int16_array for ch in engine.synthesize(texto, syn_config=conf)]
    if not pedacos:
        return np.zeros(0, dtype=np.float32), engine.config.sample_rate
    inteiro = np.concatenate(pedacos).astype(np.float32) / 32768.0
    return inteiro, engine.config.sample_rate


# --------------------------------------------------------------------------- #
@dataclass
class Resultado:
    candidato: Candidato
    segundos_audio: float = 0.0
    segundos_sintese: float = 0.0
    ram_pico_mb: float = 0.0
    ram_base_mb: float = 0.0
    erro: str = ""

    @property
    def rtf(self) -> float:
        """Real-Time Factor: < 1 = sintetiza mais rapido do que toca."""
        return self.segundos_sintese / self.segundos_audio if self.segundos_audio else 0.0

    @property
    def ram_mb(self) -> float:
        return max(0.0, self.ram_pico_mb - self.ram_base_mb)


# Til combinante (U+0303). O espeak-ng representa vogal nasal do portugues como
# vogal + este diacritico; voz cujo mapa de fonemas nao o tem descarta o simbolo
# e narra "nao", "mao", "coracao" desnasalizados.
TIL_NASAL = "̃"


def _observacao(cand: Candidato) -> str:
    """Defeito conhecido detectavel no proprio modelo, sem precisar ouvir."""
    if cand.engine != "piper":
        return ""
    conf = DIR_MODELOS / f"{cand.voz}.onnx.json"
    if not conf.exists():
        return ""
    with conf.open("r", encoding="utf-8") as fh:
        mapa = json.load(fh).get("phoneme_id_map", {})
    if cand.idioma == "pt" and TIL_NASAL not in mapa:
        return "**sem til nasal no mapa de fonemas** - vogal nasal sai desnasalizada"
    return ""


def _ler_trechos(idiomas: set[str]) -> list[tuple[str, str, str]]:
    """[(nome, idioma, texto)] a partir de scripts/trechos/{idioma}-{nome}.txt."""
    achados = []
    for arquivo in sorted(DIR_TRECHOS.glob("*.txt")):
        idioma = arquivo.stem.split("-", 1)[0]
        if idioma in idiomas:
            achados.append((arquivo.stem, idioma, arquivo.read_text(encoding="utf-8").strip()))
    return achados


def rodar(idiomas: set[str], velocidade: float) -> list[Resultado]:
    trechos = _ler_trechos(idiomas)
    if not trechos:
        raise SystemExit(f"nenhum trecho em {DIR_TRECHOS} para os idiomas {sorted(idiomas)}")

    for nome, _, _ in trechos:
        (DIR_SAIDA / nome).mkdir(parents=True, exist_ok=True)

    kokoro = None
    resultados: list[Resultado] = []

    for cand in [c for c in CANDIDATOS if c.idioma in idiomas]:
        res = Resultado(cand)
        meus = [t for t in trechos if t[1] == cand.idioma]
        print(f"  {cand.rotulo:<30}", end="", flush=True)

        try:
            base_mb = psutil.Process().memory_info().rss / 1024 / 1024
            with PicoDeRAM() as pico:
                if cand.engine == "kokoro":
                    # Um modelo so pra todas as vozes do Kokoro - recarregar
                    # 310 MB por voz seria so desperdicio.
                    if kokoro is None:
                        kokoro = _carregar_kokoro()
                        base_mb = psutil.Process().memory_info().rss / 1024 / 1024
                    engine = kokoro
                else:
                    engine = _carregar_piper(cand.voz)
                    base_mb = psutil.Process().memory_info().rss / 1024 / 1024

                for nome, _, texto in meus:
                    inicio = time.perf_counter()
                    if cand.engine == "kokoro":
                        audio, taxa = _sintetizar_kokoro(
                            engine, texto, cand.voz, cand.idioma, velocidade
                        )
                    else:
                        audio, taxa = _sintetizar_piper(engine, texto, velocidade)
                    res.segundos_sintese += time.perf_counter() - inicio
                    res.segundos_audio += len(audio) / taxa
                    sf.write(DIR_SAIDA / nome / f"{cand.rotulo}.wav", audio, taxa)

            res.ram_base_mb = base_mb
            res.ram_pico_mb = pico.pico_mb
            print(f"  RTF {res.rtf:.3f}   RAM +{res.ram_mb:.0f} MB   ({res.segundos_audio:.1f}s audio)")

        except Exception as exc:  # noqa: BLE001 - uma voz quebrada nao derruba o lote
            res.erro = f"{type(exc).__name__}: {exc}"
            print(f"  FALHOU  {res.erro}")

        if cand.engine == "piper":
            del engine
            gc.collect()

        resultados.append(res)

    return resultados


def escrever_resumo(resultados: list[Resultado], velocidade: float) -> Path:
    destino = DIR_SAIDA / "RESUMO.md"
    linhas = [
        "# Bake-off de vozes (M1)",
        "",
        f"velocidade {velocidade}x | teto de {THREADS} threads (performance.yaml) | CPU",
        "",
        "RTF = segundos de CPU por segundo de audio. **Abaixo de 1.0 sintetiza mais",
        "rapido do que toca**; abaixo de ~0.3 sobra folga pro pre-render em lote.",
        "RAM e o pico acima da linha de base do processo, ja com o modelo carregado.",
        "",
        "> Cuidado ao comparar a RAM de duas vozes do MESMO engine: o onnxruntime nao",
        "> devolve a arena que alocou, entao a primeira voz da rodada paga sozinha o",
        "> custo e as seguintes aparecem quase de graca. O numero util e o **maior**",
        "> de cada engine, nao a media.",
        "",
        "> O RTF tambem oscila ate 3x entre rodadas: o processo roda em prioridade",
        "> abaixo do normal (de proposito - e como o app vai rodar), entao qualquer",
        "> coisa aberta na maquina o empurra pra tras. Leia a **ordem de grandeza**,",
        "> nao o terceiro decimal. A distancia Piper vs. Kokoro se manteve em todas",
        "> as rodadas; a diferenca entre duas vozes Piper, nao.",
        "",
        "| voz | idioma | RTF | RAM | obs |",
        "|---|---|---|---|---|",
    ]
    for r in sorted(resultados, key=lambda x: (x.candidato.idioma, x.rtf or 9e9)):
        if r.erro:
            linhas.append(f"| {r.candidato.rotulo} | {r.candidato.idioma} | - | - | FALHOU: {r.erro} |")
        else:
            linhas.append(
                f"| {r.candidato.rotulo} | {r.candidato.idioma} | "
                f"{r.rtf:.3f} | {r.ram_mb:.0f} MB | {_observacao(r.candidato)} |"
            )
    linhas += [
        "",
        "## A decisao",
        "",
        "Estes numeros NAO escolhem a voz. Abra as pastas de cada trecho, ouca cada",
        "arquivo inteiro e responda uma pergunta so:",
        "",
        "> eu ouviria um livro inteiro nessa voz?",
        "",
        "O peso e o **portugues**. Ingles bom com portugues ruim e reprovado.",
        "",
        "O que costuma reprovar uma voz e nao aparece em nenhuma metrica:",
        "",
        "- nome proprio inventado saindo errado (Nimrud, Antasurra, Shurupak);",
        "- fala em travessao lida com entonacao de narracao;",
        "- respiracao/chiado que passa despercebido em 30 s e enlouquece em 3 h;",
        "- entonacao que sobe no fim de toda frase afirmativa;",
        "- ritmo bom demais, sem variacao - cansa mais rapido que voz feia.",
        "",
        "Escolhida a voz, anote em `config/voice.yaml` (`por_idioma`) e o M1 fecha.",
    ]
    destino.write_text("\n".join(linhas) + "\n", encoding="utf-8")
    return destino


def main() -> None:
    p = argparse.ArgumentParser(description="Bake-off de vozes do A.Idio Book (M1)")
    p.add_argument("--idioma", choices=["pt", "en", "todos"], default="todos")
    p.add_argument("--velocidade", type=float, default=1.0)
    args = p.parse_args()

    idiomas = {"pt", "en"} if args.idioma == "todos" else {args.idioma}

    # O app roda abaixo do normal pra sair da frente do Blender dele; o
    # bake-off mede nas mesmas condicoes. AttributeError = nao-Windows.
    with contextlib.suppress(AttributeError, psutil.Error):
        psutil.Process().nice(psutil.BELOW_NORMAL_PRIORITY_CLASS)

    print(f"\nbake-off | {sorted(idiomas)} | velocidade {args.velocidade}x | {THREADS} threads\n")
    resultados = rodar(idiomas, args.velocidade)
    resumo = escrever_resumo(resultados, args.velocidade)

    falhas = [r for r in resultados if r.erro]
    print(f"\n{len(resultados) - len(falhas)}/{len(resultados)} vozes geradas em {DIR_SAIDA}")
    print(f"resumo: {resumo}")
    print('\nAgora e ouvir. Criterio: "eu ouviria um livro inteiro nessa voz", em portugues.')


if __name__ == "__main__":
    main()

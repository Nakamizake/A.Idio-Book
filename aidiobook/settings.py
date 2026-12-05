"""Carregamento e validacao das configuracoes do A.Idio Book.

Os tres YAMLs de `config/` viram objetos pydantic v2 validados. O padrao vem da
LucyChan (`lucy/settings.py`) e tem duas regras que NAO sao estilo:

1. Toda classe herda de `_Base` (`extra="ignore"`) -> chave desconhecida no YAML
   e ignorada em vez de derrubar o app.
2. **Todo campo tem default** -> YAML incompleto, corrompido ou ausente nunca
   impede o app de abrir.

Quem vai usar isto e um nao-desenvolvedor que recebe um instalador. "Falhar
gracioso" nao e educado: e requisito. A pior config possivel tem que virar
"abriu com os defaults", nunca "nao abre".

Uso:
    from aidiobook.settings import load_config
    cfg = load_config()
    cfg.voz.para_idioma("pt").engine     # -> 'kokoro'
    cfg.voz.velocidade_para("en")        # -> 0.9 (override de idioma)
    cfg.voz.catalogo_de("pt")            # -> as vozes aprovadas no M1
    cfg.desempenho.inferencia.threads    # -> 4
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, ConfigDict, Field

from aidiobook.paths import dir_config_usuario, raiz_recursos

# Passos discretos de velocidade. Discretos de proposito: o cache de audio e
# chaveado por velocidade, e um slider continuo geraria um bucket novo a cada
# pixel arrastado (ver §5 do PLANO.md).
VELOCIDADES = (0.75, 0.9, 1.0, 1.1, 1.25, 1.5, 1.75, 2.0)

# Tetos oferecidos na tela de espaco em disco. Discretos pelo mesmo motivo das
# velocidades: e uma escolha rara, feita uma vez, e uma caixa de digitar numero
# so cria a chance de ele escrever "0" e nao entender por que o audio some.
LIMITES_GB = (1, 2, 4, 8, 16, 32)

# Quanto tempo pausado faz a frase recomecar do inicio ao retomar. Discreto
# pelo mesmo motivo dos outros: e escolha rara, e campo livre so cria a chance
# de ele digitar um numero que nao faz sentido.
RETOMADA_APOS_S = (10, 15, 30, 45, 60)

# Os tres jeitos de voltar do pause. Escrito como tupla porque a UI precisa da
# lista e o validador precisa do conjunto - duas listas divergem.
MODOS_RETOMADA = ("continuar", "depois_de", "reiniciar")


class _Base(BaseModel):
    """Base tolerante: ignora chaves extras (comentario/campo futuro nao quebra)."""

    model_config = ConfigDict(extra="ignore")


def _codigo(idioma: str) -> str:
    """'pt-BR' / 'PT' / '' -> 'pt'. O detector do M3 nao normaliza sozinho."""
    return (idioma or "pt").lower().split("-")[0]


# --------------------------------------------------------------------------- #
#  app.yaml
# --------------------------------------------------------------------------- #
class Biblioteca(_Base):
    pastas: list[str] = Field(default_factory=list)
    # Filtrar por extensao ANTES de qualquer stat() e o que faz o scan de 16 mil
    # arquivos levar segundos: descarta os ~13.200 .jpg e ~1.470 .cbr/.cbz do
    # acervo dele sem tocar no disco por arquivo.
    extensoes: list[str] = Field(default_factory=lambda: [".pdf", ".epub", ".txt"])
    ignorar: list[str] = Field(default_factory=list)
    incremental: bool = True
    # Classes visiveis por padrao. Nada e excluido do catalogo - so oculto,
    # e o toggle "mostrar todos" da UI revela o resto etiquetado.
    mostrar_classes: list[str] = Field(default_factory=lambda: ["prosa", "tecnico"])


class Leitor(_Base):
    pular_legendas: bool = True
    pausa_entre_frases_ms: int = 120
    pausa_entre_paragrafos_ms: int = 400


class Retomada(_Base):
    """O que acontece com a frase em curso quando ele volta do pause.

    Pedido dele em 2026-10-03, vindo do usuario de verdade: "quando despausar,
    recomecar a frase". Virou tres modos porque recomecar SEMPRE incomoda na
    pausa de dois segundos (ele tira o fone, poe de volta) e nunca recomecar
    incomoda na pausa de meia hora, que e quando ele ja esqueceu a frase.

    NAO fica em `Leitor` de proposito: qualquer chave de `leitor` faz o livro
    ser remontado (a `Trilha` nasce com o silencio de cada frase calculado), e
    trocar esta politica nao pode parar o audio dele. Aqui ela e um valor que o
    player le na hora de retomar.

    O relogio nao aparece na tela de leitura, por pedido dele: e pra funcionar
    por baixo dos panos, nao virar mais um numero pra acompanhar.
    """

    # continuar: de onde parou (como era ate 2026-10-03)
    # reiniciar: sempre do inicio da frase
    # depois_de: do inicio da frase SO se ficou pausado >= `apos_s`
    modo: str = "depois_de"
    apos_s: int = 30


class Acessibilidade(_Base):
    tamanho_fonte: float = 1.0  # 0.85 .. 1.6, vira --fs-base (rem) na UI inteira
    alto_contraste: bool = False
    tema: str = "auto"  # auto | claro | escuro


class Janela(_Base):
    """O que o botao X faz. Decidido com ele em 2026-08-28.

    O uso principal e audio de fundo enquanto ele trabalha, entao nem "fecha
    tudo" nem "continua tocando" serve como padrao fixo: um mata a leitura por
    um clique errado, o outro deixa um processo tocando que ele nao sabe parar.
    `perguntar` e o padrao; a caixa tem "nao perguntar de novo", e a escolha
    dele grava aqui como `sair` ou `continuar`.
    """

    ao_fechar: str = "perguntar"  # perguntar | sair | continuar


class Celular(_Base):
    """"Conectar o celular" (1.4.0). DESLIGADO por padrao.

    Ligado, o app abre uma segunda porta, desta vez na rede da casa (HTTPS,
    so IP privado, so celular pareado) — ver `aidiobook/conexao/`. Desligado,
    nada escuta fora do 127.0.0.1, exatamente como ate a 1.3.0.
    """

    permitir: bool = False
    # Porta fixa pra que o celular lembrado ache o PC de novo sem QR.
    porta: int = 47800


class Atualizacao(_Base):
    """"Verificar atualizacoes" (1.5.0). DESLIGADO por padrao.

    E a unica coisa no app que fala com a internet: um GET no GitHub pra saber
    o numero da versao mais nova. Desligado, nada sai — ver `aidiobook/atualizacao.py`.
    """

    verificar: bool = False


class App(_Base):
    biblioteca: Biblioteca = Field(default_factory=Biblioteca)
    leitor: Leitor = Field(default_factory=Leitor)
    retomada: Retomada = Field(default_factory=Retomada)
    acessibilidade: Acessibilidade = Field(default_factory=Acessibilidade)
    janela: Janela = Field(default_factory=Janela)
    celular: Celular = Field(default_factory=Celular)
    atualizacao: Atualizacao = Field(default_factory=Atualizacao)


# --------------------------------------------------------------------------- #
#  voice.yaml
# --------------------------------------------------------------------------- #
class VozDeIdioma(_Base):
    """Qual engine, qual voz e (opcionalmente) qual velocidade para UM idioma.

    A config e por idioma (e nao um engine global) porque o acervo narravel
    dele e ~90% PT-BR e as vozes nao-inglesas do Kokoro sao irregulares. O
    bake-off do M1 deu Kokoro nos dois idiomas, mas a estrutura fica: o
    `catalogo` ainda mistura engines e os padroes por idioma sao independentes.
    """

    engine: str = "kokoro"
    voz: str = "pm_santa"
    # None = herda `Voz.velocidade`. Existe porque as vozes de idiomas
    # diferentes nao tem o mesmo ritmo natural: no M1 as inglesas soaram
    # corridas em 1.0 enquanto as portuguesas estavam no ponto.
    velocidade: float | None = None


class VozDoCatalogo(_Base):
    """Uma opcao do seletor de voz da UI (M6).

    O catalogo NAO e a lista de vozes que existem em `models/tts/`: e a lista
    das que passaram no bake-off. Voz reprovada nao chega ate ele nem se o
    .onnx estiver na pasta - a restricao no. 6 ("a voz tem que ser boa") so
    vale alguma coisa se algo impedir a voz ruim de aparecer.
    """

    engine: str = "kokoro"
    voz: str = "pm_santa"
    rotulo: str = ""  # nome amigavel; vazio -> a UI cai em `voz`
    nota: str = ""  # ressalva ouvida no M1, vira dica ao lado da opcao


class KokoroCfg(_Base):
    modelo: str = "models/tts/kokoro-v1.0.onnx"
    vozes: str = "models/tts/voices-v1.0.bin"


class PiperCfg(_Base):
    # Um par .onnx/.onnx.json por voz, todos nesta pasta.
    pasta_modelos: str = "models/tts"
    ruido: float = 0.667  # variacao natural da voz
    ruido_w: float = 0.8  # variacao de duracao (prosodia)


class Playback(_Base):
    dispositivo_saida: str = "default"
    volume: float = 1.0


def _catalogo_padrao() -> dict[str, list[VozDoCatalogo]]:
    """As vozes aprovadas no bake-off do M1. Espelha `config/voice.yaml`."""
    return {
        "pt": [
            VozDoCatalogo(voz="pm_santa", rotulo="Santa (masculina)"),
            VozDoCatalogo(voz="pm_alex", rotulo="Alex (masculina)"),
            VozDoCatalogo(voz="pf_dora", rotulo="Dora (feminina)"),
        ],
        "en": [
            VozDoCatalogo(voz="af_heart", rotulo="Heart (feminina)"),
            VozDoCatalogo(voz="af_bella", rotulo="Bella (feminina)"),
            VozDoCatalogo(voz="am_michael", rotulo="Michael (masculina)"),
            VozDoCatalogo(
                engine="piper",
                voz="en_US-hfc_female-medium",
                rotulo="HFC (feminina, modo leve)",
            ),
        ],
    }


class Voz(_Base):
    por_idioma: dict[str, VozDeIdioma] = Field(
        default_factory=lambda: {
            "pt": VozDeIdioma(engine="kokoro", voz="pm_santa"),
            "en": VozDeIdioma(engine="kokoro", voz="af_heart", velocidade=0.9),
        }
    )
    catalogo: dict[str, list[VozDoCatalogo]] = Field(default_factory=_catalogo_padrao)
    velocidade: float = 1.0
    kokoro: KokoroCfg = Field(default_factory=KokoroCfg)
    piper: PiperCfg = Field(default_factory=PiperCfg)
    playback: Playback = Field(default_factory=Playback)
    pronuncias_arquivo: str = "config/pronuncias.yaml"

    def para_idioma(self, idioma: str) -> VozDeIdioma:
        """Config de voz de um idioma, caindo no PT e depois no default.

        O `language.py` (M3) detecta idioma frase a frase e pode devolver algo
        que nao esta no YAML (um livro com citacao em frances). Nesse caso e
        melhor narrar com a voz portuguesa do que travar a leitura.
        """
        codigo = _codigo(idioma)
        return self.por_idioma.get(codigo) or self.por_idioma.get("pt") or VozDeIdioma()

    def velocidade_para(self, idioma: str) -> float:
        """Velocidade efetiva de um idioma: a dele, ou a global se nao houver."""
        especifica = self.para_idioma(idioma).velocidade
        return self.velocidade if especifica is None else especifica

    def catalogo_de(self, idioma: str) -> list[VozDoCatalogo]:
        """Opcoes de voz que a UI pode oferecer para um idioma.

        Nunca devolve lista vazia: um catalogo vazio (YAML editado a mao,
        chave errada) viraria um seletor sem opcao nenhuma - e o usuario
        ficaria sem como voltar atras. O fallback e a voz configurada.
        """
        opcoes = self.catalogo.get(_codigo(idioma)) or []
        if opcoes:
            return opcoes
        atual = self.para_idioma(idioma)
        return [VozDoCatalogo(engine=atual.engine, voz=atual.voz, rotulo=atual.voz)]


# --------------------------------------------------------------------------- #
#  performance.yaml
# --------------------------------------------------------------------------- #
class Inferencia(_Base):
    # cpu | dml (DirectML: qualquer GPU DX12, sem CUDA/ROCm/torch)
    #
    # PADRAO CPU, MAS A MARGEM ENCOLHEU: o M1 escolheu o Kokoro nos dois
    # idiomas, e ele roda a RTF 0,63 em PT (contra 0,05-0,08 do Piper, que foi
    # reprovado no ouvido). Passa de 1x o tempo real - da pra streaming - mas
    # a folga e de ~1,6x, e o RTF oscila ate 3x quando a maquina esta ocupada.
    # Ou seja: CPU basta pra tocar, nao basta pra tocar E pre-renderizar com o
    # Blender aberto. Reavaliar `dml` no M4 com medicao, nao com palpite.
    provider: str = "cpu"
    # SEM isto o onnxruntime toma todos os nucleos, que e exatamente o que a
    # restricao no. 2 do projeto proibe.
    threads: int = 4
    prioridade: str = "below_normal"  # below_normal | normal
    # 0 = nunca descarregar. OBRIGATORIO > 0 com provider dml: o DirectML nao
    # libera VRAM enquanto a sessao existe.
    descarregar_modelo_apos_min: int = 10


class Prerender(_Base):
    ativo: bool = True
    capitulos_a_frente: int = 2  # 0 = so streaming (modo mais leve)
    # % de CPU do SISTEMA. E o controle que faz o app sair da frente dele
    # sozinho quando ele abre o Blender.
    pausar_se_cpu_acima_de: int = 80


class OcrCfg(_Base):
    threads: int = 4
    so_com_pc_ocioso: bool = True  # OCR e o mais pesado do projeto
    # 300 dpi e o piso recomendado pelo proprio Tesseract pra corpo de 10-12pt;
    # abaixo a taxa de erro sobe rapido, acima o custo sobe e o ganho nao.
    dpi: int = 300
    # `por` primeiro: o acervo narravel dele e quase todo PT-BR (M2), e a ordem
    # e o desempate do Tesseract quando as duas linguas explicam a palavra.
    idiomas: str = "por+eng"
    # So conta pro diagnostico — palavra duvidosa NAO e descartada. Ver o
    # docstring de `ocr_reader.montar_linhas`.
    confianca_minima: int = 60


class CacheCfg(_Base):
    limite_gb: int = 8  # eviccao LRU dos shards PCM quentes


class AudioCfg(_Base):
    latencia: str = "high"  # mitiga underrun com o processo em below-normal
    ring_segundos: int = 30


class Desempenho(_Base):
    inferencia: Inferencia = Field(default_factory=Inferencia)
    prerender: Prerender = Field(default_factory=Prerender)
    ocr: OcrCfg = Field(default_factory=OcrCfg)
    cache: CacheCfg = Field(default_factory=CacheCfg)
    audio: AudioCfg = Field(default_factory=AudioCfg)


# --------------------------------------------------------------------------- #
#  Agregado
# --------------------------------------------------------------------------- #
class Config(_Base):
    app: App = Field(default_factory=App)
    voz: Voz = Field(default_factory=Voz)
    desempenho: Desempenho = Field(default_factory=Desempenho)


def _ler_yaml(path: Path) -> dict[str, Any]:
    """Le um YAML. Ausente, vazio ou invalido -> {} (e o default assume).

    YAML quebrado nao pode impedir o app de abrir: ele edita esses arquivos
    pela tela de Ajustes e um erro de digitacao viraria um app que nao abre
    mais, sem nenhuma pista do porque.
    """
    if not path.exists():
        return {}
    try:
        with path.open("r", encoding="utf-8") as fh:
            data = yaml.safe_load(fh)
    except (OSError, yaml.YAMLError):
        # Sem logging aqui de proposito: settings carrega ANTES do
        # logging_setup. Quem chama reporta (a UI mostra "config invalida,
        # usando padroes").
        return {}
    return data if isinstance(data, dict) else {}


def _fundir(base: dict[str, Any], sobre: dict[str, Any]) -> dict[str, Any]:
    """Merge recursivo: `sobre` vence chave a chave, sem apagar o resto.

    Precisa ser recursivo porque o YAML do usuario costuma trazer so uma folha
    (`inferencia.threads`); um `dict.update()` raso apagaria os irmaos dela.
    """
    saida = dict(base)
    for chave, valor in sobre.items():
        atual = saida.get(chave)
        if isinstance(atual, dict) and isinstance(valor, dict):
            saida[chave] = _fundir(atual, valor)
        else:
            saida[chave] = valor
    return saida


def load_config(config_dir: Path | str | None = None) -> Config:
    """Le os tres YAMLs e devolve um `Config` validado.

    Duas camadas: os arquivos que vem com o programa e, por cima, os que ele
    editou pela UI (em `%LOCALAPPDATA%`). A segunda camada existe porque o
    diretorio de instalacao pode ser read-only (Program Files + UAC).
    """
    padrao = Path(config_dir) if config_dir else _dir_config_programa()
    usuario = dir_config_usuario()

    def ler(nome: str) -> dict[str, Any]:
        base = _ler_yaml(padrao / nome)
        if usuario != padrao:
            base = _fundir(base, _ler_yaml(usuario / nome))
        return base

    return Config(
        app=App(**ler("app.yaml")),
        voz=Voz(**ler("voice.yaml")),
        desempenho=Desempenho(**ler("performance.yaml")),
    )


def gravar_config_usuario(nome: str, patch: dict[str, Any]) -> Path:
    """Funde `patch` no YAML da **camada de usuario**. Devolve o arquivo escrito.

    Escreve so em `%LOCALAPPDATA%`, nunca no `config/` que veio no instalador —
    e nao e detalhe de permissao, sao duas razoes:

    1. **O YAML instalado e documentacao.** Cada campo la tem um comentario
       explicando o que ele faz e por que o padrao e aquele. Um `yaml.dump` de
       volta apagaria todos: o `safe_load` devolve dados, nao comentarios. A
       tela de Ajustes deixaria o arquivo mudo em troca de uma linha alterada.
    2. **O diretorio de instalacao pode ser read-only** (Program Files + UAC).

    So as chaves que ele mexeu vao pro arquivo do usuario; o resto continua
    vindo do instalado, entao um campo novo numa versao futura chega com o
    padrao novo em vez de ficar congelado no valor de hoje.
    """
    destino = dir_config_usuario() / nome
    atual = _ler_yaml(destino)
    novo = _fundir(atual, patch)
    destino.parent.mkdir(parents=True, exist_ok=True)

    # Grava num temporario e troca: se faltar energia no meio, ele fica com o
    # arquivo antigo inteiro em vez de meio YAML — que nao parseia e derrubaria
    # a config toda de volta pro padrao sem aviso.
    tmp = destino.with_suffix(destino.suffix + ".tmp")
    with tmp.open("w", encoding="utf-8") as fh:
        fh.write(f"# Escrito pela tela de Ajustes do A.Idio Book.\n# Sobrepoe {nome} do programa.\n")
        yaml.safe_dump(novo, fh, allow_unicode=True, sort_keys=False)
    tmp.replace(destino)
    return destino


def _dir_config_programa() -> Path:
    """`config/` de dentro do programa - no fonte ou dentro do bundle."""
    return raiz_recursos() / "config"

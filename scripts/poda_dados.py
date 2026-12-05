"""Dados que viajam no pacote e o app nunca le — e a regra pra cortar so esses.

## O que estava sobrando (medido no one-dir de 719 MB, 2026-10-02)

Depois da poda das vozes reprovadas (`modelos_catalogo.py`), varri o bundle
inteiro arquivo por arquivo. Sobrou **uma** familia de desperdicio, e e sempre
a mesma: biblioteca que embarca dados de TODO idioma do mundo porque nao sabe
quais o app usa.

| o que                             | tamanho  | quem puxou               |
|-----------------------------------|----------|--------------------------|
| `babel/locale-data`, 945 locales  | 27,7 MB  | `csvw` <- `phonemizer`   |
| `espeak-ng-data`, 112 dicionarios | 16,6 MB  | `espeakng_loader`        |
| ferramentaria do `onnxruntime`    |  3,6 MB  | `collect_all`            |

O `ru_dict` do espeak sozinho tem **8,1 MB**: russo, num app que fala
portugues e ingles. O resto do `espeak-ng-data` — `phondata`, `phontab`,
`intonations`, `voices/` — soma 0,9 MB e **fica inteiro**: sao tabelas
compartilhadas por todos os idiomas, nao da pra fatiar por lingua.

## Por que o idioma vem do `voice.yaml`, e nao escrito aqui

E a licao 97 outra vez. Cortar dicionario de idioma que o app NAO fala e
economia; cortar o de um que ele fala nao da erro nenhum no build — o espeak
simplesmente cai nas regras de letra e a pronuncia fica ruim, **no ouvido
dele, semanas depois**. Entao a lista de idiomas sai do mesmo lugar que a
lista de vozes: `idiomas_do_catalogo`. Acrescentar espanhol ao catalogo passa
a preservar `es_dict` e os locales `es*` sozinho.

## Por que FILTRAR a saida em vez de coletar menos

O cabecalho do `.spec` registra que a ferramentaria do `onnxruntime` entra de
carona no `collect_all` e que eu nao tinha enxugado "porque nao medi" — trocar
a coleta e como o erro 1114 volta. Isto aqui nao toca na coleta: o
`collect_all` continua identico, e a poda remove da lista final so arquivos
de DADOS nomeados. Nenhuma DLL, nenhum `.pyd`, nenhuma decisao de dependencia.
"""

from __future__ import annotations

from pathlib import Path

import yaml
from modelos_catalogo import idiomas_do_catalogo

# O espeak tem codigo proprio pra alguns idiomas (chines e `cmn`, nao `zh`).
# So os que divergem; o resto bate com o codigo do `voice.yaml`.
APELIDOS_ESPEAK = {"zh": "cmn", "nb": "no"}

# Puro Python de treino, quantizacao e benchmark, coletado como DADO. O
# `capi/` NAO entra aqui: e ele que carrega a sessao de inferencia.
FERRAMENTARIA_ONNX = ("transformers", "tools", "quantization", "datasets", "backend")

# Tabelas que todo idioma usa. Ficam.
BABEL_SEMPRE = ("root.dat",)


def _dest(entrada) -> str:
    """O caminho de destino da entrada do TOC, sempre com `/`."""
    return str(entrada[0]).replace("\\", "/")


def _locales_a_manter(idiomas: list[str]) -> set[str]:
    return set(BABEL_SEMPRE) | {f"{i}.dat" for i in idiomas}


def _dicts_a_manter(idiomas: list[str], disponiveis: set[str]) -> set[str]:
    """Um dicionario por idioma falado — e levanta se algum nao existir.

    Falhar no build e o unico jeito honesto: um idioma sem dicionario nao da
    erro, da pronuncia ruim.
    """
    manter: set[str] = set()
    for idioma in idiomas:
        codigo = APELIDOS_ESPEAK.get(idioma, idioma)
        nome = f"{codigo}_dict"
        if disponiveis and nome not in disponiveis:
            raise FileNotFoundError(
                f"o `catalogo` do voice.yaml fala {idioma!r} e o espeak-ng nao tem "
                f"{nome}. Se o codigo do espeak for outro, acrescente em "
                "APELIDOS_ESPEAK (scripts/poda_dados.py) — nao remova o idioma."
            )
        manter.add(nome)
    return manter


def podar(datas: list, raiz: Path) -> tuple[list, list[tuple[str, int, int]]]:
    """Devolve (datas podadas, relatorio). Relatorio: (regra, arquivos, bytes).

    Nao mexe em `binaries`: o que esta aqui e tudo arquivo de dado nomeado.
    """
    cfg = yaml.safe_load((raiz / "config" / "voice.yaml").read_text(encoding="utf-8")) or {}
    idiomas = idiomas_do_catalogo(cfg)

    dicts_presentes = {
        Path(_dest(e)).name
        for e in datas
        if "espeak-ng-data/" in _dest(e) and _dest(e).endswith("_dict")
    }
    manter_dict = _dicts_a_manter(idiomas, dicts_presentes)
    manter_locale = _locales_a_manter(idiomas)
    prefixos_idioma = tuple(f"{i}_" for i in idiomas)

    def babel(dest: str) -> bool:
        if "babel/locale-data/" not in dest or not dest.endswith(".dat"):
            return False
        nome = Path(dest).name
        return nome not in manter_locale and not nome.startswith(prefixos_idioma)

    def espeak(dest: str) -> bool:
        return (
            "espeak-ng-data/" in dest
            and dest.endswith("_dict")
            and Path(dest).name not in manter_dict
        )

    def onnx(dest: str) -> bool:
        return any(f"onnxruntime/{p}/" in dest for p in FERRAMENTARIA_ONNX)

    regras = (("babel locale-data", babel), ("espeak dicionarios", espeak),
              ("ferramentaria onnx", onnx))

    ficam: list = []
    contas = {nome: [0, 0] for nome, _ in regras}
    for entrada in datas:
        dest = _dest(entrada)
        for nome, descarta in regras:
            if descarta(dest):
                origem = Path(str(entrada[1]))
                contas[nome][0] += 1
                contas[nome][1] += origem.stat().st_size if origem.is_file() else 0
                break
        else:
            ficam.append(entrada)

    return ficam, [(nome, contas[nome][0], contas[nome][1]) for nome, _ in regras]

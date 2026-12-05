"""Quais arquivos de modelo o instalador precisa levar — e so eles.

## O defeito que isto conserta (2026-10-02)

O `.spec` mandava a pasta `models/` inteira, com um comentario meu dizendo que
separar por nome "duplicaria a lista de vozes em dois lugares que iam
divergir". O medo era legitimo e a conclusao estava errada: existe **uma**
lista de vozes, o `catalogo` do `config/voice.yaml`, e ler ela aqui nao
duplica nada — e justamente o contrario de duplicar.

O preco de nao ter feito isso: o instalador levava **524,6 MB** de vozes
**reprovadas no bake-off** (as 4 Piper pt_BR, mais `amy-medium`,
`lessac-high` e `ryan-high`). Nenhuma delas aparece no seletor da UI — o
`catalogo` existe exatamente pra isso —, entao eram 42% do pacote que o
usuario nunca poderia ouvir nem por engano.

## A regra, agora em um lugar so

Voz que nao esta no `catalogo` nao e oferecida; voz que nao e oferecida nao
viaja. Acrescentar uma voz nova ao YAML passa a incluir o arquivo dela
automaticamente — e, se o arquivo nao existir, o **build falha** em vez de
gerar um instalador que erra so quando ele clicar naquela voz.

## Kokoro e Piper contam diferente

O Kokoro e **um** modelo com todas as vozes num banco (`voices-v1.0.bin`):
pedir `pm_santa` e `af_heart` custa os mesmos 337 MB. Ja cada voz Piper e um
`.onnx` proprio de 60 a 115 MB, e e por isso que a poda rendeu tanto.
"""

from __future__ import annotations

from pathlib import Path

import yaml


def idiomas_do_catalogo(voz_cfg: dict) -> list[str]:
    """Os idiomas que este app pode falar, na ordem em que aparecem no YAML.

    Serve a `poda_dados`: dicionario do espeak e locale do babel de idioma que
    o app nao fala sao peso morto, mas cortar um idioma que ELE fala estraga a
    pronuncia semanas depois, na maquina dele. Entao a lista sai do mesmo lugar
    que a das vozes.
    """
    vistos: list[str] = []
    for chave in ("por_idioma", "catalogo"):
        for idioma in (voz_cfg.get(chave) or {}):
            if idioma not in vistos:
                vistos.append(str(idioma))
    return vistos


def _entradas_de_voz(voz_cfg: dict) -> list[tuple[str, str]]:
    """Todos os pares (engine, voz) que o app pode usar: catalogo + padroes.

    Os padroes entram mesmo que alguem esqueca de lista-los no catalogo —
    sem o modelo do padrao o app nao abre livro NENHUM, e esse e o pior jeito
    de descobrir um erro de YAML.

    ## Esta rede de seguranca ficou um dia desligada (2026-10-02)

    A primeira versao lia `voz_cfg.get("pt")`, e a chave do arquivo e
    **`por_idioma`** (ver `settings.py`) — ou seja, `None` sempre, e os padroes
    nunca entraram. Nao quebrou nada porque hoje os dois padroes tambem estao
    no `catalogo`, que e o caminho que funciona. Era um defeito esperando que
    alguem pusesse um padrao fora do catalogo pra entao gerar um instalador
    que **nao abre livro nenhum**. Licao 100: rede de seguranca que nunca pega
    nada precisa de teste que a faca pegar.
    """
    pares: list[tuple[str, str]] = []
    for padrao in (voz_cfg.get("por_idioma") or {}).values():
        padrao = padrao or {}
        if padrao.get("engine") and padrao.get("voz"):
            pares.append((str(padrao["engine"]), str(padrao["voz"])))
    for entradas in (voz_cfg.get("catalogo") or {}).values():
        for e in entradas or ():
            if e.get("engine") and e.get("voz"):
                pares.append((str(e["engine"]), str(e["voz"])))
    return pares


def modelos_necessarios(raiz: Path) -> list[Path]:
    """Arquivos de modelo a embarcar, deduzidos do `config/voice.yaml`.

    Levanta se algum arquivo referenciado nao existir: um instalador sem o
    modelo de uma voz do catalogo so falha quando ELE escolher aquela voz.
    """
    cfg = yaml.safe_load((raiz / "config" / "voice.yaml").read_text(encoding="utf-8")) or {}
    pares = _entradas_de_voz(cfg)
    precisa: list[Path] = []

    if any(engine == "kokoro" for engine, _ in pares):
        kokoro = cfg.get("kokoro") or {}
        for chave, padrao in (
            ("modelo", "models/tts/kokoro-v1.0.onnx"),
            ("vozes", "models/tts/voices-v1.0.bin"),
        ):
            precisa.append(raiz / str(kokoro.get(chave) or padrao))

    pasta = str((cfg.get("piper") or {}).get("pasta_modelos") or "models/tts")
    for engine, voz in pares:
        if engine != "piper":
            continue
        precisa.append(raiz / pasta / f"{voz}.onnx")
        precisa.append(raiz / pasta / f"{voz}.onnx.json")

    unicos: list[Path] = []
    for p in precisa:
        if p not in unicos:
            unicos.append(p)

    faltando = [p for p in unicos if not p.is_file()]
    if faltando:
        nomes = ", ".join(p.name for p in faltando)
        raise FileNotFoundError(
            f"config/voice.yaml pede modelos que nao estao no disco: {nomes}. "
            "Rode scripts\\get_voices.ps1."
        )
    return unicos

# A.Idio Book

*[Read in English](README.md)*

Audiobook player **offline** para Windows. Aponta pra uma pasta de livros
(`.pdf` / `.epub` / `.txt`), separa o que dá pra narrar e, ao dar play, **lê o
livro em voz alta** com TTS local — mostrando onde você está no texto, com
controle de velocidade, escolha de voz, pausar/retomar e export pra MP3.

Não precisa de internet. Nenhum LLM. Nenhuma conta. Os modelos de voz vão
dentro do instalador. A única exceção, opcional, é a verificação de
atualizações (Ajustes, **desligada por padrão**): ligada, o app pergunta ao GitHub
qual é o número da versão mais nova e só isso — nada seu é enviado e nada é
baixado sozinho.

## O que ele faz

- **Varre a biblioteca** em pastas locais ou de rede, com um classificador que
  esconde HQ, artbook e scan sem camada de texto: a lista só mostra livro que
  dá pra narrar.
- **Limpa o PDF por heurística**: cabeçalho e rodapé repetidos, número de
  página, hifenização, capitular e texto justificado viram parágrafos limpos.
- **Vozes naturais** em português do Brasil e inglês (Kokoro-82M, mais uma voz
  Piper em inglês), escolhidas frase a frase pelo idioma detectado.
- **Retoma de onde você parou**, marca capítulos e livros como lidos e
  sublinha as frases já ouvidas.
- **Não pesa no PC**: teto de threads, prioridade baixa e um pré-render que se
  pausa sozinho quando a máquina está ocupada — feito pra um PC que também
  renderiza 3D e edita vídeo.
- **Export pra MP3** dos capítulos prontos, e uma fila pra "deixar o livro
  inteiro pronto".
- **Conectar celular** (desligado por padrão; por enquanto só o lado do PC — o
  app do celular ainda está em desenvolvimento): pareia um celular da mesma
  rede de casa por QR code e, dali, navega a biblioteca, controla o player ou
  leva o áudio pro celular ("Ouvindo em…" / "Ouvir aqui"). Só rede local, TLS
  com o certificado do PC pinado no QR, e o celular só enxerga o catálogo —
  nunca pastas nem ajustes.
- Interface acessível: navegação por teclado, anúncios pra leitor de tela,
  tamanho de fonte ajustável e alto contraste.

O manual do usuário final é o [LEIA-ME.txt](LEIA-ME.txt), que vai dentro do
instalador e é escrito para quem não é desenvolvedor.

## Instalar

Baixe o `A.Idio Book Setup <versão>.exe` em
[Releases](https://github.com/Nakamizake/A.Idio-Book/releases) e rode.
Pra atualizar, rode o instalador da versão nova por cima, na mesma pasta: a
biblioteca, o progresso e os MP3 guardados (na pasta `dados\`) continuam lá.

O instalador **não é assinado**, então o SmartScreen do Windows vai avisar.
Cada release traz o SHA-256 do instalador; dá pra conferir o download com:

```powershell
Get-FileHash ".\A.Idio.Book.Setup.1.4.0.exe"
```

Requisitos: Windows 10/11 64 bits (testado no Windows 11), uns 700 MB de disco
pro programa, mais o cache de áudio (limite ajustável no app, 8 GB por padrão).

## Rodar do fonte

Precisa de **Python 3.11** (o 3.14 é novo demais pras wheels de
`onnxruntime`/`PyMuPDF`).

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
scripts\get_voices.ps1     # baixa os modelos de voz (~1 GB), conferidos por SHA-256
python main.py ui          # a janela do app
python main.py --help      # CLI: scan, dump, render, play
```

Testes e lint: `pytest` e `ruff check .`. A suíte é headless — não precisa de
placa de som.

## Gerar o instalador

Precisa também do [Inno Setup 6](https://jrsoftware.org/isinfo.php).

```powershell
scripts\build.ps1          # testes -> PyInstaller -> teste de fumaça -> Inno Setup
scripts\build.ps1 -SoExe   # só o executável, pra iterar
```

A versão sai de `aidiobook/__init__.py`. Saída:
`build\A.Idio Book Setup <versão>.exe` (~520 MB).

## Configuração

Três YAMLs em `config/`. Todo campo tem default no código: apagar uma chave
nunca quebra o app. O que se muda nas telas de ajustes é gravado numa camada
de usuário separada, sem mexer nesses arquivos.

| Arquivo | O que controla |
|---|---|
| `app.yaml` | pastas de livros, pastas ignoradas, filtros da biblioteca, acessibilidade |
| `voice.yaml` | engine e voz **por idioma** (pt / en), velocidade, dispositivo de saída |
| `performance.yaml` | threads, prioridade do processo, throttle de CPU, limite de cache, GPU |

## Licença

[GNU AGPL-3.0](LICENSE). O app leva componentes copyleft (PyMuPDF sob
AGPL-3.0; piper-tts, phonemizer-fork e espeak-ng sob GPL-3.0); os textos
completos e a lista de componentes estão em [licencas/](licencas/).

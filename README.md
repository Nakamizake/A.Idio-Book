# A.Idio Book

Audiobook player **100% offline** para Windows. Aponta pra uma pasta de livros
(`.pdf` / `.epub` / `.txt`), classifica o que dá pra narrar, e ao dar play **lê o
livro em voz alta** com TTS local — mostrando onde você está no texto, com
controle de velocidade, escolha de voz, pause/retomar e export pra MP3.

Nenhuma conexão de internet em runtime. Nenhum LLM. Nenhuma conta. Os modelos de
voz vão dentro do instalador.

## Estado

**Funcional e empacotado.** M1 a M7 fechados, M9 (instalador) fechado no código e
validado por instalação real; M8 (módulo de OCR para livros escaneados) está
escrito e **congelado** — vale 4 livros do acervo alvo e o binário do Tesseract
não está acessível. Faltam as validações que só a máquina dele responde: instalar
num Windows **sem Python** e escutar 20+ min de um livro de verdade.

Gerar o instalador (roda a suíte, o PyInstaller, um teste de fumaça e o Inno):

```powershell
scripts\build.ps1          # saida: build\A.Idio Book Setup 1.0.0.exe (~1 GB)
scripts\build.ps1 -SoExe   # so o executavel, pra iterar
```

O manual do usuário final é o [LEIA-ME.txt](LEIA-ME.txt), que viaja dentro do
instalador. Ele é escrito para quem não é desenvolvedor — o resto desta pasta
não é.

As decisões de arquitetura estão documentadas nos docstrings de cada módulo.

## Rodar do fonte

Precisa de **Python 3.11** (não 3.14 — wheels de `onnxruntime`/`PyMuPDF` ainda
não acompanham).

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt

python main.py --help
```

Depois, baixar os modelos de voz uma vez (`scripts\get_voices.ps1`) e rodar o
bake-off (`python scripts\bakeoff.py`) — ambos são o Marco 1, ainda não escritos.

## Configuração

Três YAMLs em `config/`, todos com **todo campo tendo default no código**: apagar
uma chave não quebra o app.

| Arquivo | O que controla |
|---|---|
| `app.yaml` | pastas de livros, pastas ignoradas, filtros da biblioteca, acessibilidade |
| `voice.yaml` | engine e voz **por idioma** (pt / en), velocidade, dispositivo de saída |
| `performance.yaml` | threads, prioridade do processo, throttle de CPU, limite de cache, GPU |

`performance.yaml` merece atenção: o alvo é um PC que também renderiza 3D e edita
vídeo, então o app tem que **sair da frente sozinho**. Os mesmos controles
aparecem na tela de Desempenho da UI, com um medidor ao vivo do que o app
consome.

## Licença

Uso pessoal, sem distribuição pública.

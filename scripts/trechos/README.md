# Trechos do bake-off (M1)

Os `.txt` desta pasta são o roteiro que **todas** as vozes candidatas narram no
`scripts/bakeoff.py`. Comparar vozes só faz sentido com texto idêntico.

Eles são **texto puro, sem cabeçalho**: o bake-off lê o arquivo inteiro e manda
pro TTS. Qualquer comentário aqui dentro seria narrado.

## De onde vieram

São **textos originais**, escritos para este projeto (livres para redistribuir).
Cada um imita uma dificuldade que aparece em livros reais e que derruba voz TTS:

| Arquivo | Por que este trecho |
|---|---|
| `pt-epico.txt` | Nomes próprios inventados (Tarkhum, Ilessandra, Kesh-Abarin, Nippuril) que nenhum modelo viu no treino, e um discurso longo em travessão. É o teste mais duro do lote. |
| `pt-coloquial.txt` | PT-BR coloquial e contemporâneo, diálogo em travessão, números por extenso ("trinta e dois anos"), próclise/mesóclise ("entregou-lhe", "Dar-lhe-ei"). |
| `en-tecnico.txt` | Inglês técnico com siglas soletráveis (BCC, FCC, HCP) e frases longas com ponto e vírgula. Só serve pra escolher a voz `en`. |

O peso da decisão é **PT-BR**: se o inglês ficar bom e o português ruim, a voz
está reprovada.

## Achados em PDFs reais (anotação do M3)

Os três PDFs **têm camada de texto** — nenhum precisou de OCR. O que o
`ingest` vai ter que resolver, já confirmado no acervo dele e não em suposição:

1. **Hifenização de fim de linha** — onipresente no Capelinos. Remontar exige
   cuidado com hífen legítimo (`recém-nascido`, `sobressaindo-se`).
2. **Cabeçalho/rodapé repetido** — o Springer põe "Rapid Prototyping: Theory
   and Practice" e o número da página no meio do fluxo de texto, toda página.
   O Vagalume põe o número da página (`  11   `) antes do primeiro parágrafo.
3. **Ordem de leitura embaralhada** — no Springer, legenda de figura
   ("Figure 1-5. ...") e numeração de seção ("1.2.1") aparecem soltas entre
   parágrafos. Narrar isso literalmente é insuportável.
4. **Texto em coluna virando uma palavra por linha** — acontece no Vagalume.
   Não dá pra decidir fim de parágrafo só por `\n`.
5. **Lixo de digitalizador** — o Vagalume tem um bloco de créditos de quem
   escaneou (`***** The Flash / LAVRo — Digitalização e correção *****`) e um
   sumário de 16 linhas. É exatamente o caso de `pular_legendas` em
   `config/app.yaml`.
6. **Erros de OCR herdados** — o Vagalume tem `uma vez feminina` no lugar de
   `uma voz feminina` e `género` no lugar de `gênero`. Sem LLM no projeto,
   isso **não** tem conserto: a voz vai ler o erro. É limitação aceita.

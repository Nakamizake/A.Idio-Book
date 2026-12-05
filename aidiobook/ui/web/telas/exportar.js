/* Tela Exportar — os MP3 no disco, e o controle de quanto disco eles usam.

   ## As DUAS pastas, que e o conserto que ele pediu

   Antes havia uma so: o cache de audio, que cresce a cada capitulo ouvido e —
   ate agora — nao era podado com o app aberto. Ele leu "cada capitulo que voce
   ouve vira um MP3 guardado no seu computador" e disse o obvio: e onde isso
   para? Somado a "meu medo e o programa ficar grande demais em HD, ou sair
   espalhando arquivo pelo PC todo".

   Agora sao duas, com regras opostas e ditas na tela:

   - **Áudio já narrado** (`cache/audio`) — automatico, descartavel, com TETO.
     Estourou, o mais antigo cai. Ele nao administra isso.
   - **Guardados para ouvir depois** (`export/`) — so o que ele mandou guardar,
     com nome de gente, e o programa NUNCA apaga sozinho.

   Guardar e uma copia entre as duas: o que ele guardou nao disputa espaco com
   o que o programa narrou sozinho. Nao ha marcador dentro do cache justamente
   pra que a poda nao possa errar (ver `player/export.py`).

   ## Por que "Guardar" no lugar de "Baixar"

   `<a download>` mandava o arquivo pra pasta de Downloads dele — que e
   exatamente "espalhar arquivo pelo PC", e uma copia que este programa depois
   nao ve, nao mede e nao apaga. "Guardar" poe numa pasta nossa, listada aqui
   com tamanho e botao de apagar, e "Abrir a pasta" leva o Explorer ate la pra
   ele arrastar pro celular. Mesmo objetivo, sem a copia fantasma.

   ## Por que a previa NAO vira o player de cima

   Ele perguntou, e depois respondeu sozinho melhor do que a pergunta: "talvez
   o mp3 nao ser possivel de ouvir pelo app (so aquela previa) pq ai separa msm
   o q eh o q". E o certo. O player de cima e a LEITURA do livro — segue a
   posicao, sublinha a frase, grava onde parou, re-renderiza na velocidade
   escolhida. O MP3 e um arquivo pronto e congelado. Fundir os dois faria a
   barra as vezes ter "onde parei" e as vezes nao, sem nada na tela explicando
   a diferenca.

   Por isso a previa e um `<audio>` da pagina, e trocar de tela para ela: ela e
   da tela, nao do programa. A leitura do livro, essa nunca parou ao trocar de
   tela — quem toca e o processo Python, nao esta pagina.

   ## `App.comToken` em tudo que o navegador busca sozinho

   `<audio src>` NAO passa pelo nosso `fetch` e nao manda cabecalho — sem o
   token na query leva 403. */

App.tela({
  nome: "exportar",
  titulo: "Exportar",

  montar(el) {
    el.append(criarTexto("h1", "Exportar"));
    el.append(
      criarTexto(
        "p",
        "Cada capítulo que você ouve o programa também grava como MP3 comum, aqui no " +
          "computador. Esta tela é onde você ouve de novo sem gastar processador, guarda o " +
          "que quiser levar no celular ou no carro, e vê quanto espaço tudo isso ocupa."
      )
    );

    // Declarados ANTES de `montarPreparo()` rodar: `const`/`let` sao TDZ, e
    // `montarPreparo` e uma declaracao de funcao (hasteada). Chamar a funcao
    // antes destas linhas levanta "Cannot access 'selecao' before
    // initialization" — e o efeito na tela e a secao inteira nao aparecer.
    const andamento = criar("div", "preparo-andamento");
    let selecao = null;

    const secPreparo = criar("section", "ajuste");
    const secGuardados = criar("section", "ajuste");
    const secProntos = criar("section", "ajuste");
    const secDisco = criar("section", "ajuste");
    el.append(secPreparo, secGuardados, secProntos, secDisco);

    montarPreparo();
    carregarGuardados();
    carregarProntos();
    carregarDisco();

    // Um capitulo termina de tocar -> o MP3 dele fecha. Recarrega pra lista nao
    // ficar dizendo "ainda não" sobre um arquivo que ja esta pronto.
    App.ao("prerender", carregarProntos);
    App.ao("livro", carregarProntos);
    // Guardar/apagar mexe nas tres listas: a de guardados ganha um item, a de
    // prontos passa a dizer "já guardado", e o disco mudou de tamanho.
    App.ao("guardados", () => {
      carregarGuardados();
      carregarProntos();
      carregarDisco();
    });
    App.ao("disco", carregarDisco);
    // O preparo termina -> apareceram MP3 novos e o disco cresceu.
    App.ao("preparo", (e) => {
      pintarAndamento(e);
      if (e.estado === "pronto") {
        carregarProntos();
        carregarGuardados();
        carregarDisco();
      }
    });

    // ----------------------------------------------------------------------
    //  0. Deixar um livro pronto (M7)
    // ----------------------------------------------------------------------
    //
    // Por que aqui e nao num botao no cartao da Biblioteca: o cartao e um
    // <button> inteiro (foco, Enter, papel de botao de graca), e botao dentro
    // de botao nao existe em HTML. Partir o cartao em dois controles custaria
    // o teclado e o leitor de tela da tela mais usada do app pra ganhar um
    // atalho — e esta tela ja e a que fala de audio pronto e de espaco, que e
    // exatamente o que preparar produz e consome.
    async function montarPreparo() {
      const partes = [
        criarTexto("h2", "Deixar um livro pronto"),
        criarTexto(
          "p",
          "Narra o livro inteiro agora, de uma vez, sem você precisar ouvir. Depois a " +
            "leitura fica instantânea e quase não usa processador. Pode demorar bastante — " +
            "deixe rodando e vá fazer outra coisa.",
          "fraco"
        ),
        criarTexto(
          "p",
          "Enquanto houver um livro aberto o preparo espera: narrar e ler ao mesmo tempo " +
            "deixaria a leitura engasgada. Feche o livro e ele continua de onde parou.",
          "fraco"
        ),
      ];

      // `empilhado`: o rotulo fica em cima e o `<select>` divide a linha com o
      // botao. Na coluna de 14rem do `.campo` normal, um titulo de livro faz o
      // select virar uma barra atravessando o cartao (relatado em 2026-09-27).
      const cx = criar("div", "campo empilhado");
      const rot = criarTexto("label", "Livro");
      rot.htmlFor = "preparo-livro";
      selecao = criar("select");
      selecao.id = "preparo-livro";
      partes.push(cx);

      const guardar = criar("input");
      guardar.type = "checkbox";
      guardar.id = "preparo-guardar";
      // Rotulo ANTES do controle, como em todo `.campo` do app: `.campo > label`
      // e uma coluna de 14rem fixos, e um rotulo depois do checkbox cai dentro
      // dessa coluna e quebra em duas linhas ao lado de uma caixinha solta.
      // A frase comprida vira explicacao embaixo, que e o padrao das outras
      // secoes — o rotulo fica curto o bastante pra caber na coluna.
      const rotGuardar = criarTexto("label", "Guardar os MP3 no fim");
      rotGuardar.htmlFor = "preparo-guardar";

      const b = criar("button", "primario");
      b.type = "button";
      b.textContent = "Preparar";
      b.addEventListener("click", async () => {
        if (!selecao.value) return;
        b.disabled = true;
        try {
          const r = await App.api("/api/preparar", {
            book_id: selecao.value,
            guardar: guardar.checked,
          });
          if (r.ok === false) App.avisar(r.erro || "Não deu pra preparar.", true);
          else App.avisar(r.ja_estava ? "Esse livro já estava na fila." : "Na fila.");
        } finally {
          b.disabled = false;
        }
      });

      cx.append(rot, selecao, b);
      const linhaGuardar = criar("div", "campo");
      linhaGuardar.append(rotGuardar, guardar);
      partes.push(
        linhaGuardar,
        criarTexto(
          "p",
          "Além de narrar, copia os capítulos para a pasta “Guardados”, com nome de " +
            "gente, para você levar no celular ou no carro. Ocupa o dobro de espaço.",
          "fraco"
        ),
        andamento
      );
      secPreparo.replaceChildren(...partes);

      // A lista de livros e o andamento vem depois da tela montada: os dois
      // dependem de rede e nenhum deles pode atrasar o resto da pagina.
      const [biblio, agora] = await Promise.all([
        App.api("/api/biblioteca"),
        App.api("/api/preparar"),
      ]);
      for (const livro of biblio.livros) {
        if (livro.ausente) continue; // arquivo fora do ar nao da pra narrar
        const o = criar("option");
        o.value = livro.book_id;
        o.textContent = livro.titulo;
        selecao.append(o);
      }
      if (!selecao.options.length) {
        selecao.disabled = true;
        b.disabled = true;
        const o = criar("option");
        o.textContent = "nenhum livro na biblioteca ainda";
        selecao.append(o);
      }
      pintarAndamento(agora);
    }

    function pintarAndamento(a) {
      const partes = [];
      if (a.erro) partes.push(criarTexto("p", a.erro, "erro"));

      if (a.trabalhando || a.total) {
        const quanto = a.total
          ? `${a.feitas.toLocaleString("pt-BR")} de ${a.total.toLocaleString("pt-BR")} frases`
          : "";
        partes.push(
          criarTexto("p", `${a.titulo}${quanto ? " — " + quanto : ""}`),
          barra(a.por_cento)
        );
        // O estado cru do renderizador ("cap. 3, frase 812", "pausado (CPU
        // 86%)") vai pra tela de proposito: e o que responde "ele travou ou
        // esta so devagar?" sem abrir log nenhum.
        const pedacos = [a.estado];
        if (a.cpu) pedacos.push(`CPU ${a.cpu}%`);
        // "Faltam 2 h 40" e uma resposta; uma barra que so anda e uma pergunta.
        // Ele disse "só demora dms" sem ter como saber quanto era "dms".
        if (a.restante_s) pedacos.push(`faltam ${duracao(a.restante_s)}`);
        partes.push(criarTexto("p", pedacos.join(" · "), "fraco"));
      } else if (a.estado && a.estado !== "parado") {
        partes.push(criarTexto("p", `${a.titulo} — ${a.estado}`, "fraco"));
      }

      if (a.trabalhando) {
        const c = criar("button", "botao");
        c.type = "button";
        c.textContent = "Parar";
        c.setAttribute("aria-label", `Parar de preparar ${a.titulo}`);
        c.addEventListener("click", async () => {
          await App.api("/api/preparar/cancelar", { book_id: a.book_id });
          // "Parar" nao joga fora o que ja foi narrado — dizer isso aqui evita
          // que ele ache que perdeu uma hora de trabalho e nunca mais pare.
          App.avisar("Parei. O que já foi narrado continua no computador.");
        });
        partes.push(c);
      }
      if (a.na_fila && a.na_fila.length) {
        partes.push(criarTexto("p", `Na fila depois deste: ${a.na_fila.join(", ")}.`, "fraco"));
      }
      andamento.replaceChildren(...partes);
    }

    /** Segundos -> "2 h 40 min" / "18 min" / "40 s". Arredondado pra cima no
     *  minuto: prometer menos do que vai levar e pior do que prometer mais. */
    function duracao(s) {
      if (s < 90) return `${Math.ceil(s)} s`;
      const min = Math.ceil(s / 60);
      if (min < 60) return `${min} min`;
      const h = Math.floor(min / 60);
      const resto = min % 60;
      return resto ? `${h} h ${resto} min` : `${h} h`;
    }

    function barra(porCento) {
      // `<progress>` e nao um `<div>` com largura: vem com papel, valor e
      // anuncio de progresso no leitor de tela sem uma linha de ARIA.
      const p = criar("progress");
      p.max = 100;
      p.value = porCento || 0;
      p.setAttribute("aria-label", `${porCento || 0}% narrado`);
      return p;
    }

    // ----------------------------------------------------------------------
    //  1. Guardados para ouvir depois
    // ----------------------------------------------------------------------
    async function carregarGuardados() {
      const d = await App.api("/api/guardados");
      const partes = [
        criarTexto("h2", "Guardados para ouvir depois"),
        criarTexto(
          "p",
          "O que você mandou guardar. Estes arquivos o programa nunca apaga sozinho, " +
            "nem quando o limite de espaço estoura.",
          "fraco"
        ),
      ];

      const abrir = criar("button", "botao");
      abrir.type = "button";
      abrir.textContent = "Abrir a pasta";
      abrir.setAttribute("aria-label", "Abrir a pasta dos áudios guardados no Explorer");
      abrir.addEventListener("click", () => abrirPasta("export"));

      if (!d.livros.length) {
        partes.push(
          criarTexto(
            "p",
            "Nada guardado ainda. Use “Guardar para ouvir depois” na lista abaixo.",
            "stub"
          ),
          linhaCaminho(d.pasta, abrir)
        );
        secGuardados.replaceChildren(...partes);
        return;
      }

      partes.push(criarTexto("p", `${d.mb} MB no total`, "fraco"));
      for (const livro of d.livros) {
        const s = criar("div", "bloco-livro");
        s.append(criarTexto("h3", livro.titulo));
        const tabela = criar("div", "exportaveis");
        for (const c of livro.capitulos) tabela.append(linhaGuardada(livro, c));
        s.append(tabela);
        partes.push(s);
      }
      partes.push(linhaCaminho(d.pasta, abrir));
      secGuardados.replaceChildren(...partes);
    }

    function linhaGuardada(livro, c) {
      const d = criar("div", "exportavel");
      d.append(criarTexto("span", c.arquivo, "exportavel-nome"));
      d.append(criarTexto("span", `${c.mb} MB`, "fraco"));
      d.append(previa(livro.book_id, c.idx, c.arquivo));

      const b = criar("button", "botao-perigo");
      b.type = "button";
      b.textContent = "Apagar";
      b.setAttribute("aria-label", `Apagar o arquivo guardado ${c.arquivo}`);
      b.addEventListener("click", async () => {
        // `confirm` nativo de proposito: apagar arquivo e irreversivel, e o
        // dialogo do sistema ja e acessivel, focavel e cancelavel com Esc.
        if (!confirm(`Apagar “${c.arquivo}”?\n\nO programa pode narrar de novo depois.`)) return;
        const r = await App.api("/api/guardado/apagar", { book_id: livro.book_id, idx: c.idx });
        if (r.ok) App.avisar(`Apagado — ${r.liberado_mb} MB liberados.`);
      });
      d.append(b);
      return d;
    }

    // ----------------------------------------------------------------------
    //  2. Prontos no computador (o cache)
    // ----------------------------------------------------------------------
    async function carregarProntos() {
      const d = await App.api("/api/exportaveis");
      const partes = [
        criarTexto("h2", "Prontos no computador"),
        criarTexto(
          "p",
          "Capítulos que o programa já narrou. Ficam aqui até o limite de espaço estourar — " +
            "aí os mais antigos saem. Guarde o que quiser manter.",
          "fraco"
        ),
      ];

      if (!d.livros.length) {
        partes.push(
          criarTexto("p", "Ainda não há nenhum capítulo pronto. Ouça um livro e ele aparece aqui sozinho.", "stub")
        );
        secProntos.replaceChildren(...partes);
        return;
      }

      for (const livro of d.livros) partes.push(secaoDoLivro(livro));
      secProntos.replaceChildren(...partes);
    }

    function secaoDoLivro(livro) {
      const s = criar("div", "bloco-livro");
      s.append(criarTexto("h3", livro.titulo));

      const prontos = livro.capitulos.filter((c) => c.pronto);
      s.append(
        criarTexto(
          "p",
          `${prontos.length} de ${livro.capitulos.length} capítulos prontos` +
            (livro.aberto ? " · é o livro que está aberto agora" : ""),
          "fraco"
        )
      );

      const tabela = criar("div", "exportaveis");
      for (const c of livro.capitulos) tabela.append(linhaPronta(livro, c));
      s.append(tabela, criarTexto("p", `Narrado com ${livro.voz}.`, "fraco"));
      return s;
    }

    function linhaPronta(livro, c) {
      const d = criar("div", "exportavel");
      const nome = c.titulo ? `${c.humano}. ${c.titulo}` : `Capítulo ${c.humano}`;
      d.append(criarTexto("span", nome, "exportavel-nome"));

      if (!c.pronto) {
        d.append(criarTexto("span", "ainda não — ouça este capítulo primeiro", "fraco"));
        const b = criar("button");
        b.type = "button";
        b.textContent = "Guardar";
        b.disabled = true;
        d.append(b);
        return d;
      }

      d.append(criarTexto("span", `${c.mb} MB`, "fraco"));
      d.append(previa(livro.book_id, c.idx, nome));

      const b = criar("button", "botao");
      b.type = "button";
      if (c.guardado) {
        b.textContent = "Já guardado";
        b.disabled = true;
        b.setAttribute("aria-label", `${nome} já está guardado para ouvir depois`);
      } else {
        b.textContent = "Guardar para ouvir depois";
        b.setAttribute("aria-label", `Guardar ${nome} para ouvir depois, ${c.mb} megabytes`);
        b.addEventListener("click", async () => {
          b.disabled = true;
          b.textContent = "Guardando…";
          const r = await App.api("/api/guardar", { book_id: livro.book_id, idx: c.idx });
          if (r.ok) App.avisar(`Guardado como “${r.arquivo}”.`);
        });
      }
      d.append(b);
      return d;
    }

    // ----------------------------------------------------------------------
    //  3. Espaço em disco
    // ----------------------------------------------------------------------
    async function carregarDisco() {
      const d = await App.api("/api/disco");
      const partes = [
        criarTexto("h2", "Espaço em disco"),
        criarTexto(
          "p",
          "Tudo que este programa escreve fica dentro de uma única pasta — ele não espalha " +
            "arquivo pelo computador. Aqui está o que tem lá dentro e quanto ocupa.",
          "fraco"
        ),
        linhaCaminho(d.raiz, null),
      ];

      // Onde essa pasta está é a metade que faltava da promessa acima. E
      // quando ela NÃO está junto do programa, dizer o porquê: senão o
      // desenho parece ter mudado sozinho.
      if (d.junto_do_programa) {
        partes.push(
          criarTexto("p", "Ela fica dentro da própria pasta do programa.", "fraco")
        );
      } else if (d.queria_junto) {
        partes.push(
          criarTexto(
            "p",
            "O Windows não deixa este programa gravar na pasta onde ele foi instalado, " +
              "então os dados ficam na pasta do seu usuário.",
            "fraco"
          )
        );
      }

      // -- o teto ----------------------------------------------------------
      const cx = criar("div", "campo");
      const id = "limite-gb";
      const rot = criarTexto("label", "Limite para o áudio já narrado");
      rot.htmlFor = id;

      const sel = criar("select");
      sel.id = id;
      for (const gb of d.limites_gb) {
        const o = criar("option");
        o.value = String(gb);
        o.textContent = `${gb} GB`;
        if (gb === d.limite_gb) o.selected = true;
        sel.append(o);
      }
      sel.setAttribute("aria-describedby", `${id}-ajuda`);
      sel.addEventListener("change", async () => {
        const gb = Number(sel.value);
        await App.api("/api/ajustes", { "performance.yaml": { cache: { limite_gb: gb } } });
        // Aplica na hora em vez de esperar a proxima volta do vigia: ele acabou
        // de baixar o teto justamente porque quer o espaco de volta agora.
        // O corpo vazio nao e enfeite: `App.api` decide o METODO pela presenca
        // dele, e sem corpo isto saia como GET contra uma rota POST — 405, que
        // foi o erro que ele viu ao trocar o limite.
        const r = await App.api("/api/disco/podar", {});
        App.avisar(
          r.liberado_mb > 0
            ? `Limite de ${gb} GB. Liberados ${r.liberado_mb} MB.`
            : `Limite de ${gb} GB. Nada precisou ser apagado.`
        );
        carregarDisco();
      });

      cx.append(rot, sel);
      cx.append(
        criarTexto(
          "p",
          "Quando o áudio narrado passa deste tamanho, o programa apaga sozinho o mais " +
            "antigo — primeiro o que é barato de refazer. Nada do que você guardou entra " +
            "nessa conta.",
          "fraco"
        )
      );
      cx.lastChild.id = `${id}-ajuda`;
      partes.push(cx);

      const barra = criar("div", "progresso");
      const i = criar("i");
      i.style.width = `${Math.min(100, d.usado_do_limite)}%`;
      barra.append(i);
      barra.setAttribute("role", "img");
      barra.setAttribute("aria-label", `${d.usado_do_limite}% do limite de ${d.limite_gb} GB em uso`);
      partes.push(barra, criarTexto("p", `${d.usado_do_limite}% do limite em uso · ${d.total_mb} MB no total`, "fraco"));

      // -- as pastas -------------------------------------------------------
      const lista = criar("div", "pastas");
      for (const p of d.pastas) lista.append(linhaDePasta(p));
      partes.push(lista);
      secDisco.replaceChildren(...partes);
    }

    function linhaDePasta(p) {
      const d = criar("div", "pasta");
      d.append(criarTexto("h3", p.titulo));
      d.append(criarTexto("p", `${p.mb} MB`, "pasta-tamanho"));
      d.append(criarTexto("p", p.explicacao, "fraco"));
      d.append(criarTexto("code", p.caminho, "mono"));

      const acoes = criar("div", "acoes");
      const abrir = criar("button", "botao");
      abrir.type = "button";
      abrir.textContent = "Abrir a pasta";
      abrir.setAttribute("aria-label", `Abrir ${p.titulo} no Explorer`);
      abrir.addEventListener("click", () => abrirPasta(p.chave));
      acoes.append(abrir);

      if (p.descartavel) {
        const limpar = criar("button", "botao-perigo");
        limpar.type = "button";
        limpar.textContent = "Limpar";
        limpar.setAttribute("aria-label", `Apagar tudo em ${p.titulo}`);
        limpar.addEventListener("click", async () => {
          if (!confirm(`Apagar tudo em “${p.titulo}” (${p.mb} MB)?\n\n${p.explicacao}`)) return;
          const r = await App.api("/api/disco/limpar", { chave: p.chave });
          if (r.ok) App.avisar(`${p.titulo}: ${r.liberado_mb} MB liberados.`);
        });
        acoes.append(limpar);
      }
      d.append(acoes);
      return d;
    }

    // ----------------------------------------------------------------------
    //  Pecas comuns
    // ----------------------------------------------------------------------
    function previa(bookId, idx, nome) {
      // `preload="none"`: sao dezenas de MB por capitulo e varios capitulos na
      // tela — pre-carregar todos ao abrir baixaria o livro inteiro sem ele
      // pedir, o oposto da restricao no. 2.
      const audio = criar("audio");
      audio.controls = true;
      audio.preload = "none";
      audio.src = App.comToken(`/api/mp3/${bookId}/${idx}`);
      audio.setAttribute("aria-label", `Ouvir uma prévia de ${nome}`);
      // Duas vozes lendo o mesmo livro ao mesmo tempo e o resultado obvio de
      // nao fazer isto.
      audio.addEventListener("play", () => {
        App.comando("pausar");
        for (const outro of document.querySelectorAll("audio")) {
          if (outro !== audio) outro.pause();
        }
      });
      return audio;
    }

    function linhaCaminho(caminho, botao) {
      const p = criar("p", "caminho");
      p.append(criarTexto("code", caminho, "mono"));
      if (botao) p.append(botao);
      return p;
    }

    async function abrirPasta(chave) {
      const r = await App.api("/api/abrir_pasta", { chave });
      if (!r.ok) App.avisar(r.erro || "não consegui abrir a pasta", true);
    }
  },
});

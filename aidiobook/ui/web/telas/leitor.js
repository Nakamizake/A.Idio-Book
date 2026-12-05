/* Tela Leitor — o texto do capitulo com a frase falada em destaque (#49).

   Esta e a tela que fecha o criterio do M6: "abrir um livro, ouvir, e ver o
   texto acompanhar". Tres decisoes explicam o resto do arquivo.

   ## O destaque procura pelo `ord`, nao conta posicoes

   Cada frase vira um `<span data-ord="N">`. Quando chega o evento `agora`, a
   tela pega `#f<N>` e pronto. Nao ha indice paralelo, nao ha contagem, e por
   isso nao ha como a tela e o audio discordarem: `ord` e o mesmo endereco que o
   cache de audio usa (item 15 do CLAUDE.md), o mesmo que o progresso grava e o
   mesmo que o `ir_para` aceita. Um `<span>` que nao existe simplesmente nao
   acende — nunca acende o errado.

   ## `aria-live` fica DESLIGADO no texto

   Parece contraintuitivo numa tela que se diz acessivel, mas: se o texto fosse
   uma regiao viva, o leitor de tela leria cada frase em voz alta **por cima do
   audiobook**. Duas vozes falando o mesmo texto fora de sincronia e o oposto de
   acessivel. O que e anunciado e a troca de capitulo, que e rara e util.

   ## Rolar sozinho e opcional e lembrado

   Seguir a leitura e o comportamento certo pra quem esta ouvindo, e o errado
   pra quem parou pra reler um paragrafo tres frases atras — a tela puxaria ele
   de volta a cada 4 segundos. O botao desliga, e a escolha fica no
   `localStorage` porque e preferencia de uso, nao configuracao do app (o
   `app.yaml` e dele pra editar; isto aqui muda o tempo todo).

   ## Abrir mostra ONDE ELE PAROU, e o que ja leu (2026-10-25)

   Pedido dele: o usuario trocou de livro pra mostrar um defeito e depois nao
   sabia onde estava. A tela abria sempre no capitulo 1. Agora `iniciar()`
   pergunta `/api/leitura` — o capitulo e a frase em que o PLAYER esta, que
   recem-aberto e o ponto salvo — e abre ali, com a frase marcada. Os
   capitulos que ele ja ouviu ate o fim levam "lido" no seletor, e
   "Recomecar do zero" apaga essas marcas (pede confirmacao: e dado dele).

   ## O que ja foi ouvido fica grifado, e "lido" se marca na mao (1.3.0)

   Pedido dele: grifar o que ja foi ouvido, pra ver o trecho que pulou. O
   servidor decide o que conta como ouvido (ver o topo do `runtime.py`) e manda
   intervalos de `ord`: `/api/leitura` traz todos, o evento `ouvidas` traz cada
   pedaco novo. A tela so pinta.

   "Marcar capitulo como lido" age no capitulo MOSTRADO (o do seletor), e
   "Marcar livro como lido" em todos. Os dois viram "Desmarcar..." quando ja
   esta marcado, e toda marcacao oferece "Desfazer": desfazer "marcar o livro"
   nao e desmarcar tudo, e voltar a FOTO de antes — que e tirada aqui. */

App.tela({
  nome: "leitor",
  titulo: "Leitor",

  montar(el) {
    let capAtual = -1;
    let capitulos = [];
    let ultimoOrd = -1;
    let lidos = new Set();
    let concluido = false;
    // Capitulos com algo a OUVIR. Nao e `capitulos.length`: um capitulo so de
    // titulo (a "Parte 1" que e so o nome do livro) nunca pode ser lido, e
    // "2 de 4" nunca chegaria em 4.
    let totalOuvivel = 0;
    // Intervalos [de, ate] de `ord` ja ouvidos, em ordem (ver o topo).
    let ouvidas = [];
    let seguir = localStorage.getItem("seguir") !== "nao";

    // Um <h1> por tela: e o marco que quem usa leitor de tela procura pra saber
    // onde caiu. Aqui ele carrega o titulo do livro, que na barra de baixo vive
    // cortado por reticencias.
    el.append(criarTexto("h1", App.estado.titulo || "Leitor"), barraDoCapitulo());
    el.append(criar("article", "texto"));
    iniciar();

    App.ao("agora", aoAgora);
    App.ao("livro", () => iniciar());
    // O `status` so chega quando o WebSocket conecta — DEPOIS de a tela montar,
    // se ele deu F5 aqui. Sem isto a tela dizia "Nenhum livro aberto" com o
    // livro aberto e tocando.
    App.ao("status", () => iniciar());
    App.ao("leitura", (ev) => {
      if (ev.book_id !== App.estado.book_id) return;
      lidos = new Set(ev.capitulos_lidos);
      concluido = ev.concluido;
      totalOuvivel = ev.total_capitulos;
      ouvidas = ev.ouvidas || [];
      preencherSeletor();
      pintarProgresso();
      pintarOuvidas();
    });
    App.ao("ouvidas", (ev) => {
      if (ev.book_id !== App.estado.book_id) return;
      ouvidas.push([ev.de, ev.ate]);
      ouvidas.sort((x, y) => x[0] - y[0]);
      // Um pedaco tem uma ou duas frases: ir direto nelas pelo id, sem varrer
      // as 1300 do capitulo a cada frase que termina.
      for (let o = ev.de; o <= ev.ate; o++) document.getElementById(`f${o}`)?.classList.add("ouvida");
      pintarProgresso();
    });

    async function iniciar() {
      const st = App.estado;
      if (!st.livro_aberto) return semLivro();
      // Reabilita o cabecalho: `semLivro()` o esconde, e abrir um livro depois
      // disso chama `iniciar()` de novo — sem esta linha o seletor de capitulo
      // e o "Recomecar do zero" ficavam escondidos pelo resto da sessao, no livro que
      // ele acabou de abrir.
      el.querySelector(".leitor-topo").hidden = false;
      const [r, l] = await Promise.all([App.api("/api/capitulos"), App.api("/api/leitura")]);
      capitulos = r.capitulos || [];
      lidos = new Set(l.capitulos_lidos || []);
      concluido = !!l.concluido;
      totalOuvivel = l.total_capitulos || 0;
      ouvidas = l.ouvidas || [];
      preencherSeletor();
      pintarProgresso();
      // A posicao vem do `/api/leitura`, nao do ultimo `agora` em memoria: a
      // aba pode ter conectado ANTES de o livro abrir, e ai o `agora` dela e
      // de outro livro (ou nenhum) — que era o "abre sempre no capitulo 1".
      capAtual = -1;
      await mostrarCapitulo(l.capitulo ?? 0);
      if (l.ord != null) destacar(l.ord);
      if (l.retomado) marcarParada(l.ord);
    }

    /** A frase onde ele parou ganha um rotulo visivel ate a leitura andar. */
    function marcarParada(ord) {
      const alvo = document.getElementById(`f${ord}`);
      if (!alvo) return;
      alvo.classList.add("parou");
      App.avisar("Você parou aqui. Aperte Tocar para continuar.");
    }

    function semLivro() {
      const art = el.querySelector(".texto");
      const p = criarTexto("p", "Nenhum livro aberto.", "stub");
      const a = criarTexto("a", "Escolher na Biblioteca", "");
      a.href = "#biblioteca";
      p.append(document.createElement("br"), a);
      art.replaceChildren(p);
      el.querySelector(".leitor-topo").hidden = true;
    }

    // -- cabecalho ---------------------------------------------------------
    function barraDoCapitulo() {
      const div = criar("div", "leitor-topo");

      const rot = criar("label", "so-leitor");
      rot.htmlFor = "sel-cap";
      rot.textContent = "Capítulo";

      const sel = criar("select");
      sel.id = "sel-cap";
      sel.addEventListener("change", () => {
        const idx = Number(sel.value);
        mostrarCapitulo(idx);
        // Trocar de capitulo no seletor MOVE a leitura, nao so a rolagem: se
        // so rolasse, o audio continuaria no capitulo antigo e o destaque
        // sumiria da tela — parece travamento.
        const cap = capitulos.find((c) => c.idx === idx);
        // `inicio_ord`, nunca um indice: ver o aviso em `runtime.capitulos()`.
        if (cap && cap.inicio_ord != null) App.comando("ir_para", { ord: cap.inicio_ord });
      });

      const b = criar("button");
      b.type = "button";
      b.id = "b-seguir";
      b.textContent = "Seguir a leitura";
      b.setAttribute("aria-pressed", String(seguir));
      b.addEventListener("click", () => {
        seguir = !seguir;
        b.setAttribute("aria-pressed", String(seguir));
        localStorage.setItem("seguir", seguir ? "sim" : "nao");
        if (seguir) rolarAte(document.querySelector(".frase.falando"));
      });

      // "Marcar aqui" saiu da tela em 2026-10-25 (decisao dele): o marcador era
      // gravado e NENHUMA tela o listava, entao o botao dizia "Marcado." e o
      // marcador sumia. O verbo `marcar` do runtime e a tabela `marcadores`
      // ficam, inertes, ate se decidir completar (lista + ir ate) ou apagar.

      const bCap = criar("button");
      bCap.type = "button";
      bCap.id = "b-cap-lido";
      bCap.addEventListener("click", () =>
        lidos.has(capAtual)
          ? marcar({ capitulo: capAtual, lido: false }, "Capítulo desmarcado.")
          : marcar({ capitulo: capAtual, lido: true }, "Capítulo marcado como lido."),
      );

      const bLivro = criar("button");
      bLivro.type = "button";
      bLivro.id = "b-livro-lido";
      bLivro.addEventListener("click", () =>
        concluido
          ? marcar({ livro: false }, "Livro desmarcado: nenhum capítulo conta como lido.")
          : marcar({ livro: true }, "Livro marcado como lido."),
      );

      const z = criar("button", "botao-perigo");
      z.type = "button";
      z.textContent = "Recomeçar do zero";
      z.addEventListener("click", recomecar);

      // `role=status`: muda quando um capitulo termina, e isso e raro e util
      // de ouvir — o contrario do texto corrido (ver o topo do arquivo).
      const prog = criar("p", "leitor-progresso");
      prog.id = "leitor-progresso";
      prog.setAttribute("role", "status");

      // O "Desfazer" fica ate a proxima marcacao: sumir sozinho em N segundos
      // tiraria o botao de quem le devagar ou navega no teclado.
      const desfazer = criar("p", "leitor-desfazer");
      desfazer.id = "leitor-desfazer";
      desfazer.hidden = true;

      div.append(rot, sel, bCap, b, bLivro, z, prog, desfazer);
      return div;
    }

    /** Marca ou desmarca, e oferece desfazer com a foto de ANTES. */
    async function marcar(pedido, feito) {
      const foto = { capitulos_lidos: [...lidos], concluido };
      const r = await App.api("/api/lido", pedido);
      if (r.ok === false) return; // o motivo ja foi mostrado pela casca
      aplicarLidos(r);
      const p = el.querySelector("#leitor-desfazer");
      const voltar = criarTexto("button", "Desfazer");
      voltar.type = "button";
      voltar.addEventListener("click", async () => {
        const v = await App.api("/api/lido", { restaurar: foto });
        if (v.ok === false) return;
        aplicarLidos(v);
        p.hidden = true;
        App.avisar("Desfeito.");
        // O botao some com o foco nele; devolver ao que foi apertado antes.
        el.querySelector(pedido.livro === undefined ? "#b-cap-lido" : "#b-livro-lido")?.focus();
      });
      p.replaceChildren(criarTexto("span", feito + " "), voltar);
      p.hidden = false;
      App.avisar(feito);
    }

    function aplicarLidos(r) {
      lidos = new Set(r.capitulos_lidos || []);
      concluido = !!r.concluido;
      preencherSeletor();
      pintarProgresso();
    }

    async function recomecar() {
      const sim = await App.confirmar({
        titulo: "Recomeçar este livro do zero?",
        texto:
          "Apaga onde você parou, o grifo do que já foi ouvido e as marcas de lido deste livro. " +
          "O áudio já narrado continua guardado.",
        sim: "Recomeçar do zero",
      });
      if (!sim) return;
      const r = await App.api("/api/recomecar", {});
      if (r.ok === false) return; // o motivo ja foi mostrado pela casca
      lidos = new Set();
      concluido = false;
      ouvidas = [];
      preencherSeletor();
      pintarProgresso();
      pintarOuvidas();
      el.querySelector("#leitor-desfazer").hidden = true;
      el.querySelector(".frase.parou")?.classList.remove("parou");
      capAtual = -1;
      ultimoOrd = -1;
      await mostrarCapitulo(r.capitulo ?? 0);
      if (r.ord != null) destacar(r.ord);
      App.avisar("Pronto: o livro volta do começo.");
    }

    function pintarProgresso() {
      const p = document.getElementById("leitor-progresso");
      if (!p) return;
      let txt = "";
      if (concluido) txt = "Livro lido até o fim.";
      else if (lidos.size) txt = `${lidos.size} de ${totalOuvivel} capítulos lidos.`;
      // A legenda do grifo: sem ela, o sublinhado pontilhado e um enigma.
      if (ouvidas.length) txt += (txt ? " " : "") + "Sublinhado pontilhado: trecho já ouvido.";
      p.textContent = txt;

      const bCap = el.querySelector("#b-cap-lido");
      const cap = capitulos.find((c) => c.idx === capAtual);
      // Capitulo so de titulo nao tem o que ouvir — nem o que marcar.
      bCap.disabled = !cap || cap.inicio_ord == null;
      bCap.textContent = lidos.has(capAtual) ? "Desmarcar capítulo lido" : "Marcar capítulo como lido";
      el.querySelector("#b-livro-lido").textContent = concluido
        ? "Desmarcar livro lido"
        : "Marcar livro como lido";
    }

    /** Pinta o grifo no capitulo na tela. Frases e intervalos estao em ordem
     *  de `ord`, entao uma passada so, sem busca por frase. */
    function pintarOuvidas() {
      let k = 0;
      for (const s of el.querySelectorAll(".texto .frase")) {
        const o = Number(s.dataset.ord);
        while (k < ouvidas.length && ouvidas[k][1] < o) k++;
        s.classList.toggle("ouvida", k < ouvidas.length && ouvidas[k][0] <= o);
      }
    }

    function preencherSeletor() {
      const sel = document.getElementById("sel-cap");
      sel.replaceChildren();
      for (const c of capitulos) {
        const o = criar("option");
        o.value = String(c.idx);
        const nome = c.titulo ? `${c.humano}. ${c.titulo}` : `Capítulo ${c.humano}`;
        // Texto, nao so um icone: o <option> nao aceita estilo confiavel e o
        // leitor de tela le exatamente isto.
        o.textContent = lidos.has(c.idx) ? `${nome} — lido` : nome;
        sel.append(o);
      }
      if (capAtual >= 0) sel.value = String(capAtual);
    }

    // -- texto -------------------------------------------------------------
    async function mostrarCapitulo(idx) {
      if (idx === capAtual) return;
      const art = el.querySelector(".texto");
      art.replaceChildren(criarTexto("p", "Carregando…", "fraco"));

      const r = await App.api(`/api/capitulo/${idx}`);
      capAtual = idx;
      document.getElementById("sel-cap").value = String(idx);

      const frag = document.createDocumentFragment();
      for (const f of r.frases) {
        // <span> e nao <button>: sao milhares por capitulo, e um capitulo com
        // 1300 botoes na ordem de tabulacao tornaria o Tab inutil na pagina.
        // O clique funciona; quem navega no teclado usa as setas, que movem a
        // LEITURA (e mais direto do que tabular ate a frase).
        const s = criar("span", "frase");
        s.id = `f${f.ord}`;
        s.dataset.ord = String(f.ord);
        if (f.idioma) s.lang = f.idioma; // o leitor de tela troca de voz junto
        s.textContent = f.texto + " ";
        frag.append(s);
      }
      art.replaceChildren(frag);
      pintarOuvidas();
      pintarProgresso(); // o botao "Marcar capitulo" segue o capitulo mostrado

      const cap = capitulos.find((c) => c.idx === idx);
      anunciar(cap ? `Capítulo ${cap.humano}${cap.titulo ? ": " + cap.titulo : ""}` : "");
      if (ultimoOrd >= 0) destacar(ultimoOrd);
    }

    function aoAgora(ev) {
      if (ev.estado === "tocando") el.querySelector(".frase.parou")?.classList.remove("parou");
      if (ev.capitulo !== capAtual) mostrarCapitulo(ev.capitulo).then(() => destacar(ev.ord));
      else destacar(ev.ord);
    }

    function destacar(ord) {
      // So pula se o destaque JA esta na tela: um `agora` que chega com o
      // capitulo ainda em "Carregando…" grava o ord sem achar o <span>, e a
      // chamada seguinte com o mesmo ord nao pode desistir por isso.
      if (ord === ultimoOrd && document.getElementById(`f${ord}`)?.classList.contains("falando")) return;
      ultimoOrd = ord;
      const anterior = el.querySelector(".frase.falando");
      if (anterior) {
        anterior.classList.remove("falando");
        anterior.removeAttribute("aria-current");
      }
      const alvo = document.getElementById(`f${ord}`);
      if (!alvo) return; // frase de outro capitulo: o `agora` seguinte resolve
      alvo.classList.add("falando");
      // Cor sozinha nao marca nada pra quem nao a distingue (regra 3 do CSS) —
      // `aria-current` diz "e esta" a quem usa leitor de tela, e o CSS poe
      // borda alem do fundo.
      alvo.setAttribute("aria-current", "true");
      if (seguir) rolarAte(alvo);
    }

    function rolarAte(alvo) {
      if (!alvo) return;
      const parado = matchMedia("(prefers-reduced-motion: reduce)").matches;
      alvo.scrollIntoView({ block: "center", behavior: parado ? "auto" : "smooth" });
    }

    function anunciar(txt) {
      const s = document.getElementById("cap-anuncio");
      if (s) s.textContent = txt;
    }

    // Clique numa frase move a leitura pra ela. Delegado no <article>: um
    // ouvinte, nao 1300.
    el.querySelector(".texto").addEventListener("click", (e) => {
      const alvo = e.target.closest(".frase");
      if (alvo) App.comando("ir_para", { ord: Number(alvo.dataset.ord) });
    });

    // A troca de capitulo E anunciada (rara e util); o texto corrido NAO
    // (leitor de tela lendo por cima do audiobook — ver o topo do arquivo).
    const anuncio = criar("div", "so-leitor");
    anuncio.id = "cap-anuncio";
    anuncio.setAttribute("aria-live", "polite");
    el.append(anuncio);
  },
});

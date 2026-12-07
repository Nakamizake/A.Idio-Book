/* =========================================================================
   A.Idio Book — a casca: token, conexao, roteador, atalhos e a barra do player.

   Sem npm, sem build, sem framework: JS de navegador direto. Nao e austeridade
   por gosto — o instalador do M9 e um Inno Setup com uma pasta do PyInstaller
   dentro, e uma `node_modules` ali seria peso e superficie a mais pra manter
   pelos proximos anos num app que uma pessoa so usa.

   ## O token nao mora na URL, mas sobrevive a um F5

   O servidor abre a pagina em `/?t=<token>`. A primeira coisa que o JS faz e
   guardar o token e **apagar a query da barra de enderecos** (`replaceState`).
   Assim o token nao vai parar no historico do navegador nem num print de tela
   que ele mande pra pedir ajuda. Ele continua valendo so enquanto o processo
   estiver de pe — cada execucao gera outro.

   So que apagar da barra tinha um custo que ninguem tinha visto: **recarregar
   a pagina** (F5, Ctrl+R, ou o navegador restaurando a aba) volta pro endereco
   SEM o token, e ai todo `fetch` da 403 e o WebSocket tenta abrir `ws?t=` pra
   sempre. E o "desconectado, tentando novamente" que ele relatou, com as telas
   vazias por tras. Nao era sessao expirada nenhuma: o token existia, so nao
   estava mais em lugar nenhum que a pagina soubesse ler.

   Por isso ele passa tambem pelo `sessionStorage`, que e o unico armazenamento
   com exatamente o tempo de vida certo aqui: sobrevive ao reload, e por aba, e
   morre quando ele fecha a aba. `localStorage` guardaria um token morto entre
   execucoes; a URL nao guarda nada.

   ## Uma conexao WebSocket para o app inteiro

   Nao uma por tela. O evento mais quente (`agora`, o destaque da frase) chega a
   4 Hz, e cada tela se inscreve no que lhe interessa. Se a conexao cair — o app
   fechou, o PC dormiu — a casca reconecta sozinha com espera crescente e diz na
   tela que esta desligada; travar em silencio seria o pior resultado, porque a
   UI continuaria mostrando o ultimo quadro como se fosse o atual.

   ## As telas se registram aqui

   Cada arquivo em `telas/` chama `App.tela({...})`. A casca nao conhece
   nenhuma delas por nome — quem some do HTML some do menu, e nada quebra.
   ========================================================================= */

const App = (() => {
  const telas = new Map();
  const ouvintes = new Map(); // tipo de evento -> [callback]
  let estado = {}; // ultimo `status` recebido
  let ws = null;
  let tentativas = 0;
  let atual = "";
  let limpar = null; // o que a tela atual pediu pra desfazer ao sair

  // -- token ---------------------------------------------------------------
  const CHAVE_TOKEN = "aidio-token";

  // `sessionStorage` levanta em navegador com dados de site bloqueados. Um app
  // que nao abre por causa do armazenamento seria pior do que um que perde o
  // token no F5, entao os dois lados falham em silencio.
  function guardado(valor) {
    try {
      if (valor === undefined) return sessionStorage.getItem(CHAVE_TOKEN) || "";
      sessionStorage.setItem(CHAVE_TOKEN, valor);
    } catch (e) {
      /* sem armazenamento: segue com o que veio na URL */
    }
    return valor || "";
  }

  const params = new URLSearchParams(location.search);
  // A URL manda quando ela traz token: e ela que carrega o token da execucao
  // ATUAL. O armazenamento so entra quando a URL nao tem nada — o caso do F5.
  const token = params.get("t") ? guardado(params.get("t")) : guardado();
  if (params.has("t")) {
    // Fora da barra de enderecos, do historico e de qualquer print de tela.
    history.replaceState(null, "", location.pathname + location.hash);
  }

  // -- API -----------------------------------------------------------------
  async function api(caminho, corpo) {
    const opc = { headers: { "X-Aidio-Token": token } };
    if (corpo !== undefined) {
      opc.method = "POST";
      opc.headers["Content-Type"] = "application/json";
      opc.body = JSON.stringify(corpo);
    }
    const r = await fetch(caminho, opc);
    if (!r.ok) {
      const txt = r.status === 403 ? "sessao expirada — reabra o app" : `falha ${r.status}`;
      avisar(txt, true);
      throw new Error(txt);
    }
    return r.json();
  }

  /** Comando de player. Vai pelo WebSocket quando ele esta de pe, e cai no
   *  POST quando nao — mas nos DOIS casos devolve a resposta de verdade.
   *
   *  Antes o caminho do WebSocket devolvia `{ok: true}` na hora, sem esperar
   *  ninguem: um comando recusado pelo servidor (o mais comum: "nenhum livro
   *  aberto") chegava a tela como sucesso. Era por isso que "Marcar aqui"
   *  respondia "Marcado." sem livro nenhum, e por isso que um botao sem efeito
   *  nao tinha como se explicar. O `eco` casa pergunta com resposta; o servidor
   *  ja sabia devolver, so ninguem pedia. */
  let proximoEco = 0;
  const pendentes = new Map();

  function comando(verbo, extra = {}) {
    const msg = { verbo, ...extra };
    if (!ws || ws.readyState !== WebSocket.OPEN) return api("/api/comando", msg);

    const eco = String(++proximoEco);
    ws.send(JSON.stringify({ ...msg, eco }));
    return new Promise((resolve) => {
      // Teto de espera: sem ele, um comando cuja resposta se perdeu (conexao
      // caindo entre o envio e a volta) deixaria a promessa pendurada pra
      // sempre, e quem a espera pra reabilitar um botao nunca reabilitaria.
      const relogio = setTimeout(() => {
        pendentes.delete(eco);
        resolve({ ok: false, erro: "o programa não respondeu" });
      }, 10000);
      pendentes.set(eco, (r) => {
        clearTimeout(relogio);
        resolve(r);
      });
    });
  }

  /** Solta todo mundo que espera resposta. A conexao caiu: ela nao vem mais. */
  function desistirDosPendentes() {
    for (const [eco, resolver] of pendentes) {
      pendentes.delete(eco);
      resolver({ ok: false, erro: "sem conexão com o programa" });
    }
  }

  /** URL com o token na query — para `<a href>`, `<audio src>` e `<img src>`.
   *
   * ⚠️ Necessario sempre que quem busca a URL **nao e o nosso `fetch`**. O
   * `api()` poe o token no cabecalho, mas navegacao de link, `<audio>` e
   * `<img>` nao mandam cabecalho nenhum — e ai o servidor devolve 403.
   * Foi assim que os botoes "Baixar" da tela Exportar nasceram quebrados: o
   * `href` estava certo, o endpoint estava certo, e o clique dava 403. Conferir
   * o atributo e o endpoint separadamente nao pega isso; so clicando.
   */
  function comToken(caminho) {
    const sep = caminho.includes("?") ? "&" : "?";
    return `${caminho}${sep}t=${encodeURIComponent(token)}`;
  }

  // -- eventos -------------------------------------------------------------
  //
  // Cada inscricao guarda QUEM a fez. Sem isso havia um vazamento silencioso:
  // as telas se inscrevem dentro de `montar()`, e `montar()` roda toda vez que
  // ele entra na tela — visitar a Biblioteca cinco vezes deixava cinco copias
  // de `carregar` ouvindo o evento `biblioteca`, e cada uma disparava um par de
  // requisicoes. Nada quebrava; so ficava cinco vezes mais lento a cada volta,
  // que e o tipo de defeito que so aparece depois de meia hora de uso.
  let montando = "";

  function ao(tipo, cb) {
    if (!ouvintes.has(tipo)) ouvintes.set(tipo, []);
    ouvintes.get(tipo).push({ cb, dono: montando });
  }

  function esquecerDe(dono) {
    if (!dono) return;
    for (const [tipo, lista] of ouvintes) {
      ouvintes.set(
        tipo,
        lista.filter((o) => o.dono !== dono)
      );
    }
  }

  function despachar(ev) {
    for (const { cb } of ouvintes.get(ev.tipo) || []) {
      try {
        cb(ev);
      } catch (e) {
        console.error("ouvinte de", ev.tipo, "falhou:", e);
      }
    }
  }

  // -- conexao -------------------------------------------------------------
  function conectar() {
    const proto = location.protocol === "https:" ? "wss:" : "ws:";
    // O token vai na query aqui porque o WebSocket do navegador nao permite
    // mandar cabecalho na abertura. Mesmo valor, mesma checagem no servidor.
    ws = new WebSocket(`${proto}//${location.host}/ws?t=${encodeURIComponent(token)}`);

    ws.onopen = () => {
      tentativas = 0;
      ligado(true);
    };

    ws.onmessage = (e) => {
      const ev = JSON.parse(e.data);
      if (ev.tipo === "status") {
        estado = ev;
        aplicarAcessibilidade(ev.acessibilidade);
      }
      if (ev.tipo === "agora") estado.agora = ev;
      // A saida tambem vem dentro de cada `agora`, mas o evento proprio chega
      // antes — e e o que faz o "Ouvindo em…" aparecer no mesmo instante.
      if (ev.tipo === "saida") {
        estado.saida = ev;
        if (estado.agora) estado.agora.saida = ev;
      }
      // `livro` chega quando outro livro e aberto. Sem tratar aqui, o `estado`
      // continuava com o retrato de quando a aba conectou e a barra mostrava
      // "(sem titulo)" com o livro tocando — o `status` completo so vem quando
      // uma conexao NOVA e feita, e abrir um livro nao reconecta nada.
      if (ev.tipo === "livro") {
        Object.assign(estado, {
          livro_aberto: true,
          book_id: ev.book_id,
          titulo: ev.titulo,
          agora: null,
        });
      }
      if (ev.tipo === "resposta") {
        const resolver = pendentes.get(ev.eco);
        if (resolver) {
          pendentes.delete(ev.eco);
          resolver(ev);
        }
        // O erro aparece AQUI, num lugar so. Quem chamou o comando anuncia o
        // sucesso; deixar os dois lados anunciarem a falha daria duas caixas
        // dizendo a mesma coisa.
        if (ev.ok === false && ev.erro) avisar(ev.erro, true);
        return;
      }
      if (ev.tipo === "erro") avisar(ev.msg, true);
      if (ev.tipo === "aviso") avisar(ev.msg, false);
      if (["agora", "status", "livro", "saida"].includes(ev.tipo)) pintarBarra();
      despachar(ev);
    };

    ws.onclose = (e) => {
      desistirDosPendentes();
      // 4403 = o servidor recusou o token. Tentar de novo NUNCA vai funcionar:
      // cada execucao do app gera um token novo, entao uma aba antiga aberta
      // depois de reiniciar fica pra sempre em "desconectado — tentando de
      // novo", sem dizer o que fazer. Isso e um beco sem saida pra quem nao e
      // tecnico: a mensagem tem que dizer a acao, e o loop tem que parar.
      if (e.code === 4403) {
        ligado(false, "esta janela expirou — feche e abra o A.Idio Book de novo");
        return;
      }
      ligado(false);
      // Espera crescente ate 10 s: reconectar em loop apertado com o servidor
      // morto so gasta CPU — e "nao pode pesar" vale tambem quando falha.
      const espera = Math.min(10000, 500 * 2 ** tentativas++);
      setTimeout(conectar, espera);
    };

    ws.onerror = () => ws.close();
  }

  function ligado(sim, msg = "desconectado — tentando de novo…") {
    const el = document.getElementById("conexao");
    if (!el) return;
    el.dataset.ligado = sim ? "sim" : "nao";
    el.textContent = sim ? "" : msg;
  }

  // -- acessibilidade ------------------------------------------------------
  /** Escreve `acessibilidade` do app.yaml nas variaveis que a folha inteira usa. */
  function aplicarAcessibilidade(a) {
    if (!a) return;
    const t = Math.min(1.6, Math.max(0.85, Number(a.tamanho_fonte) || 1));
    document.documentElement.style.setProperty("--fs-base", `${t}rem`);
    document.documentElement.dataset.contraste = a.alto_contraste ? "alto" : "normal";
    // `auto` = sem atributo, e ai o @media prefers-color-scheme decide.
    if (a.tema === "claro" || a.tema === "escuro") {
      document.documentElement.dataset.tema = a.tema;
    } else {
      delete document.documentElement.dataset.tema;
    }
  }

  // -- avisos --------------------------------------------------------------
  function avisar(msg, erro = false) {
    const cx = document.getElementById("avisos");
    if (!cx) return;
    const el = document.createElement("div");
    el.className = "aviso" + (erro ? " erro" : "");
    // A palavra vem no texto, nao so na cor da borda: alto contraste existe
    // justamente pra quem a cor nao resolve.
    el.textContent = (erro ? "Erro: " : "") + msg;
    cx.append(el);
    setTimeout(() => el.remove(), erro ? 12000 : 6000);
  }

  // -- roteador ------------------------------------------------------------
  function tela(def) {
    telas.set(def.nome, def);
  }

  function irPara(nome) {
    if (!telas.has(nome)) nome = telas.keys().next().value;
    if (!nome) return;
    // A URL e a fonte da verdade da tela atual. Sem esta linha, `App.irPara`
    // chamado por codigo (a Biblioteca manda pro Leitor ao abrir um livro)
    // trocava o conteudo e deixava o hash para tras: recarregar a pagina, ou
    // apertar Voltar, jogava ele numa tela diferente da que estava vendo.
    // Escrever o hash dispara `hashchange`, que chama esta funcao de novo — e
    // ai a comparacao acima ja bate e o desenho acontece uma vez so.
    if (location.hash.slice(1) !== nome) {
      location.hash = nome;
      return;
    }
    // Desmonta a anterior ANTES de trocar o DOM: solta as inscricoes dela e
    // roda a limpeza que ela pediu (a tela Desempenho tem um `setInterval`
    // perguntando o medidor de segundo em segundo — orfao, ele bateria no
    // servidor pra sempre, e um por visita).
    if (limpar) {
      try {
        limpar();
      } catch (e) {
        console.error("limpeza da tela", atual, "falhou:", e);
      }
      limpar = null;
    }
    esquecerDe(atual);

    atual = nome;
    for (const a of document.querySelectorAll("nav.abas a")) {
      const ativo = a.dataset.tela === nome;
      if (ativo) a.setAttribute("aria-current", "page");
      else a.removeAttribute("aria-current");
    }
    // A tela recebe `.limite` (a coluna de largura maxima), nao o `<main>`: a
    // casca continua dona da margem e do scroll, e nenhuma tela precisa saber
    // disso pra ficar alinhada com as outras.
    const alvo = document.querySelector("#conteudo .limite");
    alvo.replaceChildren();
    const def = telas.get(nome);
    document.title = `${def.titulo} — A.Idio Book`;
    // O foco vai pro conteudo: sem isto, quem navega no teclado troca de tela e
    // o foco continua na aba antiga — o leitor de tela nao anuncia nada.
    document.getElementById("conteudo").focus({ preventScroll: true });
    // `montar` pode devolver uma funcao de limpeza (timers, etc.). As
    // inscricoes via `App.ao` sao soltas sozinhas — nao precisa devolver nada
    // so por causa delas.
    montando = nome;
    try {
      limpar = def.montar(alvo) || null;
    } finally {
      montando = "";
    }
  }

  function montarMenu() {
    const nav = document.querySelector("nav.abas");
    nav.replaceChildren();
    for (const [nome, def] of telas) {
      const a = document.createElement("a");
      a.href = `#${nome}`;
      a.dataset.tela = nome;
      a.textContent = def.titulo;
      nav.append(a);
    }
  }

  // -- atalhos -------------------------------------------------------------
  /** Atalhos globais. Nunca disparam enquanto ele digita num campo. */
  function atalhos(e) {
    const alvo = e.target;
    const digitando =
      alvo.matches("input, textarea, select") || alvo.isContentEditable;
    if (digitando || e.ctrlKey || e.altKey || e.metaKey) return;

    const acoes = {
      " ": () => comando("alternar"),
      ArrowRight: () => comando("proxima_frase"),
      ArrowLeft: () => comando("frase_anterior"),
      ArrowUp: () => comando("acelerar", { passos: 1 }),
      ArrowDown: () => comando("acelerar", { passos: -1 }),
      PageDown: () => comando("proximo_capitulo"),
      PageUp: () => comando("capitulo_anterior"),
      "?": () => irPara("ajustes"),
    };
    const acao = acoes[e.key];
    if (!acao) return;
    e.preventDefault(); // Espaco rolaria a pagina; seta moveria o scroll.
    acao();
  }

  /** Teclas de midia do teclado dele (play/pause, faixa anterior/proxima). O
   *  `mediaSession` so responde depois que a aba tocou audio — como quem toca e
   *  o processo Python e nao a aba, registramos assim mesmo: onde funcionar, e
   *  de graca; onde nao, os atalhos acima cobrem. */
  function teclasDeMidia() {
    if (!("mediaSession" in navigator)) return;
    const mapa = {
      play: () => comando("retomar"),
      pause: () => comando("pausar"),
      nexttrack: () => comando("proximo_capitulo"),
      previoustrack: () => comando("capitulo_anterior"),
      seekforward: () => comando("proxima_frase"),
      seekbackward: () => comando("frase_anterior"),
    };
    for (const [acao, fn] of Object.entries(mapa)) {
      try {
        navigator.mediaSession.setActionHandler(acao, fn);
      } catch {
        /* acao nao suportada neste navegador — segue */
      }
    }
  }

  // -- barra do player -----------------------------------------------------
  function pintarBarra() {
    const a = estado.agora;
    const barra = document.getElementById("barra");
    barra.hidden = !estado.livro_aberto && !a;
    if (barra.hidden) return;

    // O titulo vem do `livro`/`status` e o resto vem do `agora`. Sao dois
    // eventos diferentes e chegam em momentos diferentes: entre abrir o livro e
    // a primeira frase sair, so o titulo existe — e e justamente o instante em
    // que ele precisa ver que o app entendeu qual livro abrir.
    document.getElementById("titulo-agora").textContent = estado.titulo || "(sem título)";
    if (!a) return;

    document.getElementById("frase-agora").textContent = a.texto || "";
    // Barra = capitulo; o livro vai escrito ao lado. `?? percentual`: um
    // status de antes da 1.5.3 nao traz o do capitulo.
    const cap = a.percentual_capitulo ?? a.percentual ?? 0;
    document.getElementById("preencher").style.width = `${(cap * 100).toFixed(2)}%`;
    document.getElementById("progresso").setAttribute("aria-valuenow", String(Math.round(cap * 100)));
    document.getElementById("pct-livro").textContent = `${Math.floor((a.percentual || 0) * 100)}% do livro`;

    const tocando = a.estado === "tocando";
    const b = document.getElementById("b-alternar");
    // "Preparando…" existe porque medi a espera: do clique ao primeiro som
    // foram **7 s** num capitulo ainda nao sintetizado (o estado `carregando`
    // do M5, que e a sintese da primeira frase acontecendo). Com o rotulo
    // parado em "Tocar" esses 7 s sao indistinguiveis de um botao quebrado — e
    // ele clicaria de novo, o que hoje pausa o que estava prestes a comecar.
    b.textContent = tocando ? "Pausar" : a.estado === "carregando" ? "Preparando…" : "Tocar";
    // O rotulo diz a ACAO, e o aria-pressed diz o ESTADO — sem os dois, um
    // leitor de tela anuncia "Pausar" sem dizer se esta tocando ou nao.
    b.setAttribute("aria-pressed", String(tocando));
    document.getElementById("velocidade-agora").textContent = `${a.velocidade}x`;

    // Com o audio no celular os botoes continuam valendo (o servidor os manda
    // pro celular); o que muda e dizer ONDE esta tocando, e oferecer a volta.
    const s = a.saida || estado.saida || { no_pc: true };
    document.getElementById("saida").hidden = !!s.no_pc;
    document.getElementById("saida-texto").textContent = s.no_pc ? "" : `Ouvindo em ${s.nome}`;
  }

  function ligarBarra() {
    const cliques = {
      "b-anterior": () => comando("frase_anterior"),
      "b-alternar": () => comando("alternar"),
      "b-proxima": () => comando("proxima_frase"),
      "b-devagar": () => comando("acelerar", { passos: -1 }),
      "b-rapido": () => comando("acelerar", { passos: 1 }),
    };
    for (const [id, fn] of Object.entries(cliques)) {
      document.getElementById(id).addEventListener("click", fn);
    }
    document.getElementById("b-ouvir-aqui").addEventListener("click", async () => {
      const r = await api("/api/ouvir_aqui", {});
      if (r.ok === false) avisar(r.erro || "Não deu pra trazer o áudio de volta.", true);
    });
  }

  // -- caixas de dialogo --------------------------------------------------
  //
  // HTML nosso, e nao MessageBox/`confirm()` do navegador, porque o tamanho de
  // fonte e o alto contraste que ele configurou tem que valer nas caixas
  // tambem — e elas sao justamente o que ele precisa ler antes de decidir.
  //
  // Uma funcao so monta todas: o Tab preso dentro, o Esc e o foco devolvido
  // sao o que separa uma caixa usavel no teclado de uma armadilha, e dois
  // jeitos de fazer isso divergiriam na primeira correcao.
  //
  // Devolve uma promessa com o `valor` do botao escolhido, ou `null` no Esc.
  function caixa({ id, titulo, texto, botoes, extra = null }) {
    const existente = document.getElementById(id);
    if (existente) return Promise.resolve(null);

    return new Promise((resolver) => {
      const focoAnterior = document.activeElement;
      const fundo = criar("div", "modal-fundo");
      fundo.id = id;
      const dialogo = criar("div", "modal");
      dialogo.setAttribute("role", "dialog");
      dialogo.setAttribute("aria-modal", "true");
      dialogo.setAttribute("aria-labelledby", `${id}-titulo`);

      const h = criarTexto("h2", titulo);
      h.id = `${id}-titulo`;

      function fechar(valor) {
        removeEventListener("keydown", tecla, true);
        fundo.remove();
        focoAnterior?.focus?.();
        resolver(valor);
      }

      function tecla(e) {
        if (e.key === "Escape") {
          e.preventDefault();
          fechar(null);
        }
        if (e.key !== "Tab") return;
        // Prende o Tab dentro da caixa: sem isto o foco sai pra pagina atras,
        // e quem navega no teclado fica preso num dialogo que nao consegue ver.
        const focaveis = dialogo.querySelectorAll("button, input");
        const [primeiro] = focaveis;
        const ultimo = focaveis[focaveis.length - 1];
        if (e.shiftKey && document.activeElement === primeiro) {
          e.preventDefault();
          ultimo.focus();
        } else if (!e.shiftKey && document.activeElement === ultimo) {
          e.preventDefault();
          primeiro.focus();
        }
      }

      const linha = criar("div", "modal-botoes");
      for (const b of botoes) {
        const el = criar("button", b.classe || "");
        el.type = "button";
        el.textContent = b.rotulo;
        el.addEventListener("click", () => fechar(b.valor));
        linha.append(el);
      }

      dialogo.append(h, criarTexto("p", texto));
      if (extra) dialogo.append(extra);
      dialogo.append(linha);
      fundo.append(dialogo);
      document.body.append(fundo);
      addEventListener("keydown", tecla, true);
      // Foco no botao marcado como `foco` — numa acao destrutiva, e o que
      // DESISTE: um Enter distraido nao pode apagar nada.
      const i = Math.max(0, botoes.findIndex((b) => b.foco));
      linha.children[i].focus();
    });
  }

  /** Pergunta sim/nao. Resolve `true` so no botao de confirmar. */
  async function confirmar({ titulo, texto, sim, nao = "Cancelar" }) {
    const v = await caixa({
      id: "caixa-confirmar",
      titulo,
      texto,
      botoes: [
        { rotulo: nao, valor: false, foco: true },
        { rotulo: sim, valor: true, classe: "botao-perigo" },
      ],
    });
    return v === true;
  }

  // Chamada pelo Python (`janela.evaluate_js`) quando ele clica no X e a
  // preferencia e "perguntar".
  async function perguntarSaida() {
    if (document.getElementById("caixa-saida")) return;

    const lembrar = criar("input");
    lembrar.type = "checkbox";
    lembrar.id = "caixa-lembrar";
    const rot = criar("label");
    rot.htmlFor = "caixa-lembrar";
    rot.textContent = "Fazer sempre isso e não perguntar de novo";
    const opcao = criar("div", "campo");
    opcao.append(lembrar, rot);

    const acao = await caixa({
      id: "caixa-saida",
      titulo: "Fechar o A.Idio Book?",
      texto:
        "“Continuar tocando” minimiza a janela e a leitura segue. " +
        "Ela volta pelo botão na barra de tarefas.",
      extra: opcao,
      botoes: [
        { rotulo: "Continuar tocando", valor: "continuar", classe: "primario", foco: true },
        { rotulo: "Fechar o programa", valor: "sair" },
      ],
    });
    if (acao === null) return; // Esc = desistir de fechar; a janela ja foi cancelada
    if (lembrar.checked) {
      // Grava a ESCOLHA, nao "nao perguntar": guardar so o "nao perguntar"
      // deixaria o app sem saber o que fazer no proximo X.
      await api("/api/ajustes", { "app.yaml": { janela: { ao_fechar: acao } } }).catch(() => {});
    }
    await api("/api/janela", { acao }).catch(() => {});
  }

  // -- inicio --------------------------------------------------------------
  function iniciar() {
    montarMenu();
    ligarBarra();
    addEventListener("hashchange", () => irPara(location.hash.slice(1)));
    addEventListener("keydown", atalhos);
    teclasDeMidia();
    irPara(location.hash.slice(1) || "biblioteca");
    conectar();
  }

  return {
    api,
    comToken,
    comando,
    ao,
    tela,
    irPara,
    avisar,
    iniciar,
    perguntarSaida, // chamada pelo Python quando ele clica no X
    confirmar,
    get estado() {
      return estado;
    },
  };
})();

addEventListener("DOMContentLoaded", App.iniciar);

/* --------------------------------------------------------------------------
   Auxiliares de DOM, no escopo global e definidos UMA vez.

   Cada tela e um <script> classico separado, entao todas compartilham o escopo
   global: se duas declarassem `const criar = ...`, a segunda derrubaria a
   pagina com SyntaxError de redeclaracao — e o sintoma seria "a tela X sumiu do
   menu", longe da causa. Moram aqui por isso.

   `criarTexto` usa `textContent` e nao `innerHTML` de proposito: titulo de
   livro vem do metadado do PDF, que e texto de terceiro. Sem OCR e sem LLM
   nada aqui interpreta marcacao, e nao e agora que vai comecar.
   -------------------------------------------------------------------------- */
function criar(tag, classe = "") {
  const el = document.createElement(tag);
  if (classe) el.className = classe;
  return el;
}

function criarTexto(tag, texto, classe = "") {
  const el = criar(tag, classe);
  el.textContent = texto;
  return el;
}

/** Segundos -> "12 min" / "2 h 5 min". Nunca "0.0h": ele le tempo, nao float. */
function minutos(s) {
  const m = Math.round((Number(s) || 0) / 60);
  return m < 60 ? `${m} min` : `${Math.floor(m / 60)} h ${m % 60} min`;
}

/* Tela Biblioteca — a primeira coisa que ele ve ao abrir o app (tarefa #48).

   ## Nao ha capa, e nao vale inventar uma

   O catalogo do M2 nao extrai capa: `Livro` guarda titulo, autor, classe,
   motivo, paginas, ext e `ausente`. Renderizar a primeira pagina de 352 PDFs
   pra fazer miniatura custaria minutos de CPU num app cuja restricao no. 2 e
   justamente nao pesar — e num acervo onde 205 livros sao prosa sem capa
   decente, o resultado seria uma grade de retangulos brancos.

   Entao a "capa" e tipografica: o titulo grande, no espaco que a capa ocuparia.
   Ele reconhece os livros dele pelo nome, nao pela arte — e o nome, ao
   contrario da capa, e legivel em 0.85rem e em alto contraste.

   ## O toggle "mostrar todos" nao esconde nada

   `mostrar_classes` do app.yaml deixa 298 narraveis na frente e tira da frente
   18 artbooks e 5 desconhecidos. O toggle revela o resto **etiquetado**. Isso e
   diferente de filtrar: nada some do app, so fica atras de um clique — e a
   etiqueta diz por que estava atras (o `motivo` do classificador).

   ## `ausente` e informacao, nao erro

   O HD externo dele vive desconectado. Livro ausente aparece na grade, marcado,
   e nao some do "Continuar" — sumir seria o app dizendo que o livro nao existe
   quando o que falta e um cabo.

   ## Por pasta OU todos juntos — as duas, ele escolhe (2026-10-25)

   O usuario separa os livros por genero em pastas e quer andar por elas. A
   arvore NAO e outra consulta: cada livro ja vem com `pasta` (as pastas entre
   a raiz configurada e o arquivo, ver `runtime.pasta_na_biblioteca`), e a tela
   monta a navegacao a partir disso. Nada e criado nem movido no disco dele.

   A busca continua PLANA mesmo no modo pasta: quem digita um titulo quer o
   livro, nao lembrar em que pasta ele mora. A escolha do modo fica no
   `localStorage`, como o "Seguir a leitura" do Leitor: preferencia de uso. */

App.tela({
  nome: "biblioteca",
  titulo: "Biblioteca",

  montar(el) {
    let todos = false;
    let busca = "";
    let pedido = 0; // ver `carregar`: descarta resposta de busca velha
    let porPasta = lerPreferencia() === "pasta";
    let caminho = []; // a pasta aberta no modo pasta; [] = o topo
    let ultimos = null; // a ultima resposta, pra navegar sem pedir de novo

    el.append(cabecalho(), cxContinuar(), cxGrade());
    carregar();
    App.ao("biblioteca", carregar); // o scan andou

    function cabecalho() {
      const div = criar("div", "biblio-topo");

      const rot = criar("label", "so-leitor");
      rot.htmlFor = "busca";
      rot.textContent = "Buscar por título ou autor";

      const campo = criar("input");
      campo.type = "search";
      campo.id = "busca";
      campo.placeholder = "Buscar por título ou autor…";
      campo.addEventListener("input", () => {
        busca = campo.value;
        carregar();
      });

      const b = criar("button");
      b.type = "button";
      b.setAttribute("aria-pressed", "false");
      b.textContent = "Mostrar todos";
      b.addEventListener("click", () => {
        todos = !todos;
        b.setAttribute("aria-pressed", String(todos));
        b.textContent = todos ? "Mostrar só os narráveis" : "Mostrar todos";
        carregar();
      });

      const v = criar("button");
      v.type = "button";
      v.id = "b-pastas";
      v.setAttribute("aria-pressed", String(porPasta));
      v.textContent = porPasta ? "Ver todos juntos" : "Ver por pasta";
      v.addEventListener("click", () => {
        porPasta = !porPasta;
        v.setAttribute("aria-pressed", String(porPasta));
        v.textContent = porPasta ? "Ver todos juntos" : "Ver por pasta";
        gravarPreferencia(porPasta ? "pasta" : "todos");
        if (ultimos) pintarGrade(ultimos);
      });

      div.append(rot, campo, b, v);
      return div;
    }

    // `localStorage` pode nao existir (janela sem perfil) ou recusar: a tela
    // funciona igual, so nao lembra a escolha.
    function lerPreferencia() {
      try {
        return localStorage.getItem("biblio-modo");
      } catch {
        return null;
      }
    }

    function gravarPreferencia(valor) {
      try {
        localStorage.setItem("biblio-modo", valor);
      } catch {
        /* sem armazenamento: so nao lembra */
      }
    }

    function cxContinuar() {
      const s = criar("section", "continuar");
      s.id = "cx-continuar";
      s.hidden = true;
      s.setAttribute("aria-label", "Continuar de onde parou");
      return s;
    }

    function cxGrade() {
      const s = criar("section");
      s.id = "cx-grade";
      const trilha = criar("nav", "biblio-trilha");
      trilha.setAttribute("aria-label", "Pasta atual");
      trilha.hidden = true;
      const pastas = criar("div", "grade pastas");
      pastas.hidden = true;
      s.append(trilha, criar("p", "fraco"), pastas, criar("div", "grade livros"));
      return s;
    }

    async function carregar() {
      // A busca dispara a cada tecla; sem esta guarda, a resposta de "cap"
      // podia chegar depois da de "capelino" e sobrescrever a grade certa.
      const meu = ++pedido;
      const q = new URLSearchParams({ busca, todos: String(todos) });
      const [dados, continuar] = await Promise.all([
        App.api(`/api/biblioteca?${q}`),
        App.api("/api/continuar"),
      ]);
      if (meu !== pedido) return;
      pintarContinuar(continuar.livros);
      pintarGrade(dados);
    }

    function pintarContinuar(livros) {
      const s = document.getElementById("cx-continuar");
      s.replaceChildren();
      s.hidden = !livros.length;
      if (!livros.length) return;

      s.append(criarTexto("h2", "Continuar"));
      const g = criar("div", "grade");
      for (const livro of livros) {
        const p = livro.progresso || {};
        g.append(
          cartao(livro, {
            // O capitulo humano (1-based) e o que a tela do `play` mostra;
            // repetir o mesmo numero nos dois lugares e o que deixa ele
            // conferir que o app retomou onde devia.
            rodape: `Capítulo ${(p.capitulo_idx ?? 0) + 1} · ${minutos(p.ouvidos_s)} ouvidos`,
            trecho: p.frase_texto || "",
          })
        );
      }
      s.append(g);
    }

    function pintarGrade(dados) {
      ultimos = dados;
      const s = document.getElementById("cx-grade");
      const resumo = s.querySelector("p");
      const g = s.querySelector(".grade.livros");
      const gp = s.querySelector(".grade.pastas");
      const trilha = s.querySelector(".biblio-trilha");
      g.replaceChildren();
      gp.replaceChildren();

      // Busca e sempre plana (ver o topo do arquivo).
      const navegando = porPasta && !busca;
      trilha.hidden = !navegando;
      gp.hidden = !navegando;
      if (!navegando) {
        resumo.textContent = dados.livros.length
          ? `${dados.livros.length} de ${dados.total} livros` +
            (todos ? " (todas as classes)" : " · só os narráveis") +
            (porPasta ? " · busca em todas as pastas" : "")
          : busca
            ? `Nada encontrado para “${busca}”.`
            : "Nenhum livro no catálogo. Rode a varredura em Ajustes.";
        for (const livro of dados.livros) g.append(cartao(livro));
        return;
      }

      // A pasta aberta pode ter sumido (outra varredura, ou o "mostrar todos"
      // desligado escondeu o que tinha nela): volta ao topo em vez de mostrar
      // uma pasta vazia que nao existe mais.
      if (caminho.length && !dados.livros.some((l) => dentro(l.pasta, caminho))) caminho = [];

      const subpastas = new Map(); // nome -> quantos livros (contando as de dentro)
      const aqui = [];
      for (const livro of dados.livros) {
        const p = livro.pasta || [];
        if (!dentro(p, caminho)) continue;
        if (p.length === caminho.length) aqui.push(livro);
        else {
          const nome = p[caminho.length];
          subpastas.set(nome, (subpastas.get(nome) || 0) + 1);
        }
      }

      pintarTrilha(trilha);
      const nomes = [...subpastas.keys()].sort((a, b) => a.localeCompare(b, "pt-BR"));
      for (const nome of nomes) gp.append(cartaoPasta(nome, subpastas.get(nome)));
      gp.hidden = !nomes.length;
      for (const livro of aqui) g.append(cartao(livro));

      const partes = [];
      if (nomes.length) partes.push(nomes.length === 1 ? "1 pasta" : `${nomes.length} pastas`);
      if (aqui.length) partes.push(aqui.length === 1 ? "1 livro" : `${aqui.length} livros`);
      resumo.textContent = partes.length
        ? partes.join(" e ") + (todos ? " (todas as classes)" : " · só os narráveis")
        : "Nenhum livro no catálogo. Rode a varredura em Ajustes.";
    }

    /** `pasta` comeca com `prefixo`? */
    function dentro(pasta, prefixo) {
      const p = pasta || [];
      return prefixo.length <= p.length && prefixo.every((parte, i) => p[i] === parte);
    }

    function irParaPasta(novo) {
      caminho = novo;
      pintarGrade(ultimos);
      // O foco iria pro <body> quando o botao clicado some com a grade velha;
      // quem usa teclado ou leitor de tela perderia o lugar. Vai pro fim da
      // trilha (a pasta atual), que diz onde ele esta agora.
      document.querySelector(".biblio-trilha [aria-current]")?.focus();
    }

    function pintarTrilha(nav) {
      nav.replaceChildren();
      const lista = criar("ol");
      const niveis = [["Todas as pastas", []]].concat(
        caminho.map((nome, i) => [nome, caminho.slice(0, i + 1)])
      );
      niveis.forEach(([nome, alvo], i) => {
        const li = criar("li");
        const b = criarTexto("button", nome);
        b.type = "button";
        if (i === niveis.length - 1) b.setAttribute("aria-current", "location");
        else b.addEventListener("click", () => irParaPasta(alvo));
        li.append(b);
        lista.append(li);
      });
      nav.append(lista);
    }

    function cartaoPasta(nome, quantos) {
      const b = criar("button", "cartao cartao-pasta");
      b.type = "button";
      b.append(criarTexto("span", nome, "cartao-titulo"));
      const n = quantos === 1 ? "1 livro" : `${quantos} livros`;
      b.append(criarTexto("span", n, "cartao-autor"));
      b.setAttribute("aria-label", `Abrir a pasta “${nome}”. ${n}.`);
      b.addEventListener("click", () => irParaPasta(caminho.concat([nome])));
      return b;
    }

    function cartao(livro, extra = {}) {
      // <button> e nao <div onclick>: vem com foco, Enter, Espaco e papel de
      // botao pro leitor de tela sem nenhuma linha a mais.
      const b = criar("button", "cartao");
      b.type = "button";
      b.append(criarTexto("span", livro.titulo, "cartao-titulo"));
      if (livro.autor) b.append(criarTexto("span", livro.autor, "cartao-autor"));

      const meta = criar("span", "cartao-meta");
      meta.append(etiqueta(livro));
      if (livro.paginas) meta.append(criarTexto("span", `${livro.paginas} p.`, "fraco"));
      if (livro.ausente) meta.append(criarTexto("span", "arquivo indisponível", "tag ausente"));
      if (livro.concluido) meta.append(criarTexto("span", "lido", "tag lido"));
      else if (livro.em_andamento) meta.append(criarTexto("span", "em andamento", "tag andamento"));
      b.append(meta);

      if (extra.trecho) b.append(criarTexto("span", `“${extra.trecho}”`, "cartao-trecho"));
      if (extra.rodape) b.append(criarTexto("span", extra.rodape, "cartao-rodape"));

      // Sem `aria-label`, o nome do botao sai da concatenacao dos filhos e o
      // leitor de tela le uma frase corrida: "Titulo Autor formulas e figuras
      // 52 p.". Funciona, mas nao diz o que o botao FAZ nem separa as partes.
      // Com ele, o anuncio e uma frase pensada — e a etiqueta de classe vira
      // informacao ("Técnico") em vez de sobra do layout.
      b.setAttribute("aria-label", rotulo(livro, extra));

      b.addEventListener("click", () => abrir(livro));
      return b;
    }

    const CLASSE_FALADA = {
      prosa: "",
      tecnico: "livro técnico, com fórmulas e figuras",
      scan: "digitalizado, precisa de OCR",
      imagem: "só imagens, sem texto",
      ilegivel: "o PDF não diz quais letras tem, não dá para narrar",
      desconhecido: "não classificado",
    };

    function rotulo(livro, extra) {
      const partes = [`Abrir “${livro.titulo}”`];
      if (livro.autor) partes.push(`de ${livro.autor}`);
      const classe = CLASSE_FALADA[livro.classe];
      if (classe) partes.push(classe);
      if (livro.paginas) partes.push(`${livro.paginas} páginas`);
      if (livro.ausente) partes.push("arquivo indisponível no momento");
      if (livro.concluido) partes.push("lido até o fim");
      else if (livro.em_andamento) partes.push("leitura em andamento");
      if (extra.rodape) partes.push(extra.rodape);
      return partes.join(". ") + ".";
    }

    const ETIQUETAS = {
      prosa: ["", ""], // o caso normal nao ganha selo: selo em tudo nao informa nada
      tecnico: ["fórmulas e figuras", "tag tecnico"],
      scan: ["precisa de OCR", "tag scan"],
      imagem: ["sem texto", "tag imagem"],
      ilegivel: ["texto ilegível", "tag ilegivel"],
      desconhecido: ["não classificado", "tag desconhecido"],
    };

    function etiqueta(livro) {
      const [texto, classe] = ETIQUETAS[livro.classe] || ETIQUETAS.desconhecido;
      if (!texto) return criar("span");
      const s = criarTexto("span", texto, classe);
      // O `motivo` e a frase que o classificador do M2 escreveu. Mostrar ela no
      // title responde "por que este livro esta marcado assim?" sem tela nova.
      if (livro.motivo) s.title = livro.motivo;
      return s;
    }

    async function abrir(livro) {
      if (livro.classe === "scan") {
        App.avisar(
          `“${livro.titulo}” é um scan: não tem camada de texto. ` +
            "O módulo de OCR ainda não está instalado.",
          true
        );
        return;
      }
      if (livro.classe === "ilegivel") {
        // Abrir mostraria quadrados e a voz ficaria muda: a fonte deste PDF nao
        // diz qual letra e cada simbolo, e a recuperacao automatica (ver
        // `library/glifos.py`) nao conseguiu. Dizer POR QUE e o que evita ele
        // achar que o app quebrou — e aponta o caminho: outra edicao do livro.
        App.avisar(
          `“${livro.titulo}” não tem texto que dê para ler: o PDF mostra as letras, ` +
            "mas não diz quais são. Uma outra edição deste livro (outro PDF ou um EPUB) " +
            "costuma funcionar.",
          true
        );
        return;
      }
      App.avisar(`Abrindo “${livro.titulo}”…`);
      const r = await App.api("/api/abrir", { book_id: livro.book_id });
      if (!r.ok) return; // o runtime ja publicou o `erro`, que a casca mostra
      App.irPara("leitor");
    }
  },
});


/* Tela Desempenho — o medidor ao vivo e o espelho do performance.yaml (#51).

   Esta tela existe por um motivo que nao e tecnico: a restricao no. 2 do
   projeto ("nao pode pesar, ele renderiza 3D nesse PC") e uma **promessa**, e
   promessa que o dono da maquina nao pode conferir vale zero. Aqui ela vira
   numero na tela dele.

   ## O numero e o do PROCESSO, e dividido pelos nucleos

   `psutil` reporta ate 100% POR NUCLEO — nesta maquina de 12, ate 1200%. "O
   app esta em 380%" nao responde a pergunta dele, que e *quanto da maquina
   sobrou pro Blender*. Entao o destaque e a porcentagem da maquina inteira, com
   o equivalente em nucleos ao lado, que e como ele pensa ("ta comendo 3 dos
   meus 12").

   O `%` do SISTEMA aparece junto, mas menor: ele nao mede o app, e sim o que
   decide o pre-render se calar.

   ## Por que a tela PERGUNTA em vez de so ouvir o evento

   O evento `medidor` so existe com um livro aberto (a thread que o publica e a
   do runtime, que so roda com player). Mas a pergunta "o app esta pesando?"
   vale principalmente quando ele NAO esta ouvindo nada — pra ver que caiu a
   zero. Entao a tela pergunta de segundo em segundo enquanto esta aberta.

   Isso e seguro por causa de uma correcao especifica: `cpu_percent` zera a
   janela ao ler, e dois leitores fariam o segundo receber 0,0. O runtime
   compartilha uma leitura por segundo entre os dois (ver `_cpu_do_processo`).
   Sem aquilo, esta tela mostraria zero justo quando o app estivesse trabalhando. */

App.tela({
  nome: "desempenho",
  titulo: "Desempenho",

  montar(el) {
    let timer = null;

    el.append(criarTexto("h1", "Desempenho"));
    const painel = criar("div", "medidor-vivo");
    el.append(painel, criarTexto("p", "Carregando…", "fraco"));
    iniciar();

    // A casca chama isto ao sair da tela. Sem devolver a limpeza, cada visita
    // deixaria mais um `setInterval` perguntando o medidor pra sempre.
    return parar;

    async function iniciar() {
      const cfg = await App.api("/api/desempenho");
      el.replaceChildren(criarTexto("h1", "Desempenho"), painel, ambiente(cfg), controles(cfg));
      await medir();
      timer = setInterval(medir, 1000);
    }

    function parar() {
      if (timer) clearInterval(timer);
      timer = null;
    }

    // -- medidor ao vivo ---------------------------------------------------
    async function medir() {
      let m;
      try {
        m = await App.api("/api/medidor");
      } catch {
        return parar(); // servidor caiu; a casca ja avisa na barra de cima
      }
      painel.replaceChildren(
        cartao("O app está usando", `${m.cpu_processo}%`, `${m.cpu_processo_nucleos} núcleo(s) de ${m.nucleos}`),
        cartao("Memória do app", `${Math.round(m.ram_mb)} MB`, ""),
        cartao("Máquina toda", `${m.cpu_sistema}%`, "inclui tudo o que está aberto"),
        cartao("Preparando áudio", m.prerender, `${m.sintetizadas} sintetizadas · ${m.do_cache} do cache`)
      );
    }

    function cartao(rotulo, valor, nota) {
      const d = criar("div", "cartao-medida");
      d.append(criarTexto("span", rotulo, "fraco"), criarTexto("strong", String(valor)));
      if (nota) d.append(criarTexto("span", nota, "fraco"));
      return d;
    }

    function ambiente(cfg) {
      const p = criarTexto("p", cfg.ambiente, "fraco mono");
      p.title = "Motor de inferência em uso";
      return p;
    }

    // -- espelho do performance.yaml ---------------------------------------
    function controles(cfg) {
      const s = criar("section", "ajuste");
      s.append(
        criarTexto("h2", "Quanto o app pode usar"),
        criarTexto("p", "Precisa fechar e abrir o app.", "fraco quando")
      );

      const threads = criar("input");
      Object.assign(threads, {
        type: "number", id: "d-threads", min: 1, max: cfg.nucleos || 32, step: 1,
        value: String(cfg.inferencia.threads),
      });

      const teto = criar("input");
      Object.assign(teto, {
        type: "number", id: "d-teto", min: 10, max: 100, step: 5,
        value: String(cfg.prerender.pausar_se_cpu_acima_de),
      });

      const frente = criar("input");
      Object.assign(frente, {
        type: "number", id: "d-frente", min: 0, max: 10, step: 1,
        value: String(cfg.prerender.capitulos_a_frente),
      });

      const ativo = criar("input");
      ativo.type = "checkbox";
      ativo.id = "d-ativo";
      ativo.checked = !!cfg.prerender.ativo;

      const cache = criar("input");
      Object.assign(cache, {
        type: "number", id: "d-cache", min: 1, max: 200, step: 1,
        value: String(cfg.cache.limite_gb),
      });

      s.append(
        campo("Núcleos que o app pode usar", threads,
          `Você tem ${cfg.nucleos}. Mais rápido, porém mais na frente do que você estiver fazendo.`),
        campo("Preparar áudio adiantado", ativo,
          "Deixa a leitura instantânea depois. Desligue para o app ficar o mais leve possível."),
        campo("Capítulos preparados adiantado", frente,
          "0 = prepara só o que vai tocar agora."),
        campo("Parar de preparar se a máquina passar de", teto,
          "% da máquina toda. É isto que faz o app sair da frente quando você abre o Blender."),
        campo("Espaço para o áudio guardado (GB)", cache,
          "Cheio, apaga primeiro o que faz mais tempo que você não ouve."),
        salvar(() =>
          App.api("/api/ajustes", {
            "performance.yaml": {
              inferencia: { threads: Number(threads.value) },
              prerender: {
                ativo: ativo.checked,
                capitulos_a_frente: Number(frente.value),
                pausar_se_cpu_acima_de: Number(teto.value),
              },
              cache: { limite_gb: Number(cache.value) },
            },
          })
        )
      );
      return s;
    }

    function campo(rotulo, controle, ajuda) {
      const d = criar("div", "campo");
      const l = criar("label");
      l.textContent = rotulo;
      l.htmlFor = controle.id;
      d.append(l, controle);
      if (ajuda) {
        // `aria-describedby`: o leitor de tela le a explicacao DEPOIS do
        // rotulo, em vez de o texto ficar solto sem dono na arvore.
        const id = `${controle.id}-ajuda`;
        const p = criarTexto("p", ajuda, "fraco ajuda");
        p.id = id;
        controle.setAttribute("aria-describedby", id);
        d.append(p);
      }
      return d;
    }

    function salvar(fn) {
      const b = criar("button", "primario");
      b.type = "button";
      b.textContent = "Salvar";
      b.addEventListener("click", async () => {
        b.disabled = true;
        try {
          const r = await fn();
          App.avisar(r.ok === false ? r.erro : "Salvo. Vale quando você abrir o app de novo.", r.ok === false);
        } finally {
          b.disabled = false;
        }
      });
      return b;
    }
  },
});

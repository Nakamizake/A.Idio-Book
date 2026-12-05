/* Tela Ajustes — pastas, vozes, pronuncias e acessibilidade (#50).

   ## Nada de YAML nesta tela

   A Lucy expoe os YAMLs como texto cru pro usuario editar, e faz sentido la: o
   usuario dela e o dono do repo. Aqui o usuario e um familiar que nao programa.
   Controle com nome, e o app grava — na camada de usuario
   (`%LOCALAPPDATA%`), nunca no YAML que veio no instalador, que continua com
   os comentarios explicando cada campo (ver `settings.gravar_config_usuario`).

   ## Cada ajuste diz QUANDO vale

   Momentos diferentes, e a tela nao pode esconder isso: acessibilidade e
   velocidade valem no mesmo segundo; voz e pausas ficam presas no player no
   instante em que o livro abre (o `Sintetizador` nasce com a voz, a `Trilha`
   nasce com o silencio), entao salvar uma delas faz o runtime **reabrir o livro
   aberto no mesmo ponto**. Pra ele, "mudei e nao aconteceu nada" e
   indistinguivel de "quebrou" — dai cada secao carregar a etiqueta que o
   `runtime.APLICACAO` manda, em vez de a tela adivinhar.

   A etiqueta "vale no proximo livro que voce abrir" ja esteve aqui, e era
   verdade **e** inutil: com um livro aberto ela le como "troque de livro", e ele
   passou por pausar, retomar e trocar de capitulo esperando a voz mudar.

   ## Acessibilidade aplica antes de salvar

   Mexeu no tamanho da fonte, a UI muda na hora, antes do POST. Um controle de
   legibilidade que so mostra o resultado depois de "Salvar" obriga a ler o
   texto pequeno pra descobrir se ficou bom. */

App.tela({
  nome: "ajustes",
  titulo: "Ajustes",

  montar(el) {
    let dados = null;
    // O relogio do QR ("vale por mais 2:31"). Mora aqui pra que sair da tela
    // o pare — orfao, ele contaria pra sempre (licao 30).
    let relogio = null;

    el.append(criarTexto("h1", "Ajustes"));
    const corpo = criar("div");
    el.append(corpo);
    carregar();

    async function carregar() {
      dados = await App.api("/api/ajustes");
      corpo.replaceChildren(
        secaoAcessibilidade(),
        secaoVoz(),
        secaoLeitura(),
        secaoRetomada(),
        secaoCelular(),
        secaoAtualizacoes(),
        secaoPastas(),
        secaoPronuncias()
      );
    }

    function quando(chave) {
      const q = (dados.quando_aplica || {})[chave];
      const txt = {
        agora: "vale na hora",
        proximo: "vale no próximo livro que você abrir",
        remonta: "vale na hora — o livro aberto recomeça do mesmo ponto",
        varredura: "vale na próxima vez que você procurar livros",
        reiniciar: "precisa fechar e abrir o app",
      }[q];
      return txt ? criarTexto("p", txt, "fraco quando") : criar("span");
    }

    function secao(titulo, chave) {
      const s = criar("section", "ajuste");
      s.append(criarTexto("h2", titulo), quando(chave));
      return s;
    }

    // -- acessibilidade ----------------------------------------------------
    function secaoAcessibilidade() {
      const a = dados.acessibilidade;
      const s = secao("Leitura na tela", "acessibilidade");

      const fonte = criar("input");
      fonte.type = "range";
      Object.assign(fonte, { min: "0.85", max: "1.6", step: "0.05", value: String(a.tamanho_fonte) });
      fonte.id = "aj-fonte";
      const eco = criarTexto("span", `${Math.round(a.tamanho_fonte * 100)}%`, "fraco");
      fonte.addEventListener("input", () => {
        // Aplica ANTES de salvar: ele precisa VER o tamanho pra escolher.
        document.documentElement.style.setProperty("--fs-base", `${fonte.value}rem`);
        eco.textContent = `${Math.round(Number(fonte.value) * 100)}%`;
      });

      const contraste = criar("input");
      contraste.type = "checkbox";
      contraste.id = "aj-contraste";
      contraste.checked = !!a.alto_contraste;
      contraste.addEventListener("change", () => {
        document.documentElement.dataset.contraste = contraste.checked ? "alto" : "normal";
      });

      const tema = criar("select");
      tema.id = "aj-tema";
      for (const [v, r] of [
        ["auto", "Seguir o Windows"],
        ["claro", "Sempre claro"],
        ["escuro", "Sempre escuro"],
      ]) {
        const o = criar("option");
        o.value = v;
        o.textContent = r;
        tema.append(o);
      }
      tema.value = a.tema || "auto";
      tema.addEventListener("change", () => {
        if (tema.value === "auto") delete document.documentElement.dataset.tema;
        else document.documentElement.dataset.tema = tema.value;
      });

      s.append(
        linha("Tamanho do texto", fonte, eco),
        linha("Alto contraste", contraste),
        linha("Cores", tema),
        botaoSalvar(() =>
          App.api("/api/ajustes", {
            "app.yaml": {
              acessibilidade: {
                tamanho_fonte: Number(fonte.value),
                alto_contraste: contraste.checked,
                tema: tema.value,
              },
            },
          })
        )
      );
      return s;
    }

    // -- voz ---------------------------------------------------------------
    function secaoVoz() {
      const s = secao("Voz", "voz");
      const seletores = {};

      for (const [idioma, atual] of Object.entries(dados.por_idioma)) {
        const sel = criar("select");
        sel.id = `aj-voz-${idioma}`;
        for (const v of dados.catalogo[idioma] || []) {
          const o = criar("option");
          // engine E voz no value: o catalogo mistura Kokoro e Piper, e a mesma
          // voz nao existe nos dois. Guardar so o nome perderia o engine.
          o.value = `${v.engine}|${v.voz}`;
          o.textContent = v.rotulo || v.voz;
          if (v.nota) o.title = v.nota;
          o.selected = v.engine === atual.engine && v.voz === atual.voz;
          sel.append(o);
        }
        seletores[idioma] = sel;
        s.append(linha(idioma === "pt" ? "Português" : "Inglês", sel));
      }

      const vel = criar("select");
      vel.id = "aj-velocidade";
      for (const v of dados.velocidades) {
        const o = criar("option");
        o.value = String(v);
        o.textContent = `${v}x` + (v === 1 ? " (normal)" : "");
        o.selected = Math.abs(v - dados.velocidade) < 1e-6;
        vel.append(o);
      }
      s.append(linha("Velocidade", vel), criarTexto("p", "A velocidade vale na hora, mesmo com um livro tocando.", "fraco"));

      s.append(
        botaoSalvar(() => {
          const por_idioma = {};
          for (const [idioma, sel] of Object.entries(seletores)) {
            const [engine, voz] = sel.value.split("|");
            por_idioma[idioma] = { ...dados.por_idioma[idioma], engine, voz };
          }
          return App.api("/api/ajustes", {
            "voice.yaml": { por_idioma, velocidade: Number(vel.value) },
          });
        })
      );
      return s;
    }

    // -- leitura -----------------------------------------------------------
    function secaoLeitura() {
      const l = dados.leitor;
      const s = secao("Ritmo da narração", "leitor");

      const legendas = criar("input");
      legendas.type = "checkbox";
      legendas.id = "aj-legendas";
      legendas.checked = !!l.pular_legendas;

      const frases = numero("aj-p-frases", l.pausa_entre_frases_ms, 0, 2000, 20);
      const paragrafos = numero("aj-p-paragrafos", l.pausa_entre_paragrafos_ms, 0, 4000, 50);

      s.append(
        linha("Pular legendas e fórmulas", legendas),
        linha("Pausa entre frases (ms)", frases),
        linha("Pausa entre parágrafos (ms)", paragrafos),
        botaoSalvar(() =>
          App.api("/api/ajustes", {
            "app.yaml": {
              leitor: {
                pular_legendas: legendas.checked,
                pausa_entre_frases_ms: Number(frases.value),
                pausa_entre_paragrafos_ms: Number(paragrafos.value),
              },
            },
          })
        )
      );
      return s;
    }

    // -- o que acontece ao voltar do pause ---------------------------------
    function secaoRetomada() {
      const r = dados.retomada || {};
      const s = secao("Ao voltar do pause", "retomada");

      const ROTULOS = {
        continuar: "Continuar de onde parou",
        depois_de: "Recomeçar a frase se a pausa foi longa",
        reiniciar: "Sempre recomeçar a frase",
      };

      const modo = criar("select");
      modo.id = "aj-retomada-modo";
      for (const m of dados.modos_retomada || []) {
        const o = criar("option");
        o.value = m;
        o.textContent = ROTULOS[m] || m;
        if (m === r.modo) o.selected = true;
        modo.append(o);
      }

      const apos = criar("select");
      apos.id = "aj-retomada-apos";
      for (const seg of dados.retomada_apos_s || []) {
        const o = criar("option");
        o.value = String(seg);
        o.textContent = seg >= 60 ? `${seg / 60} minuto` : `${seg} segundos`;
        if (seg === r.apos_s) o.selected = true;
        apos.append(o);
      }

      // O relogio so faz sentido no modo do meio. Esconder em vez de desabilitar
      // porque controle desabilitado ainda e lido pelo leitor de tela e vira uma
      // escolha fantasma; `hidden` tira da arvore de acessibilidade tambem.
      const linhaApos = linha("Pausa longa é a partir de", apos);
      function sincronizar() {
        linhaApos.hidden = modo.value !== "depois_de";
      }
      modo.addEventListener("change", sincronizar);
      sincronizar();

      s.append(
        linha("Quando eu apertar Tocar de novo", modo),
        linhaApos,
        criarTexto(
          "p",
          "Recomeçar a frase ajuda quando você parou no meio e voltou depois — " +
            "o trecho é lido do início, não da sílaba onde parou. Numa pausa " +
            "curta isso atrapalha mais do que ajuda, então o normal é só " +
            "recomeçar depois de um tempo parado.",
          "fraco"
        ),
        botaoSalvar(() =>
          App.api("/api/ajustes", {
            "app.yaml": {
              retomada: { modo: modo.value, apos_s: Number(apos.value) },
            },
          })
        )
      );
      return s;
    }

    // -- conectar celular (1.4.0) ------------------------------------------
    //
    // Desligado por padrao, e o interruptor age NA HORA (sem "Salvar"): ligar
    // e desligar uma porta de rede e acao, nao preferencia meio-digitada. A
    // tela diz o que ligar significa antes de ele ligar, porque e a unica
    // opcao do app que mexe com algo fora deste PC.
    function secaoCelular() {
      const s = secao("Celular", null);
      const corpoCel = criar("div");
      s.append(corpoCel);
      let st = null;

      async function recarregar() {
        st = await App.api("/api/celular");
        pintar();
      }

      function pintar() {
        corpoCel.replaceChildren();
        if (!st) return;

        const liga = criar("input");
        liga.type = "checkbox";
        liga.id = "aj-celular";
        liga.checked = !!st.permitido;
        liga.addEventListener("change", async () => {
          liga.disabled = true;
          const r = await App.api("/api/celular/permitir", { permitir: liga.checked });
          if (r.ok === false) App.avisar(r.erro || "Não deu pra ligar.", true);
          st = r.permitido === undefined ? st : r;
          pintar();
        });
        corpoCel.append(
          linha("Permitir conectar o celular", liga),
          criarTexto(
            "p",
            "Deixa o app do celular, na mesma rede Wi-Fi da casa, ver a sua " +
              "biblioteca, controlar a leitura e ouvir o livro narrado por este PC. " +
              "Só celulares que você conectar aqui entram, e nenhuma pasta do " +
              "computador fica visível — só os livros da Biblioteca.",
            "fraco"
          )
        );
        if (st.permitido && !st.ligado && st.erro) {
          corpoCel.append(criarTexto("p", `Não consegui ligar: ${st.erro}`));
        }
        if (!st.ligado) return;

        corpoCel.append(
          criarTexto(
            "p",
            "Se o Windows perguntar sobre o firewall, permita só em “Redes privadas”.",
            "fraco"
          )
        );
        // Rede Publica segundo o Windows: o servidor esta ligado, mas recusa
        // tudo o que chega por ela. Dizer isso aqui, antes do QR.
        if (st.aviso_rede) {
          corpoCel.append(criarTexto("p", `Atenção: ${st.aviso_rede}.`));
        }

        const conectar = criar("button", "primario");
        conectar.type = "button";
        conectar.textContent = "Conectar um celular";
        const area = criar("div", "qr");
        area.setAttribute("aria-live", "polite");
        conectar.addEventListener("click", async () => {
          const r = await App.api("/api/celular/parear", {});
          if (r.ok === false) {
            App.avisar(r.erro, true);
            return;
          }
          mostrarQr(area, r);
        });
        corpoCel.append(conectar, area);

        const lista = criar("ul", "lista-pastas");
        if (!st.dispositivos.length) {
          lista.append(criarTexto("li", "Nenhum celular conectado ainda.", "fraco"));
        }
        for (const d of st.dispositivos) {
          const li = criar("li");
          const quando = new Date(d.visto_em * 1000).toLocaleString("pt-BR");
          li.append(
            criarTexto(
              "span",
              `${d.nome} — ${d.lembrar ? "lembrado" : "só até fechar o app"} — visto em ${quando}`
            )
          );
          const x = criar("button");
          x.type = "button";
          x.textContent = "Remover";
          x.setAttribute("aria-label", `Remover o celular ${d.nome}`);
          // Grava na hora, como o "Remover" das pronuncias (licao 77).
          x.addEventListener("click", async () => {
            x.disabled = true;
            const r = await App.api("/api/celular/revogar", { id: d.id });
            if (r.ok === false) App.avisar(r.erro, true);
            else App.avisar(`${d.nome} removido. Ele vai precisar conectar de novo.`);
            await recarregar();
          });
          li.append(x);
          lista.append(li);
        }
        corpoCel.append(
          criarTexto("h3", "Celulares conectados"),
          lista,
          criarTexto("p", `Código deste PC: ${st.impressao}`, "fraco")
        );
      }

      function mostrarQr(area, r) {
        area.replaceChildren();
        const img = criar("img");
        // PNG em data URI: imagem pronta, sem innerHTML e sem nada de fora.
        img.src = r.qr;
        img.alt = "Código QR para conectar o celular";
        img.width = 240;
        img.className = "qr-img";
        const prazo = criarTexto("p", "", "fraco");
        const cancelar = criar("button");
        cancelar.type = "button";
        cancelar.textContent = "Cancelar";
        cancelar.addEventListener("click", async () => {
          await App.api("/api/celular/parear/cancelar", {});
          fecharQr(area);
        });
        area.append(
          criarTexto("p", "No celular, abra o A.Idio Book e toque em “Conectar ao PC”. Aponte a câmera para o código:"),
          img,
          prazo,
          cancelar
        );
        clearInterval(relogio);
        const atualizar = () => {
          const falta = Math.round(r.expira_em - Date.now() / 1000);
          if (falta <= 0) {
            fecharQr(area);
            area.append(criarTexto("p", "O código venceu. Clique em “Conectar um celular” de novo.", "fraco"));
            return;
          }
          prazo.textContent = `Vale por mais ${Math.floor(falta / 60)}:${String(falta % 60).padStart(2, "0")}.`;
        };
        atualizar();
        relogio = setInterval(atualizar, 1000);
      }

      function fecharQr(area) {
        clearInterval(relogio);
        relogio = null;
        area.replaceChildren();
      }

      App.ao("celular", (ev) => {
        if (ev.evento === "pareado") App.avisar(`${ev.nome} conectado.`);
        recarregar();
      });
      recarregar();
      return s;
    }

    // -- atualizacoes (1.5.0) ----------------------------------------------
    // A unica coisa do app que fala com a internet, e so se ele ligar. O texto
    // diz exatamente o que sai e o que nao sai — a decisao e dele.
    function secaoAtualizacoes() {
      const s = secao("Atualizações", null);
      const corpoAt = criar("div");
      s.append(corpoAt);
      let st = null;

      async function recarregar() {
        st = await App.api("/api/atualizacao");
        pintar();
      }

      function pintar() {
        corpoAt.replaceChildren();
        if (!st) return;

        const liga = criar("input");
        liga.type = "checkbox";
        liga.id = "aj-atualizacao";
        liga.checked = !!st.permitido;
        liga.addEventListener("change", async () => {
          liga.disabled = true;
          const r = await App.api("/api/atualizacao/permitir", { permitir: liga.checked });
          if (r.ok === false) App.avisar(r.erro || "Não deu pra salvar.", true);
          st = r.permitido === undefined ? st : r;
          pintar();
        });
        corpoAt.append(
          linha("Verificar se há versão nova", liga),
          criarTexto(
            "p",
            "Ligado, o app pergunta ao GitHub, ao abrir, qual é o número da " +
              "versão mais nova. Só isso: nada seu é enviado e nada é baixado " +
              "sozinho. Desligado, o app não usa a internet para nada.",
            "fraco"
          ),
          criarTexto("p", `Versão instalada: ${st.atual}`)
        );
        if (!st.permitido) return;

        if (st.verificando) {
          corpoAt.append(criarTexto("p", "Verificando…", "fraco"));
        } else if (st.nova) {
          const baixar = criar("button", "primario");
          baixar.type = "button";
          baixar.textContent = `Baixar a versão ${st.nova}`;
          baixar.addEventListener("click", async () => {
            const r = await App.api("/api/atualizacao/abrir", {});
            if (r.ok === false) App.avisar(r.erro, true);
            else App.avisar("Abri a página no navegador. Baixe o instalador e rode-o: ele atualiza por cima e mantém seus dados.");
          });
          corpoAt.append(criarTexto("p", `A versão ${st.nova} está disponível.`), baixar);
        } else if (st.erro) {
          corpoAt.append(criarTexto("p", `Não consegui verificar: ${st.erro}.`, "fraco"));
        } else if (st.quando) {
          corpoAt.append(criarTexto("p", "Você está com a versão mais nova.", "fraco"));
        }

        const agora = criar("button");
        agora.type = "button";
        agora.textContent = "Verificar agora";
        agora.disabled = !!st.verificando;
        agora.addEventListener("click", async () => {
          agora.disabled = true;
          const r = await App.api("/api/atualizacao/verificar", {});
          if (r.ok === false) App.avisar(r.erro, true);
        });
        corpoAt.append(agora);
      }

      App.ao("atualizacao", (ev) => {
        st = ev;
        pintar();
      });
      recarregar();
      return s;
    }

    // -- pastas ------------------------------------------------------------
    function secaoPastas() {
      const s = secao("Onde procurar livros", "biblioteca");
      const lista = criar("ul", "lista-pastas");
      const pastas = [...dados.biblioteca.pastas];

      function pintar() {
        lista.replaceChildren();
        if (!pastas.length) lista.append(criarTexto("li", "Nenhuma pasta configurada.", "fraco"));
        for (const [i, p] of pastas.entries()) {
          const li = criar("li");
          li.append(criarTexto("span", p));
          const b = criar("button");
          b.type = "button";
          b.textContent = "Remover";
          b.setAttribute("aria-label", `Remover a pasta ${p}`);
          b.addEventListener("click", () => {
            pastas.splice(i, 1);
            pintar();
          });
          li.append(b);
          lista.append(li);
        }
      }
      pintar();

      // Campo de texto e nao seletor de pasta: escolher pasta e um dialogo
      // NATIVO, e quem pode abrir um e a janela pywebview — nao a pagina. O
      // botao "Procurar…" entra na #53, junto com a janela.
      const campo = criar("input");
      campo.type = "text";
      campo.id = "aj-nova-pasta";
      campo.placeholder = "D:\\Livros";
      const add = criar("button");
      add.type = "button";
      add.textContent = "Adicionar";
      add.addEventListener("click", () => {
        const v = campo.value.trim();
        if (!v) return;
        pastas.push(v);
        campo.value = "";
        pintar();
      });

      const varrer = criar("button");
      varrer.type = "button";
      varrer.textContent = "Procurar livros agora";
      // `aria-live="polite"`: o scan dele leva ~4 min sobre a rede. Sem uma
      // regiao viva, quem usa leitor de tela nao tem como saber que andou —
      // e "parado" e "travado" viram a mesma coisa.
      const andamento = criar("p", "fraco");
      andamento.setAttribute("aria-live", "polite");

      // A varredura roda sobre o que está SALVO, não sobre o que está na tela.
      // Sem esta comparação, remover uma pasta e clicar em "Procurar livros
      // agora" varria a pasta removida — a tela mostrando uma coisa e o
      // programa fazendo outra, sem nada indicando a diferença.
      const mudou = () =>
        pastas.length !== dados.biblioteca.pastas.length ||
        pastas.some((p, i) => p !== dados.biblioteca.pastas[i]);

      varrer.addEventListener("click", async () => {
        if (mudou()) {
          andamento.textContent =
            "Você mudou as pastas e ainda não salvou. Clique em Salvar antes de procurar.";
          return;
        }
        const r = await App.api("/api/varrer", {});
        if (r.ok === false) {
          andamento.textContent = r.erro;
          return App.avisar(r.erro, true);
        }
        varrer.disabled = true;
        andamento.textContent = "Procurando…";
      });

      App.ao("biblioteca", (ev) => {
        if (ev.fase === "analisando") {
          andamento.textContent = `Analisando ${ev.feitos} de ${ev.total}…`;
        } else if (ev.fase === "terminou") {
          const faltou = ev.inacessiveis || [];
          let txt = `Pronto: ${ev.feitos} livros analisados, ${ev.novos} novos.`;
          // Sem esta frase, uma pasta desligada dá exatamente a mesma tela que
          // uma pasta vazia: "0 livros analisados" e nenhuma pista do motivo.
          if (faltou.length) {
            txt += ` Não consegui abrir: ${faltou.join(", ")}`;
            // Quando o servidor sabe o motivo, ele manda — e o motivo troca a
            // pergunta. "O computador está ligado?" manda procurar defeito na
            // máquina errada quando o caminho é que está pela metade.
            const dicas = ev.dicas || [];
            txt += dicas.length ? dicas.join("; ") + "." : " — o computador ou o HD está ligado?";
          }
          andamento.textContent = txt;
          varrer.disabled = false;
        } else if (ev.fase === "erro") {
          andamento.textContent = "A busca falhou. A pasta está acessível?";
          varrer.disabled = false;
        }
      });

      s.append(
        lista,
        linha("Adicionar pasta", campo, add),
        botaoSalvar(async () => {
          const r = await App.api("/api/ajustes", { "app.yaml": { biblioteca: { pastas } } });
          // O que foi gravado passa a ser o novo "salvo", senao `mudou()`
          // continuaria acusando divergencia depois de um Salvar bem-sucedido
          // e o botao de procurar ficaria bloqueado pra sempre.
          if (r.ok !== false) dados.biblioteca.pastas = [...pastas];
          return r;
        }),
        varrer,
        andamento
      );
      return s;
    }

    // -- pronuncias --------------------------------------------------------
    function secaoPronuncias() {
      const s = secao("Como falar nomes difíceis", null);
      s.append(
        criarTexto(
          "p",
          "Escreva do jeito que soaria como palavra portuguesa. Muda só o que é " +
            "falado — o texto na tela continua o do livro.",
          "fraco"
        )
      );

      const itens = [...dados.pronuncias];
      const tabela = criar("div", "pronuncias");

      // A lista inteira, sempre: o servidor reescreve o arquivo todo, e e por
      // isso que apagar funciona (ver `runtime.salvar_pronuncias`).
      const salvar = () => App.api("/api/pronuncias", { itens });

      function pintar() {
        tabela.replaceChildren();
        for (const [i, it] of itens.entries()) {
          const l = criar("div", "par");
          const a = criar("input");
          a.type = "text";
          a.value = it.palavra;
          a.setAttribute("aria-label", "Palavra como está escrita no livro");
          a.addEventListener("input", () => (itens[i].palavra = a.value));
          const b = criar("input");
          b.type = "text";
          b.value = it.fala;
          b.setAttribute("aria-label", `Como falar ${it.palavra}`);
          b.addEventListener("input", () => (itens[i].fala = b.value));
          const x = criar("button");
          x.type = "button";
          x.textContent = "Remover";
          x.setAttribute("aria-label", `Remover a pronúncia de ${it.palavra}`);
          // Remover GRAVA na hora. Sumir da tela e nao sumir do disco e a pior
          // combinacao possivel: ele clicou, viu a linha ir embora, saiu da
          // tela — e a palavra continuava sendo falada. Foi exatamente o que
          // aconteceu (2026-09-27: "removi a palavra, mas n ta salvando, toda
          // vez q reabro a tela ta la"). O botao se chama "Remover", entao ele
          // tem que remover; o "Salvar" la embaixo e pros campos de texto, que
          // sao os unicos que ficam meio-digitados.
          x.addEventListener("click", async () => {
            x.disabled = true;
            const removidos = itens.splice(i, 1);
            let gravou = false;
            try {
              const r = await salvar();
              gravou = r.ok !== false;
              if (!gravou) App.avisar(r.erro || "Não deu pra remover.", true);
            } catch {
              // `App.api` ja avisou na tela; aqui so nao pode explodir.
            }
            if (!gravou) {
              // Nao gravou: devolve a linha. Deixar a tela mostrando uma lista
              // que o disco nao tem e o mesmo defeito, ao contrario.
              itens.splice(i, 0, ...removidos);
            }
            pintar();
            if (gravou) App.avisar("Removido.");
          });
          l.append(a, criarTexto("span", "→", "fraco"), b, x);
          tabela.append(l);
        }
      }
      pintar();

      const novo = criar("button");
      novo.type = "button";
      novo.textContent = "Adicionar palavra";
      novo.addEventListener("click", () => {
        itens.push({ palavra: "", fala: "" });
        pintar();
        tabela.querySelector(".par:last-child input")?.focus();
      });

      s.append(
        tabela,
        novo,
        botaoSalvar(salvar),
        criarTexto("p", "Vale no próximo livro que você abrir.", "fraco quando")
      );
      return s;
    }

    // -- pecinhas ----------------------------------------------------------
    function linha(rotulo, ...controles) {
      const d = criar("div", "campo");
      const l = criar("label");
      l.textContent = rotulo;
      if (controles[0]?.id) l.htmlFor = controles[0].id;
      d.append(l, ...controles);
      return d;
    }

    function numero(id, valor, min, max, passo) {
      const i = criar("input");
      i.type = "number";
      Object.assign(i, { id, value: String(valor), min, max, step: passo });
      return i;
    }

    function botaoSalvar(fn) {
      const b = criar("button", "primario");
      b.type = "button";
      b.textContent = "Salvar";
      b.addEventListener("click", async () => {
        b.disabled = true;
        try {
          const r = await fn();
          App.avisar(r.ok === false ? r.erro || "Não deu pra salvar." : "Salvo.", r.ok === false);
        } finally {
          b.disabled = false;
        }
      });
      return b;
    }

    return () => clearInterval(relogio);
  },
});

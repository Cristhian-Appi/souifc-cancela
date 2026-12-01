"use strict";

const estado = { eu: null, timers: [] };

const MENU = {
  "inicio": { titulo: "Início", ico: "⌂", grupo: "Geral" },
  "guarita": { titulo: "Guarita", ico: "⛩", grupo: "Operação" },
  "movimentacoes": { titulo: "Veículos no campus", ico: "⇄", grupo: "Operação" },
  "decisoes": { titulo: "Decisões de acesso", ico: "✓", grupo: "Operação" },
  "veiculos": { titulo: "Veículos", ico: "🚗", grupo: "Cadastros" },
  "pessoas": { titulo: "Pessoas", ico: "👤", grupo: "Cadastros" },
  "auditoria": { titulo: "Auditoria", ico: "🔎", grupo: "Gestão" },
  "arquitetura": { titulo: "Arquitetura", ico: "◫", grupo: "Gestão" },
  "configuracoes": { titulo: "Configurações", ico: "⚙", grupo: "Gestão" },
  "meus-veiculos": { titulo: "Meus veículos", ico: "🚗", grupo: "Meu acesso" },
  "meus-acessos": { titulo: "Meus acessos", ico: "✓", grupo: "Meu acesso" },
};

const STATUS_PASSAGEM = {
  AGUARDANDO_DECISAO: ["aviso", "Aguardando decisão"],
  AUTORIZADA: ["ok", "Autorizada"],
  NEGADA: ["erro", "Negada"],
  SAIDA_REGISTRADA: ["ok", "Saída registrada"],
  EXCECAO: ["aviso", "Exceção"],
  SEM_DECISAO: ["", "Sem decisão"],
  FALHA_PUBLICACAO: ["erro", "Falha ao publicar"],
};

const ALERTAS = {
  SAIDA_SEM_ENTRADA: "Saída sem entrada registrada",
  JA_NO_CAMPUS: "Veículo já constava no campus",
  FOTO_DIVERGENTE: "Foto mostra outra placa",
};

const CONFERENCIA = {
  CONFERE: ["ok", "Foto confere"],
  DIVERGE: ["erro", "Foto diverge"],
  NAO_LIDA: ["aviso", "Placa não lida na foto"],
  INDISPONIVEL: ["", "Leitura indisponível"],
};


function h(valor) {
  return String(valor ?? "").replace(/[&<>"']/g, (c) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  })[c]);
}

function dataHora(iso) {
  if (!iso) return "-";
  const d = new Date(iso);
  if (isNaN(d)) return h(iso);
  return d.toLocaleString("pt-BR", { day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit", second: "2-digit" });
}

function duracao(inicio, fim) {
  if (!inicio) return "-";
  const ms = (fim ? new Date(fim) : new Date()) - new Date(inicio);
  const min = Math.max(0, Math.round(ms / 60000));
  if (min < 60) return `${min} min`;
  return `${Math.floor(min / 60)} h ${min % 60} min`;
}

function etiqueta(classe, texto) {
  return `<span class="etiqueta ${classe}">${h(texto)}</span>`;
}

function placa(p) { return `<span class="placa">${h(p)}</span>`; }

function etiquetaStatus(status) {
  const [c, t] = STATUS_PASSAGEM[status] || ["", status];
  return etiqueta(c, t);
}

function etiquetaModo(modo) {
  if (!modo) return "-";
  return etiqueta(modo === "ONLINE" ? "info" : "aviso", modo);
}

function toast(msg, tipo) {
  const el = document.createElement("div");
  el.className = `toast ${tipo || ""}`;
  el.textContent = msg;
  document.body.appendChild(el);
  setTimeout(() => el.remove(), 4500);
}

async function api(caminho, opcoes = {}) {
  const resposta = await fetch(caminho, {
    credentials: "same-origin",
    ...opcoes,
    headers: opcoes.body && !(opcoes.body instanceof FormData)
      ? { "Content-Type": "application/json", ...(opcoes.headers || {}) }
      : opcoes.headers,
  });
  if (resposta.status === 401) {
    window.location = "/login";
    throw new Error("Sessão expirada");
  }
  let corpo = null;
  try { corpo = await resposta.json(); } catch (_) { corpo = null; }
  if (!resposta.ok && corpo && corpo.erro) throw new Error(corpo.erro);
  if (!resposta.ok) throw new Error(`Falha ${resposta.status}`);
  return corpo;
}

function tabela(colunas, linhas, vazio) {
  if (!linhas.length) return `<div class="vazio">${h(vazio || "Nada para mostrar.")}</div>`;
  return `<div class="tabela-rolagem"><table><thead><tr>${colunas.map((c) => `<th>${h(c)}</th>`).join("")}</tr></thead>
    <tbody>${linhas.join("")}</tbody></table></div>`;
}

function cabecalho(titulo, sub, acoes = "") {
  return `<div class="conteudo-cabecalho"><div><h1>${h(titulo)}</h1>${sub ? `<p class="sub">${sub}</p>` : ""}</div><div>${acoes}</div></div>`;
}

function repetir(fn, ms) {
  estado.timers.push(setInterval(fn, ms));
}

function limparTimers() {
  estado.timers.forEach(clearInterval);
  estado.timers = [];
}

const conteudo = () => document.getElementById("conteudo");
const pode = (modulo) => estado.eu.modulos.includes(modulo);
const ehAdmin = () => estado.eu.usuario.perfil === "administrador";


function montarMenu() {
  const grupos = {};
  estado.eu.modulos.forEach((m) => {
    const item = MENU[m];
    (grupos[item.grupo] = grupos[item.grupo] || []).push(m);
  });
  document.getElementById("lateral").innerHTML = Object.entries(grupos).map(([grupo, itens]) =>
    `<h6>${h(grupo)}</h6>` + itens.map((m) =>
      `<a href="#${m}" data-m="${m}"><span class="ico">${MENU[m].ico}</span>${h(MENU[m].titulo)}</a>`).join("")
  ).join("");

  const u = estado.eu.usuario;
  const iniciais = (u.nome || "?").split(" ").filter(Boolean).slice(0, 2).map((p) => p[0]).join("");
  document.getElementById("topo-usuario").innerHTML = `
    <div class="avatar">${h(iniciais)}</div>
    <div><div style="font-weight:600">${h(u.nome)}</div>
      <div style="font-size:11.5px;opacity:.85">${h(u.cargo || u.perfil)} · ${h(u.matricula)}</div></div>
    <a href="/logout">Sair</a>`;
}

async function atualizarStatusTopo() {
  if (!pode("guarita")) return;
  try {
    const saude = await api("/api/saude");
    const total = Object.keys(saude).length;
    const ok = Object.values(saude).filter(Boolean).length;
    document.getElementById("topo-status").innerHTML =
      `<span class="ponto" style="color:${ok === total ? "#9be3a6" : "#ffb4b4"}"></span> ${ok}/${total} serviços no ar`;
  } catch (_) { }
}

const VISOES = {};

async function navegar() {
  limparTimers();
  let modulo = (location.hash || "#inicio").slice(1);
  if (!pode(modulo)) modulo = "inicio";
  document.querySelectorAll(".lateral a").forEach((a) => a.classList.toggle("ativo", a.dataset.m === modulo));
  document.getElementById("lateral").classList.remove("aberta");
  conteudo().innerHTML = `<div class="vazio">Carregando…</div>`;
  try {
    await VISOES[modulo]();
  } catch (e) {
    conteudo().innerHTML = `<div class="aviso-caixa erro">Não foi possível carregar: ${h(e.message)}</div>`;
  }
}


VISOES.inicio = async () => (pode("guarita") ? inicioOperacao() : inicioTitular());

async function inicioOperacao() {
  const desenhar = async () => {
    const p = await api("/api/painel");
    const mov = p.movimento || {};
    const hoje = mov.passagens_hoje || {};
    const totalHoje = Object.values(hoje).reduce((a, b) => a + b, 0);
    const disj = p.edge ? p.edge.disjuntor.estado : "INDISPONÍVEL";
    const servicos = Object.entries(p.saude).map(([nome, ok]) =>
      etiqueta(ok ? "ok" : "erro", `${nome}`)).join(" ") + " " + etiqueta(p.broker ? "ok" : "erro", "broker MQTT");

    conteudo().innerHTML = cabecalho(`Olá, ${estado.eu.usuario.nome.split(" ")[0]}`,
      `Painel da guarita: Campus ${h(estado.eu.unidade)}`) + `
      <div class="grade grade-4">
        <div class="cartao kpi"><div class="rotulo">No campus agora</div><div class="valor">${mov.no_campus ?? "-"}</div><div class="nota">permanências abertas</div></div>
        <div class="cartao kpi"><div class="rotulo">Passagens hoje</div><div class="valor">${totalHoje}</div><div class="nota">${hoje.AUTORIZADA || 0} autorizadas · ${hoje.NEGADA || 0} negadas · ${hoje.SAIDA_REGISTRADA || 0} saídas</div></div>
        <div class="cartao kpi"><div class="rotulo">Inserções manuais</div><div class="valor">${mov.manuais_hoje ?? "-"}</div><div class="nota">contingência, com motivo</div></div>
        <div class="cartao kpi"><div class="rotulo">Disjuntor da borda</div><div class="valor" style="font-size:20px;margin-top:10px">${etiqueta(disj === "FECHADO" ? "ok" : disj === "ABERTO" ? "erro" : "aviso", disj)}</div>
          <div class="nota">${p.edge ? `${p.edge.decisoes_pendentes} decisão(ões) off-line pendente(s)` : "Edge Agent fora do ar"}</div></div>
      </div>
      <div class="cartao" style="margin-top:16px"><h2>Serviços <span class="dir">sincronização: ${etiqueta(p.sync.status === "sincronizado" ? "ok" : "aviso", p.sync.status)}</span></h2>${servicos}</div>
      <div class="grade grade-2" style="margin-top:16px">
        <div class="cartao"><h2>Faixas da guarita <span class="dir"><a href="#guarita">operar →</a></span></h2>
          ${tabela(["Faixa", "Sentido", "Última passagem"], (p.faixas || []).map((f) => `<tr>
            <td><strong>${h(f.nome)}</strong></td><td>${etiqueta(f.sentido === "ENTRADA" ? "ok" : "info", f.sentido)}</td>
            <td>${f.ultima_passagem ? `${placa(f.ultima_passagem.placa)} ${etiquetaStatus(f.ultima_passagem.status)}` : "-"}</td></tr>`),
            "Nenhuma faixa cadastrada (rode init_dados.py).")}
        </div>
        <div class="cartao"><h2>Últimas decisões <span class="dir"><a href="#decisoes">ver todas →</a></span></h2>
          ${tabela(["Placa", "Resultado", "Modo", "Quando"], p.decisoes.map((d) => `<tr>
            <td>${placa(d.placa)}</td><td>${etiqueta(d.autorizado ? "ok" : "erro", d.autorizado ? "Autorizado" : "Negado")}</td>
            <td>${etiquetaModo(d.modo)}</td><td>${dataHora(d.timestamp)}</td></tr>`), "Nenhuma decisão ainda.")}
        </div>
      </div>`;
  };
  await desenhar();
  repetir(() => desenhar().catch(() => {}), 5000);
}

async function inicioTitular() {
  const p = await api("/api/painel");
  const dentro = new Set(p.no_campus.map((m) => m.placa));
  conteudo().innerHTML = cabecalho(`Olá, ${estado.eu.usuario.nome.split(" ")[0]}`, "Seus veículos e seus acessos ao campus") + `
    <div class="grade grade-3">
      ${p.veiculos.length ? p.veiculos.map((v) => `<div class="cartao">
        <div style="display:flex;justify-content:space-between;align-items:center">${placa(v.placa)}
          ${dentro.has(v.placa) ? etiqueta("ok", "No campus") : etiqueta("", "Fora do campus")}</div>
        <div style="margin-top:10px;font-weight:600">${h(v.modelo || "-")}</div>
        <div class="sub" style="color:var(--cinza)">${h(v.cor || "")}</div>
        <div style="margin-top:8px">${v.status === "ativo" ? etiqueta("ok", "Cadastro ativo") : etiqueta("erro", v.status)}</div>
      </div>`).join("") : `<div class="cartao"><div class="vazio">Você ainda não tem veículos. <a href="#meus-veiculos">Cadastrar</a></div></div>`}
    </div>
    <div class="cartao" style="margin-top:16px"><h2>Últimos acessos</h2>
      ${tabela(["Placa", "Resultado", "Motivo", "Quando"], p.decisoes.map((d) => `<tr><td>${placa(d.placa)}</td>
        <td>${etiqueta(d.autorizado ? "ok" : "erro", d.autorizado ? "Autorizado" : "Negado")}</td><td>${h(d.motivo)}</td><td>${dataHora(d.timestamp)}</td></tr>`),
        "Nenhum acesso registrado.")}
    </div>`;
}


VISOES.guarita = async () => {
  const [faixas, motivos] = await Promise.all([api("/api/faixas"), api("/api/motivos")]);
  const opcoes = motivos.map((m) => `<option value="${m.codigo}">${m.codigo} · ${h(m.descricao)}</option>`).join("");

  const painelFaixa = (f) => `
    <div class="cartao faixa ${f.sentido === "SAIDA" ? "saida" : ""}" data-faixa="${h(f.codigo)}">
      <div class="faixa-topo"><h2>${h(f.nome)}</h2>${etiqueta(f.sentido === "ENTRADA" ? "ok" : "info", f.sentido)}</div>
      <div class="faixa-topico">comando: <code>${h(f.topico_cancela)}</code></div>
      <div class="cancela" id="cancela-${h(f.codigo)}"><div class="cancela-barra"></div><span>Cancela fechada</span></div>
      <form class="form-manual">
        <div class="linha-campos">
          <div class="campo"><label>Placa</label><input name="placa" required maxlength="8" placeholder="ABC1D23" style="text-transform:uppercase"></div>
          <div class="campo"><label>Motivo da inserção manual</label><select name="codigo_motivo" required><option value="">Escolha…</option>${opcoes}</select></div>
        </div>
        <div class="campo"><label>Foto do veículo (opcional)</label><input type="file" name="foto" accept="image/jpeg,image/png,image/webp">
          <span class="ajuda">Conferida pelo reconhecimento de placas; não é armazenada (LGPD).</span></div>
        <button class="botao" type="submit">${f.sentido === "ENTRADA" ? "Registrar entrada" : "Registrar saída"}</button>
      </form>
      <div class="resultado-area" style="margin-top:14px"></div>
      <h2 style="margin-top:18px">Passagens recentes</h2>
      <div class="passagens-area"></div>
    </div>`;

  conteudo().innerHTML = cabecalho("Guarita", "Inserção manual por faixa. A decisão de entrada é das regras institucionais (RN1–RN6), executadas pelo Edge Agent; a saída é conciliada com a entrada registrada.") +
    (faixas.length ? `<div class="grade grade-2">${faixas.map(painelFaixa).join("")}</div>`
      : `<div class="aviso-caixa">Nenhuma faixa cadastrada. ${ehAdmin() ? "Crie abaixo." : "Peça ao administrador."}</div>`) +
    (ehAdmin() ? `
      <div class="grade grade-2" style="margin-top:16px">
        <div class="cartao"><h2>Simulação: injeção pelo portal</h2>
          <p class="sub" style="color:var(--cinza);margin-top:-6px">Publica um evento real no tópico de percepção, sem passar pelo reconhecedor. Serve para testar a arquitetura de forma determinística.</p>
          <form id="form-sim" style="display:flex;gap:8px;margin-bottom:10px"><input name="placa" class="campo" style="flex:1;padding:9px 11px;border:1px solid #cfd5dc;border-radius:8px;text-transform:uppercase" placeholder="YEM6256" required><button class="botao">Simular</button></form>
          <div class="log-sim" id="log-sim"><div>Aguardando…</div></div>
        </div>
        <div class="cartao"><h2>Nova faixa</h2>
          <form id="form-faixa">
            <div class="linha-campos">
              <div class="campo"><label>Código</label><input name="codigo" placeholder="entrada-02" required></div>
              <div class="campo"><label>Nome</label><input name="nome" placeholder="Entrada 02" required></div>
              <div class="campo"><label>Sentido</label><select name="sentido"><option>ENTRADA</option><option>SAIDA</option></select></div>
            </div>
            <button class="botao secundario">Criar faixa</button>
          </form>
        </div>
      </div>` : "");

  document.querySelectorAll(".faixa").forEach((painel) => {
    const codigo = painel.dataset.faixa;
    const form = painel.querySelector(".form-manual");
    form.addEventListener("submit", async (ev) => {
      ev.preventDefault();
      const botao = form.querySelector("button");
      botao.disabled = true;
      const textoBotao = botao.textContent;
      botao.textContent = "Processando…";
      try {
        const dados = new FormData(form);
        const r = await api(`/api/faixas/${encodeURIComponent(codigo)}/insercao-manual`, { method: "POST", body: dados });
        mostrarResultado(painel, r.passagem);
        form.reset();
        carregarPassagens(painel, codigo);
      } catch (e) {
        painel.querySelector(".resultado-area").innerHTML = `<div class="aviso-caixa erro">${h(e.message)}</div>`;
      } finally {
        botao.disabled = false;
        botao.textContent = textoBotao;
      }
    });
    carregarPassagens(painel, codigo);
  });
  repetir(() => document.querySelectorAll(".faixa").forEach((p) => carregarPassagens(p, p.dataset.faixa)), 4000);

  const formSim = document.getElementById("form-sim");
  if (formSim) formSim.addEventListener("submit", (ev) => { ev.preventDefault(); simular(formSim.placa.value); });
  const formFaixa = document.getElementById("form-faixa");
  if (formFaixa) formFaixa.addEventListener("submit", async (ev) => {
    ev.preventDefault();
    try {
      await api("/api/faixas", { method: "POST", body: JSON.stringify(Object.fromEntries(new FormData(formFaixa))) });
      toast("Faixa criada", "ok");
      navegar();
    } catch (e) { toast(e.message, "erro"); }
  });
};

function mostrarResultado(painel, p) {
  const positivo = p.status === "AUTORIZADA" || p.status === "SAIDA_REGISTRADA";
  const classe = positivo ? "ok" : (p.status === "NEGADA" || p.status === "FALHA_PUBLICACAO") ? "erro" : "aviso";
  const conf = p.conferencia_foto ? CONFERENCIA[p.conferencia_foto] : null;
  painel.querySelector(".resultado-area").innerHTML = `
    <div class="resultado ${classe}">
      <div class="titulo">${placa(p.placa)} ${etiquetaStatus(p.status)}</div>
      <dl>
        <dt>Decisão</dt><dd>${h(p.decisao_motivo || "-")}</dd>
        ${p.modo ? `<dt>Modo</dt><dd>${etiquetaModo(p.modo)}</dd>` : ""}
        ${p.titular_nome ? `<dt>Titular</dt><dd>${h(p.titular_nome)}</dd>` : ""}
        <dt>Motivo manual</dt><dd>${h(p.motivo || "-")}</dd>
        <dt>Conferência</dt><dd>${conf ? etiqueta(conf[0], conf[1]) + (p.placa_lida_foto && p.conferencia_foto === "DIVERGE" ? ` lida: ${placa(p.placa_lida_foto)}` : "") : "sem foto"}</dd>
        ${p.alerta ? `<dt>Alerta</dt><dd>${etiqueta("aviso", ALERTAS[p.alerta] || p.alerta)}</dd>` : ""}
        <dt>Correlação</dt><dd><code>${h(p.correlacao_id)}</code></dd>
      </dl>
    </div>`;
  const cancela = document.getElementById(`cancela-${p.faixa_codigo}`);
  if (cancela) {
    cancela.classList.toggle("aberta", positivo);
    cancela.querySelector("span").textContent = positivo ? "Cancela aberta" : "Cancela fechada";
    if (positivo) setTimeout(() => {
      cancela.classList.remove("aberta");
      cancela.querySelector("span").textContent = "Cancela fechada";
    }, 5000);
  }
}

async function carregarPassagens(painel, codigo) {
  try {
    const lista = await api(`/api/passagens?faixa=${encodeURIComponent(codigo)}&limite=8`);
    painel.querySelector(".passagens-area").innerHTML = tabela(["Placa", "Situação", "Origem", "Quando"], lista.map((p) => `<tr>
      <td>${placa(p.placa)}</td><td>${etiquetaStatus(p.status)} ${p.alerta ? etiqueta("aviso", ALERTAS[p.alerta] || p.alerta) : ""}</td>
      <td>${h(p.origem === "insercao_manual" ? `manual · ${p.operador_nome || ""}` : p.origem)}</td><td>${dataHora(p.criado_em)}</td></tr>`),
      "Nenhuma passagem nesta faixa.");
  } catch (_) { }
}

function simular(valor) {
  const log = document.getElementById("log-sim");
  log.innerHTML = "";
  const fonte = new EventSource(`/api/simular?placa=${encodeURIComponent(valor.toUpperCase())}`);
  fonte.onmessage = (ev) => {
    const d = JSON.parse(ev.data);
    const classe = d.step === "erro" ? "erro" : d.step === "decisao" ? (d.autorizado ? "ok" : "erro") : "";
    log.insertAdjacentHTML("beforeend", `<div class="${classe}">› ${h(d.msg)}</div>`);
    log.scrollTop = log.scrollHeight;
    if (d.step === "fim" || d.step === "erro") fonte.close();
  };
  fonte.onerror = () => fonte.close();
}


VISOES.movimentacoes = async () => {
  let filtro = "DENTRO";
  const desenhar = async () => {
    const lista = await api(`/api/movimentacoes?limite=200${filtro ? `&status=${filtro}` : ""}`);
    conteudo().innerHTML = cabecalho("Veículos no campus", "Permanências registradas pelo Movement Service (entrada autorizada → saída conciliada).") + `
      <div class="cartao">
        <div class="abas">${[["DENTRO", "No campus"], ["ENCERRADA", "Encerradas"], ["", "Todas"]].map(([v, t]) =>
          `<button data-f="${v}" class="${v === filtro ? "ativo" : ""}">${t}</button>`).join("")}</div>
        ${tabela(["Placa", "Titular", "Entrada", "Saída", "Permanência", "Situação"], lista.map((m) => `<tr>
          <td>${placa(m.placa)}</td><td>${h(m.titular_nome || "-")}</td><td>${dataHora(m.entrada_em)}</td>
          <td>${dataHora(m.saida_em)}</td><td>${duracao(m.entrada_em, m.saida_em)}</td>
          <td>${m.status === "DENTRO" ? etiqueta("info", "No campus") : etiqueta("ok", "Encerrada")}</td></tr>`),
          "Nenhuma permanência neste filtro.")}
      </div>`;
    conteudo().querySelectorAll(".abas button").forEach((b) => b.addEventListener("click", () => { filtro = b.dataset.f; desenhar(); }));
  };
  await desenhar();
  repetir(() => desenhar().catch(() => {}), 8000);
};


function tabelaDecisoes(lista, rastreavel) {
  return tabela(["Placa", "Resultado", "Motivo", "Titular", "Modo", "Confiança", "Quando", "Correlação"], lista.map((d) => `<tr>
    <td>${placa(d.placa)}</td><td>${etiqueta(d.autorizado ? "ok" : "erro", d.autorizado ? "Autorizado" : "Negado")}</td>
    <td>${h(d.motivo)}</td><td>${h(d.titular_nome || "-")}</td><td>${etiquetaModo(d.modo)}</td>
    <td>${h(d.confianca || "-")}</td><td>${dataHora(d.timestamp)}</td>
    <td>${d.correlacao_id ? (rastreavel ? `<a href="#auditoria" data-c="${h(d.correlacao_id)}" class="rastrear mono">${h(d.correlacao_id.slice(0, 8))}</a>` : `<code>${h(d.correlacao_id.slice(0, 8))}</code>`) : "-"}</td></tr>`),
    "Nenhuma decisão registrada.");
}

function ligarRastreio() {
  conteudo().querySelectorAll("a.rastrear").forEach((a) => a.addEventListener("click", () => {
    sessionStorage.setItem("rastrear", a.dataset.c);
  }));
}

VISOES.decisoes = async () => {
  const lista = await api("/api/decisoes?limite=150");
  conteudo().innerHTML = cabecalho("Decisões de acesso",
    "Histórico central do Authorization Service. Decisões tomadas pela borda sem rede chegam aqui depois, marcadas OFFLINE.") +
    `<div class="cartao">${tabelaDecisoes(lista, ehAdmin())}</div>`;
  ligarRastreio();
};

VISOES["meus-acessos"] = async () => {
  const lista = await api("/api/decisoes");
  conteudo().innerHTML = cabecalho("Meus acessos", "Decisões sobre as placas dos seus veículos.") +
    `<div class="cartao">${tabelaDecisoes(lista, false)}</div>`;
};


function formularioVeiculo(admin) {
  return `<form id="form-veiculo">
    <div class="linha-campos">
      <div class="campo"><label>Placa</label><input name="placa" required placeholder="ABC1D23" style="text-transform:uppercase"></div>
      <div class="campo"><label>Modelo</label><input name="modelo" placeholder="Fiat Argo"></div>
      <div class="campo"><label>Cor</label><input name="cor" placeholder="Prata"></div>
      ${admin ? `<div class="campo"><label>Matrícula do titular</label><input name="matricula_titular" placeholder="2021001"><span class="ajuda">Vazio = você</span></div>
      <div class="campo"><label>Unidade</label><select name="unidade"><option value="videira">videira</option><option value="todas">todas</option></select></div>
      <div class="campo"><label>Válido até (visitante)</label><input type="datetime-local" name="valid_until"></div>` : ""}
    </div>
    <button class="botao">Cadastrar veículo</button>
  </form>`;
}

function ligarFormularioVeiculo() {
  const form = document.getElementById("form-veiculo");
  form.addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const dados = Object.fromEntries(new FormData(form));
    if (dados.valid_until) dados.valid_until = dados.valid_until + ":00";
    try {
      const r = await api("/api/cadastrar", { method: "POST", body: JSON.stringify(dados) });
      if (!r.ok) throw new Error(r.erro);
      toast(r.msg + " O evento segue para as réplicas pela outbox.", "ok");
      setTimeout(navegar, 800);
    } catch (e) { toast(e.message, "erro"); }
  });
}

async function acaoVeiculo(placaV, acao) {
  let corpo = {};
  if (acao === "suspender") {
    const ate = prompt("Suspender até (AAAA-MM-DDTHH:MM). Vazio = por tempo indeterminado:", "");
    if (ate === null) return;
    corpo = { suspenso_until: ate };
  }
  if (acao === "remover" && !confirm(`Remover o veículo ${placaV}?`)) return;
  try {
    const r = await api(`/api/veiculos/${placaV}/${acao}`, { method: "POST", body: JSON.stringify(corpo) });
    if (!r.ok) throw new Error(r.erro);
    toast(r.msg, "ok");
    setTimeout(navegar, 600);
  } catch (e) { toast(e.message, "erro"); }
}

async function verHistorico(placaV) {
  const lista = await api(`/api/historico/${placaV}`);
  alert(`Histórico de ${placaV}\n\n` + (lista.map((l) => `${dataHora(l.timestamp)}: ${l.acao}: ${l.detalhes || ""}`).join("\n") || "Sem registros."));
}

VISOES.veiculos = async () => {
  const lista = await api("/api/veiculos");
  const admin = ehAdmin();
  conteudo().innerHTML = cabecalho("Veículos", "Lista composta: veículos do Vehicle Service + titular resolvido no Identity Service, por chamada (sem JOIN).") +
    (admin ? `<div class="cartao"><h2>Cadastrar veículo</h2>${formularioVeiculo(true)}</div>` : "") +
    `<div class="cartao">${tabela(["Placa", "Modelo", "Titular", "Perfil", "Unidade", "Situação", "Validade", ""], lista.map((v) => `<tr>
      <td>${placa(v.placa)}</td><td>${h(v.modelo || "-")} <span style="color:var(--cinza)">${h(v.cor || "")}</span></td>
      <td>${h(v.titular)}<div style="font-size:11.5px;color:var(--cinza)">${h(v.matricula)}</div></td><td>${h(v.cargo)}</td>
      <td>${h(v.unidade)}</td><td>${v.status === "ativo" ? etiqueta("ok", "Ativo") : etiqueta("erro", v.status + (v.suspenso_ate ? ` até ${dataHora(v.suspenso_ate)}` : ""))}</td>
      <td>${v.valido_ate ? dataHora(v.valido_ate) : "-"}</td>
      <td style="white-space:nowrap"><button class="botao secundario pequeno" data-a="historico" data-p="${h(v.placa)}">Histórico</button>
        ${admin ? (v.status === "suspenso" ? `<button class="botao secundario pequeno" data-a="reativar" data-p="${h(v.placa)}">Reativar</button>`
          : `<button class="botao secundario pequeno" data-a="suspender" data-p="${h(v.placa)}">Suspender</button>`) +
          ` <button class="botao perigo pequeno" data-a="remover" data-p="${h(v.placa)}">Remover</button>` : ""}</td></tr>`),
      "Nenhum veículo cadastrado.")}</div>`;
  if (admin) ligarFormularioVeiculo();
  conteudo().querySelectorAll("button[data-a]").forEach((b) => b.addEventListener("click", () =>
    b.dataset.a === "historico" ? verHistorico(b.dataset.p) : acaoVeiculo(b.dataset.p, b.dataset.a)));
};

VISOES["meus-veiculos"] = async () => {
  const lista = await api("/api/veiculos");
  conteudo().innerHTML = cabecalho("Meus veículos", "Cadastre os veículos com que você entra no campus.") +
    `<div class="cartao"><h2>Cadastrar veículo</h2>${formularioVeiculo(false)}</div>
     <div class="cartao">${tabela(["Placa", "Modelo", "Cor", "Situação", ""], lista.map((v) => `<tr>
      <td>${placa(v.placa)}</td><td>${h(v.modelo || "-")}</td><td>${h(v.cor || "-")}</td>
      <td>${v.status === "ativo" ? etiqueta("ok", "Ativo") : etiqueta("erro", v.status)}</td>
      <td><button class="botao secundario pequeno" data-p="${h(v.placa)}">Histórico</button></td></tr>`), "Nenhum veículo.")}</div>`;
  ligarFormularioVeiculo();
  conteudo().querySelectorAll("button[data-p]").forEach((b) => b.addEventListener("click", () => verHistorico(b.dataset.p)));
};


VISOES.pessoas = async () => {
  const lista = await api("/api/usuarios");
  conteudo().innerHTML = cabecalho("Pessoas", "Titulares do Identity Service. Os outros serviços guardam só o UUID (referência opaca, sem chave estrangeira).") +
    `<div class="cartao">${tabela(["Nome", "Matrícula", "Perfil", "Cargo", "Unidade", "UUID"], lista.map((u) => `<tr>
      <td><strong>${h(u.nome)}</strong></td><td>${h(u.matricula)}</td><td>${etiqueta(u.perfil === "administrador" ? "erro" : u.perfil === "vigilante" ? "info" : "", u.perfil)}</td>
      <td>${h(u.cargo || "-")}</td><td>${h(u.unidade_codigo)}</td><td><code>${h(u.uuid)}</code></td></tr>`))}</div>`;
};


VISOES.auditoria = async () => {
  const lista = await api("/api/auditoria?limite=200");
  const inicial = sessionStorage.getItem("rastrear") || "";
  sessionStorage.removeItem("rastrear");
  conteudo().innerHTML = cabecalho("Auditoria", "Trilha apenas-anexação do Audit Service, alimentada por eventos de todos os contextos.") + `
    <div class="cartao"><h2>Rastrear por correlação</h2>
      <p class="sub" style="color:var(--cinza);margin-top:-6px">Reconstrói a cadeia percepção → decisão → movimentação → auditoria a partir de três serviços com bancos independentes.</p>
      <form id="form-rastreio" style="display:flex;gap:8px"><input name="c" value="${h(inicial)}" placeholder="correlacao_id" style="flex:1;padding:9px 11px;border:1px solid #cfd5dc;border-radius:8px;font-family:var(--mono)"><button class="botao">Rastrear</button></form>
      <div id="cadeia" style="margin-top:12px"></div>
    </div>
    <div class="cartao"><h2>Registros recentes</h2>
      ${tabela(["Quando", "Tipo", "Detalhes", "Ator", "Correlação"], lista.map((a) => `<tr>
        <td style="white-space:nowrap">${dataHora(a.timestamp)}</td><td><code>${h(a.tipo)}</code></td><td>${h(a.detalhes)}</td>
        <td>${h(a.ator_descricao || "-")}</td>
        <td>${a.correlacao_id ? `<a href="javascript:void 0" class="mono" data-c="${h(a.correlacao_id)}">${h(a.correlacao_id.slice(0, 8))}</a>` : "-"}</td></tr>`))}
    </div>`;
  const form = document.getElementById("form-rastreio");
  form.addEventListener("submit", (ev) => { ev.preventDefault(); rastrear(form.c.value.trim()); });
  conteudo().querySelectorAll("a[data-c]").forEach((a) => a.addEventListener("click", () => { form.c.value = a.dataset.c; rastrear(a.dataset.c); }));
  if (inicial) rastrear(inicial);
};

async function rastrear(correlacao) {
  if (!correlacao) return;
  const r = await api(`/api/rastreio/${encodeURIComponent(correlacao)}`);
  const itens = [
    ...r.passagens.map((p) => ({ t: p.criado_em, s: "movement (MySQL)", d: `Passagem ${p.placa} na ${p.faixa_nome}: ${STATUS_PASSAGEM[p.status]?.[1] || p.status}${p.motivo ? ` · motivo ${p.motivo}` : ""}` })),
    ...r.decisoes.map((d) => ({ t: d.timestamp, s: "authorization", d: `${d.autorizado ? "Autorizado" : "Negado"} [${d.modo}]: ${d.motivo}` })),
    ...r.auditoria.map((a) => ({ t: a.timestamp, s: "audit", d: `${a.tipo}: ${a.detalhes}` })),
  ].sort((a, b) => new Date(a.t) - new Date(b.t));
  document.getElementById("cadeia").innerHTML = itens.length
    ? `<ul class="cadeia">${itens.map((i) => `<li><span>${dataHora(i.t)}</span><span>${etiqueta("info", i.s)}</span><span>${h(i.d)}</span></li>`).join("")}</ul>`
    : `<div class="vazio">Nenhum registro com essa correlação.</div>`;
}


const PORTAS = { identity: 8001, vehicle: 8002, authorization: 8003, audit: 8004, sync: 8005, edge: 8006, movement: 8007 };

VISOES.arquitetura = async () => {
  const desenhar = async () => {
    const a = await api("/api/arquitetura");
    const disj = a.edge ? a.edge.disjuntor : null;
    conteudo().innerHTML = cabecalho("Arquitetura", "Estado vivo dos mecanismos da arquitetura: banco por serviço, disjuntor, outbox, réplicas e tópicos.") + `
      <div class="cartao"><h2>As três regras invioláveis</h2>
        <div class="regra"><strong>R1</strong>: Cada serviço tem o seu próprio banco, exclusivo. Nenhum serviço abre o banco de outro.</div>
        <div class="regra"><strong>R2</strong>: Nenhuma chave estrangeira cruza fronteira de serviço; referências entre contextos são UUID opacos.</div>
        <div class="regra"><strong>R3</strong>: O Edge Agent não alcança nenhum banco central: decide pela réplica local quando a rede cai.</div>
      </div>
      <div class="grade grade-4" style="margin-top:16px">
        ${Object.entries(a.servicos).map(([nome, s]) => `<div class="cartao servico">
          <div class="nome">${s ? etiqueta("ok", "no ar") : etiqueta("erro", "fora")} ${h(nome)}</div>
          <div class="meta">porta ${PORTAS[nome]}</div>
          <div class="meta">banco: <code>${h(s ? (s.banco || "edge_cache.db") : "-")}</code>${s && s.banco_ok === false ? " " + etiqueta("erro", "indisponível") : ""}</div>
          <div class="meta">broker: ${s && "broker" in s ? (s.broker ? "conectado" : "desconectado") : "-"}</div>
        </div>`).join("")}
        <div class="cartao servico"><div class="nome">${etiqueta("ok", "no ar")} portal (BFF)</div><div class="meta">porta 8080</div><div class="meta">banco: <strong>nenhum</strong></div><div class="meta">broker: ${a.broker ? "conectado" : "desconectado"}</div></div>
      </div>
      <div class="grade grade-2" style="margin-top:16px">
        <div class="cartao"><h2>Disjuntor da borda (Nygard)</h2>
          ${disj ? `<div class="disjuntor">${["FECHADO", "ABERTO", "MEIO_ABERTO"].map((e) => `<span class="${e === disj.estado ? "atual " + e : ""}">${e.replace("_", "-")}</span>`).join("")}</div>
          <div class="sub" style="color:var(--cinza)">Falhas consecutivas: ${disj.falhas}/${disj.limiar} · decisões off-line pendentes: ${a.edge.decisoes_pendentes} · réplica local: ${a.edge.veiculos_na_replica} veículos</div>`
          : `<div class="aviso-caixa erro">Edge Agent fora do ar.</div>`}
        </div>
        <div class="cartao"><h2>Consistência eventual</h2>
          ${tabela(["Mecanismo", "Estado"], [
            `<tr><td>Outbox do Vehicle</td><td>${a.outbox.vehicle ? `${a.outbox.vehicle.pendentes} pendente(s) · ${a.outbox.vehicle.publicados} publicados` : "-"}</td></tr>`,
            `<tr><td>Outbox do Movement</td><td>${a.outbox.movement ? `${a.outbox.movement.pendentes} pendente(s) · ${a.outbox.movement.publicados} publicados` : "-"}</td></tr>`,
            `<tr><td>Réplica do Authorization</td><td>${a.replica_authz ? `${a.replica_authz.veiculos_na_replica} veículos · ${a.replica_authz.eventos_processados} eventos processados` : "-"}</td></tr>`,
            `<tr><td>Sincronização da unidade</td><td>${etiqueta(a.sync.status === "sincronizado" ? "ok" : "aviso", a.sync.status)} local v${a.sync.versao_local} · servidor v${a.sync.versao_servidor}</td></tr>`,
          ])}
        </div>
      </div>
      <div class="cartao" style="margin-top:16px"><h2>Tópicos MQTT</h2>
        ${tabela(["Papel", "Tópico"], Object.entries(a.topicos).map(([k, t]) => `<tr><td>${h(k.replace("_", " "))}</td><td><code>${h(t)}</code></td></tr>`))}
      </div>`;
  };
  await desenhar();
  repetir(() => desenhar().catch(() => {}), 3000);
};


VISOES.configuracoes = async () => {
  const u = await api("/api/unidade");
  conteudo().innerHTML = cabecalho("Configurações", "Política da unidade. A mudança é replicada por evento até a borda, para valer também sem rede (RN5).") + `
    <div class="cartao" style="max-width:560px"><h2>Horário de funcionamento: Campus ${h(u.nome || estado.eu.unidade)}</h2>
      <form id="form-horario">
        <div class="linha-campos">
          <div class="campo"><label>Abertura</label><input type="time" name="abertura" value="${h(u.horario_abertura)}"></div>
          <div class="campo"><label>Fechamento</label><input type="time" name="fechamento" value="${h(u.horario_fechamento)}"></div>
        </div>
        <div class="campo"><label><input type="checkbox" name="restricao" ${u.restricao_horario ? "checked" : ""}> Restringir acesso fora do horário</label></div>
        <button class="botao">Salvar política</button>
      </form>
    </div>`;
  const form = document.getElementById("form-horario");
  form.addEventListener("submit", async (ev) => {
    ev.preventDefault();
    try {
      const r = await api("/api/unidade/horario", { method: "POST", body: JSON.stringify({
        abertura: form.abertura.value, fechamento: form.fechamento.value, restricao: form.restricao.checked }) });
      if (!r.ok) throw new Error(r.erro);
      toast("Política salva e publicada para a borda.", "ok");
    } catch (e) { toast(e.message, "erro"); }
  });
};


(async function iniciar() {
  estado.eu = await api("/api/eu");
  montarMenu();
  document.getElementById("menu-botao").addEventListener("click", () =>
    document.getElementById("lateral").classList.toggle("aberta"));
  window.addEventListener("hashchange", navegar);
  atualizarStatusTopo();
  setInterval(atualizarStatusTopo, 10000);
  navegar();
})();

const estado = {
  contratos: [],
  contratoAtivo: "corte_religacao",
  resumoAtivo: null,
  interactionId: null,
};

function esc(valor) {
  return String(valor ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function fmtInt(valor) {
  return Math.round(Number(valor || 0)).toLocaleString("pt-BR");
}

function fmtPct(valor) {
  if (valor === null || valor === undefined) return "N/D";
  return `${Number(valor).toFixed(1).replace(".", ",")}%`;
}

function fmtBrl(valor) {
  if (valor === null || valor === undefined) return "N/D";
  return Number(valor).toLocaleString("pt-BR", {
    style: "currency",
    currency: "BRL",
  });
}

async function apiFetch(url, opcoes = {}) {
  const headers = new Headers(opcoes.headers || {});
  if (opcoes.body && !headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json");
  }
  const resp = await fetch(url, { ...opcoes, headers });
  if (!resp.ok) {
    let detalhe = `Erro ${resp.status}`;
    try {
      const errJson = await resp.json();
      if (errJson.detail) detalhe = errJson.detail;
    } catch (_) {}
    throw new Error(detalhe);
  }
  return resp;
}

function aplicarTema(tema) {
  document.documentElement.setAttribute("data-theme", tema);
  localStorage.setItem("bot_sergipe_theme", tema);
  const btn = document.getElementById("btn-theme");
  btn.textContent = tema === "dark" ? "☀️" : "🌙";
}

async function inicializarApp() {
  const temaSalvo = localStorage.getItem("bot_sergipe_theme") || "dark";
  aplicarTema(temaSalvo);

  const contResp = await apiFetch("/api/v1/contratos");
  const contData = await contResp.json();
  estado.contratos = contData.contratos || [];

  const select = document.getElementById("select-contrato");
  select.innerHTML = "";
  for (const c of estado.contratos) {
    const opt = document.createElement("option");
    opt.value = c.id;
    opt.textContent = `${c.icone} ${c.nome}`;
    select.appendChild(opt);
  }
  if (estado.contratos.length > 0) {
    estado.contratoAtivo = estado.contratos[0].id;
    select.value = estado.contratoAtivo;
  }

  await carregarContextoContrato();
}

async function carregarContextoContrato() {
  const cid = estado.contratoAtivo;
  const perfil = estado.contratos.find((c) => c.id === cid);
  if (perfil) {
    document.getElementById("brand-icon").textContent = perfil.icone;
  }
  estado.interactionId = null;
  document.getElementById("chat-mensagens").innerHTML = "";

  const resp = await apiFetch(`/api/v1/${cid}/resumo`);
  estado.resumoAtivo = await resp.json();

  preencherFiltrosContrato();
  renderizarAtalhosChat();
  await renderizarCapacidadesESync();
  await Promise.all([carregarPainelProducao(), carregarAuditoria()]);
}

function preencherFiltrosContrato() {
  const cid = estado.contratoAtivo;
  const opcoes = estado.resumoAtivo?.opcoes_filtros || {};
  const wrapCiclo = document.getElementById("wrap-filtro-ciclo");
  const wrapDatas = document.getElementById("wrap-filtro-datas");
  const selReg = document.getElementById("filtro-regional");

  selReg.innerHTML = '<option value="">Todas as regionais</option>';
  for (const r of opcoes.regionais || []) {
    const opt = document.createElement("option");
    opt.value = r;
    opt.textContent = r;
    selReg.appendChild(opt);
  }

  if (cid === "corte_religacao") {
    wrapCiclo.classList.remove("hidden");
    wrapDatas.classList.add("hidden");
    const selCiclo = document.getElementById("filtro-ciclo");
    selCiclo.innerHTML = "";
    const ciclos = opcoes.ciclos || [];
    if (ciclos.length === 0) {
      selCiclo.innerHTML = '<option value="">Sem ciclos</option>';
    } else {
      for (const c of [...ciclos].reverse()) {
        const opt = document.createElement("option");
        opt.value = c;
        opt.textContent = c;
        selCiclo.appendChild(opt);
      }
    }
  } else {
    wrapCiclo.classList.add("hidden");
    wrapDatas.classList.remove("hidden");
    const datas = opcoes.datas || [];
    const di = document.getElementById("filtro-data-inicio");
    const df = document.getElementById("filtro-data-fim");
    di.value = datas[0] || "";
    df.value = datas[datas.length - 1] || "";
  }
}

async function carregarPainelProducao() {
  const cid = estado.contratoAtivo;
  const grid = document.getElementById("kpi-grid");
  const thead = document.querySelector("#tabela-producao thead");
  const tbody = document.querySelector("#tabela-producao tbody");

  if (!estado.resumoAtivo?.disponivel) {
    grid.innerHTML = '<div class="panel-card muted">Base ainda não carregada para este contrato.</div>';
    thead.innerHTML = "";
    tbody.innerHTML = "";
    return;
  }

  const params = new URLSearchParams();
  const reg = document.getElementById("filtro-regional").value;
  const busca = document.getElementById("filtro-busca").value.trim();
  if (reg) params.set("regional", reg);
  if (busca) params.set("busca", busca);

  if (cid === "corte_religacao") {
    const ciclo = document.getElementById("filtro-ciclo").value;
    if (ciclo) params.set("ciclo", ciclo);
  } else {
    const di = document.getElementById("filtro-data-inicio").value;
    const df = document.getElementById("filtro-data-fim").value;
    if (di) params.set("data_inicio", di);
    if (df) params.set("data_fim", df);
  }

  const dados = await (await apiFetch(`/api/v1/${cid}/painel?${params.toString()}`)).json();
  const k = dados.kpis || {};

  if (cid === "corte_religacao") {
    const cards = [
      { cls: "", label: "Total OS", val: fmtInt(k.total_os), sub: `${fmtInt(k.total_equipes)} equipes` },
      { cls: "green", label: "Concluídas", val: fmtInt(k.concluidas), sub: `${k.equipes_bateram_meta || 0} na meta` },
      { cls: "red", label: "Improdutivas", val: fmtInt(k.improdutivas), sub: "Não concluídas" },
      { cls: "", label: "Taxa Execução", val: fmtPct(k.taxa_execucao_pct), sub: "Concluídas / Total" },
      { cls: "amber", label: "SLA no Prazo", val: fmtPct(k.sla_pct), sub: `${fmtInt(k.sla_avaliados)} avaliadas` },
      { cls: "purple", label: "Faturamento", val: fmtBrl(k.faturamento_total), sub: `Meta geral ${fmtPct(k.pct_meta_geral)}` },
    ];
    grid.innerHTML = cards
      .map(
        (c) => `
        <div class="kpi-card ${c.cls}">
          <div class="kpi-label">${esc(c.label)}</div>
          <div class="kpi-value">${esc(c.val)}</div>
          <div class="kpi-sub">${esc(c.sub)}</div>
        </div>`
      )
      .join("");

    thead.innerHTML = `<tr>
      <th>Regional</th><th>Equipe</th><th>Veículo</th><th>Concl.</th><th>Total</th><th>Exec.%</th><th>SLA%</th><th>Faturamento</th><th>Meta</th>
    </tr>`;
    tbody.innerHTML = (dados.equipes || [])
      .map((eq) => {
        const pct = Number(eq.pct_meta || 0);
        const clsBar = pct >= 100 ? "" : pct >= 70 ? "warn" : "low";
        return `<tr>
          <td>${esc(eq.regional)}</td>
          <td>${esc(eq.nome_equipe)}</td>
          <td>${esc(eq.tipo_veiculo)}</td>
          <td>${esc(fmtInt(eq.concluidas))}</td>
          <td>${esc(fmtInt(eq.total_os))}</td>
          <td>${esc(fmtPct(eq.taxa_execucao_pct))}</td>
          <td>${esc(fmtPct(eq.sla_pct))}</td>
          <td>${esc(fmtBrl(eq.faturamento))}</td>
          <td>
            <div class="progress-track"><div class="progress-fill ${clsBar}" style="width:${Math.min(100, pct)}%"></div></div>
            ${esc(fmtPct(pct))}
          </td>
        </tr>`;
      })
      .join("");
  } else {
    const cards = [
      { cls: "", label: "Total Visitas", val: fmtInt(k.total), sub: `${fmtInt(k.agentes_ativos)} agentes ativos` },
      { cls: "green", label: "Vendas (Se Liga)", val: fmtInt(k.vendas), sub: `Conversão ${fmtPct(k.taxa_conversao_pct)}` },
      { cls: "amber", label: "Ausente", val: fmtInt(k.ausente), sub: fmtPct(k.pct_ausente) },
      { cls: "red", label: "Recusa", val: fmtInt(k.recusa), sub: fmtPct(k.pct_recusa) },
      { cls: "purple", label: "Fraude / Outros", val: `${fmtInt(k.fraude)} / ${fmtInt(k.outros)}`, sub: `Meta geral ${fmtPct(k.pct_meta_geral)}` },
    ];
    grid.innerHTML = cards
      .map(
        (c) => `
        <div class="kpi-card ${c.cls}">
          <div class="kpi-label">${esc(c.label)}</div>
          <div class="kpi-value">${esc(c.val)}</div>
          <div class="kpi-sub">${esc(c.sub)}</div>
        </div>`
      )
      .join("");

    thead.innerHTML = `<tr>
      <th>Regional</th><th>Equipe</th><th>Agente</th><th>Vendas</th><th>Ausente</th><th>Recusa</th><th>Total</th><th>Conv.%</th><th>Meta</th>
    </tr>`;
    tbody.innerHTML = (dados.agentes || [])
      .map((ag) => {
        const pct = Number(ag.pct_meta || 0);
        const clsBar = pct >= 100 ? "" : pct >= 70 ? "warn" : "low";
        return `<tr>
          <td>${esc(ag.regional)}</td>
          <td>${esc(ag.equipe)}</td>
          <td>${esc(ag.agente)}</td>
          <td>${esc(fmtInt(ag.vendas))}</td>
          <td>${esc(fmtInt(ag.ausente))}</td>
          <td>${esc(fmtInt(ag.recusa))}</td>
          <td>${esc(fmtInt(ag.total))}</td>
          <td>${esc(fmtPct(ag.taxa_conversao_pct))}</td>
          <td>
            <div class="progress-track"><div class="progress-fill ${clsBar}" style="width:${Math.min(100, pct)}%"></div></div>
            ${esc(fmtPct(pct))}
          </td>
        </tr>`;
      })
      .join("");
  }
}

function renderizarAtalhosChat() {
  const bar = document.getElementById("chat-atalhos");
  const atalhos = estado.resumoAtivo?.atalhos || [];
  bar.innerHTML = "";
  for (const item of atalhos.slice(0, 6)) {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "chip-btn";
    btn.textContent = item.rotulo;
    btn.addEventListener("click", () => enviarPerguntaChat(item.pergunta));
    bar.appendChild(btn);
  }
}

function adicionarMensagemChat(role, texto, graficos = []) {
  const box = document.getElementById("chat-mensagens");
  const div = document.createElement("div");
  div.className = `msg ${role}`;
  div.textContent = texto;

  if (Array.isArray(graficos) && graficos.length > 0) {
    const pre = document.createElement("pre");
    pre.className = "code-box";
    pre.textContent = graficos
      .map((g) => `📊 ${g.titulo} (${(g.dados || []).length} registro(s))`)
      .join("\n");
    div.appendChild(pre);
  }
  box.appendChild(div);
  box.scrollTop = box.scrollHeight;
}

async function enviarPerguntaChat(pergunta) {
  const texto = (pergunta || "").trim();
  if (!texto) return;
  adicionarMensagemChat("user", texto);

  const btn = document.getElementById("btn-enviar-chat");
  btn.disabled = true;
  try {
    const resp = await apiFetch(`/api/v1/${estado.contratoAtivo}/chat`, {
      method: "POST",
      body: JSON.stringify({
        pergunta: texto,
        interaction_id: estado.interactionId,
      }),
    });
    const dados = await resp.json();
    estado.interactionId = dados.interaction_id || null;
    adicionarMensagemChat("assistant", dados.texto, dados.graficos || []);
  } catch (err) {
    adicionarMensagemChat("assistant", `⚠️ ${err.message}`);
  } finally {
    btn.disabled = false;
  }
}

async function carregarAuditoria() {
  const cid = estado.contratoAtivo;
  const kpiBox = document.getElementById("auditoria-kpis");
  const tbody = document.querySelector("#tabela-auditoria tbody");
  const selTipo = document.getElementById("filtro-tipo-anomalia");

  if (!estado.resumoAtivo?.disponivel) {
    kpiBox.innerHTML = "";
    tbody.innerHTML = '<tr><td colspan="6" class="muted">Base não carregada.</td></tr>';
    return;
  }

  const params = new URLSearchParams({ tamanho_pagina: "30" });
  if (selTipo.value) params.set("tipo_anomalia", selTipo.value);
  if (cid === "corte_religacao") {
    const ciclo = document.getElementById("filtro-ciclo").value;
    if (ciclo) params.set("ciclo", ciclo);
  }

  const dados = await (await apiFetch(`/api/v1/${cid}/auditoria?${params.toString()}`)).json();
  const res = dados.resumo || {};
  const contagens = res.contagem_por_tipo || {};

  if (selTipo.options.length <= 1) {
    for (const chave of Object.keys(contagens)) {
      const opt = document.createElement("option");
      opt.value = chave;
      opt.textContent = chave;
      selTipo.appendChild(opt);
    }
  }

  kpiBox.innerHTML = Object.entries(contagens)
    .map(
      ([tipo, qtd]) => `
      <div class="kpi-card amber">
        <div class="kpi-label">${esc(tipo)}</div>
        <div class="kpi-value">${esc(fmtInt(qtd))}</div>
        <div class="kpi-sub">apontamento(s)</div>
      </div>`
    )
    .join("");

  const itens = dados.itens_pagina || [];
  if (itens.length === 0) {
    tbody.innerHTML = '<tr><td colspan="6" class="muted">Nenhuma anomalia encontrada neste recorte.</td></tr>';
    return;
  }
  tbody.innerHTML = itens
    .map((item) => {
      const nome = item.equipe || item.agente || "-";
      const ref = item.ordem_servico || item.nr_visita || "-";
      const link = item.google_maps_url
        ? `<a href="${esc(item.google_maps_url)}" target="_blank" rel="noopener noreferrer">Abrir Maps</a>`
        : "—";
      return `<tr>
        <td>${esc(item.tipo_rotulo || item.tipo_anomalia)}</td>
        <td>${esc(item.data || "-")}</td>
        <td>${esc(nome)}</td>
        <td>${esc(ref)}</td>
        <td>${esc(item.detalhe || "")}</td>
        <td>${link}</td>
      </tr>`;
    })
    .join("");
}

async function renderizarCapacidadesESync() {
  const perfil = estado.contratos.find((c) => c.id === estado.contratoAtivo);
  const capBox = document.getElementById("lista-capacidades");
  capBox.innerHTML = (perfil?.capacidades_ui || [])
    .map(
      (c) => `
      <div class="cap-item">
        <span>${esc(c.rotulo)}</span>
        <span>${c.disponivel ? "✅ Disponível" : "➖ Não consta na base"}</span>
      </div>`
    )
    .join("");

  const syncBox = document.getElementById("lista-sync-fontes");
  try {
    const syncData = await (await apiFetch("/api/v1/sync/fontes")).json();
    const fontes = syncData.fontes || [];
    syncBox.innerHTML = fontes.length
      ? fontes
          .map(
            (f) =>
              `<div class="cap-item"><span>${esc(f.nome)} (${esc(f.tipo)})</span><span>${esc(f.ultimo_status)}</span></div>`
          )
          .join("")
      : '<p class="muted">Nenhuma fonte externa cadastrada ainda.</p>';
  } catch (err) {
    syncBox.textContent = err.message;
  }
}

async function baixarResumoExecutivo(formato) {
  const cid = estado.contratoAtivo;
  const params = new URLSearchParams({ formato });
  if (cid === "corte_religacao") {
    const ciclo = document.getElementById("filtro-ciclo").value;
    if (ciclo) params.set("ciclo", ciclo);
  } else {
    const di = document.getElementById("filtro-data-inicio").value;
    const df = document.getElementById("filtro-data-fim").value;
    if (di) params.set("data_inicio", di);
    if (df) params.set("data_fim", df);
  }
  const resp = await apiFetch(`/api/v1/${cid}/resumo-executivo?${params.toString()}`);
  const blob = await resp.blob();
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = `resumo_executivo_${cid}.${formato === "markdown" ? "md" : "pdf"}`;
  document.body.appendChild(a);
  a.click();
  a.remove();
  URL.revokeObjectURL(url);
}

document.addEventListener("DOMContentLoaded", () => {
  document.getElementById("btn-theme").addEventListener("click", () => {
    const atual = document.documentElement.getAttribute("data-theme") || "dark";
    aplicarTema(atual === "dark" ? "light" : "dark");
  });

  for (const btn of document.querySelectorAll(".tab-btn")) {
    btn.addEventListener("click", () => {
      for (const b of document.querySelectorAll(".tab-btn")) b.classList.remove("active");
      for (const p of document.querySelectorAll(".tab-panel")) p.classList.remove("active");
      btn.classList.add("active");
      document.getElementById(`tab-${btn.dataset.tab}`).classList.add("active");
    });
  }

  document.getElementById("select-contrato").addEventListener("change", (ev) => {
    estado.contratoAtivo = ev.target.value;
    document.getElementById("filtro-tipo-anomalia").innerHTML =
      '<option value="">Todos os detectores</option>';
    carregarContextoContrato();
  });

  document.getElementById("btn-aplicar-filtros").addEventListener("click", carregarPainelProducao);
  document.getElementById("btn-atualizar-auditoria").addEventListener("click", carregarAuditoria);
  document.getElementById("btn-dl-md").addEventListener("click", () => baixarResumoExecutivo("markdown"));
  document.getElementById("btn-dl-pdf").addEventListener("click", () => baixarResumoExecutivo("pdf"));

  document.getElementById("btn-nova-conversa").addEventListener("click", () => {
    estado.interactionId = null;
    document.getElementById("chat-mensagens").innerHTML = "";
  });

  document.getElementById("chat-form").addEventListener("submit", (ev) => {
    ev.preventDefault();
    const inp = document.getElementById("chat-input");
    const val = inp.value;
    inp.value = "";
    enviarPerguntaChat(val);
  });

  document.getElementById("btn-sync-todas").addEventListener("click", async () => {
    try {
      await apiFetch("/api/v1/sync/executar", { method: "POST", body: JSON.stringify({}) });
      await carregarContextoContrato();
    } catch (err) {
      alert(err.message);
    }
  });

  inicializarApp().catch((err) => {
    console.error(err);
  });
});

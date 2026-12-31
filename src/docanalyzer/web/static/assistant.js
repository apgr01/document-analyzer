/* Assistente: la chat con Gemini, alla creazione del progetto e dentro un progetto.
 *
 *   mountAssistant(box, options) disegna la chat in ``box`` e restituisce { refresh, redraw }.
 *   renderProjectAssistant(ctx)  la scheda "Assistente" di un progetto (solo discussione).
 *
 * options:
 *   baseUrl        API della conversazione (GET, POST, DELETE, /preview, /pages)
 *   promptUrl      API delle indicazioni modificabili; instructionsKey: la loro bozza nel browser
 *   intro, starters, help: [riassunto, dettagli]   testi della chat vuota e dell'aiuto
 *   extraBody()    dati in più da mandare con ogni messaggio (es. la tabella del modulo)
 * solo alla creazione (senza, la chat non mostra né applica proposte):
 *   getTable()     la tabella attuale del modulo { name, description, row, columns, instructions }
 *   getIncluded()  gli id degli altri PDF già inclusi nel progetto
 *   applyTable(t, { manual })   applica una proposta di tabella (manual: poi apri il modulo)
 *   include(id, on)             include o toglie un PDF della biblioteca
 *   openManual()                apre il modulo della tabella (pulsante "Modifica la tabella a mano")
 *
 * Usa le utilità di app.js e components.js (renderMarkdown, pollJob, promptEditor).
 */
"use strict";

function mountAssistant(box, opts) {
  const base = opts.baseUrl;
  const state = { data: null, pending: null, error: "" };
  const [helpSummary, helpDetails] = opts.help;

  box.innerHTML = `
    <div class="row"><h3 class="m-0">Assistente</h3><span class="spacer"></span>
      <button class="secondary small" type="button" id="as-pages">Pagine allegate…</button>
      <button class="secondary small" type="button" id="as-preview">Vedi il prompt</button>
      <button class="secondary small" type="button" id="as-reset">Ricomincia</button></div>
    <p class="small muted m-0" id="as-meta"></p>
    ${helpBlock(opts.helpKey || "assistant", helpSummary, helpDetails)}
    <div id="as-warn"></div>
    <div class="chat-log" id="as-log" aria-live="polite"></div>
    <div class="chat-compose">
      <textarea id="as-input" rows="2" placeholder="Scrivi all'assistente… (Invio per mandare, Maiusc+Invio per andare a capo)"></textarea>
      <div class="row">
        ${opts.openManual ? '<button class="secondary" type="button" id="as-manual">Modifica la tabella a mano</button>' : ""}
        <span class="spacer"></span>
        <button class="gemini" type="button" id="as-send">Invia</button></div>
    </div>
    <details class="chat-settings"><summary class="small">Indicazioni per l'assistente (come deve aiutarti)</summary>
      <div id="as-instr"></div></details>`;

  const log = $("#as-log", box), input = $("#as-input", box), send = $("#as-send", box);
  const instructions = promptEditor($("#as-instr", box), opts.promptUrl, opts.instructionsKey);
  const body = message => ({ message, ...(opts.extraBody ? opts.extraBody() : {}),
                             gemini_instructions: instructions.value() });

  // ---------------------------------------------------------------- disegno
  const draw = () => {
    const d = state.data;
    $("#as-meta", box).textContent = `✨ una richiesta per messaggio · pagine allegate: ${d.pages.length
      ? `${d.pages.join(", ")}${d.doc_title ? ` di ${d.doc_title}` : ""}` : "nessuna"} · ${d.analyzed} catalog${d.analyzed === 1
      ? "o" : "hi"} della biblioteca${d.documents ? " fuori dal progetto" : ""}`;
    const warn = d.seed_analyzed === undefined || (d.seed_analyzed && d.seed_guide) ? "" : `${d.seed_analyzed
      ? "" : "Questo catalogo non è ancora analizzato: l'assistente si baserà soprattutto sulle pagine allegate. "}${d.seed_guide
      ? "" : "Non ha una guida all'indicizzazione."}`;
    $("#as-warn", box).innerHTML = warn ? `<p class="note warn small">${warn}</p>` : "";
    const messages = d.messages;
    const last = messages[messages.length - 1];
    log.innerHTML = (messages.length ? "" : `<div class="chat-msg assistant">${renderMarkdown(opts.intro)}</div>`)
      + messages.map((m, i) => m.role === "user"
        ? `<div class="chat-msg user">${renderMarkdown(m.text)}</div>`
        : `<div class="chat-msg assistant">${renderMarkdown(m.text)}${m.table && opts.applyTable ? proposalCard(m.table, i) : ""}
            ${m.catalogs.length && opts.include ? catalogAdvice(m.catalogs) : ""}
            ${m.problems.length ? `<p class="small muted">${m.problems.map(esc).join(" ")}</p>` : ""}</div>`).join("")
      + (state.pending ? `<div class="chat-msg user">${renderMarkdown(state.pending.text)}</div>
          <div class="chat-msg assistant pending"><span class="spinner"></span>
            <span class="chat-status">${esc(state.pending.message || "Gemini sta pensando…")}</span>
            <button class="secondary small" type="button" id="as-stop">Ferma</button></div>` : "")
      + (state.error ? `<p class="note error small">${esc(state.error)}</p>` : "");
    const chips = state.pending ? [] : !messages.length ? opts.starters : (last && last.suggestions) || [];
    if (chips.length) log.insertAdjacentHTML("beforeend", `<div class="chips chat-suggestions">${chips.map(s =>
      `<button type="button" class="chip" data-suggest="${esc(s)}">${esc(s)}</button>`).join("")}</div>`);
    send.disabled = !!state.pending;
    send.classList.toggle("is-busy", !!state.pending);
    $("#as-reset", box).disabled = !!state.pending || !messages.length;
    bind();
    log.scrollTop = log.scrollHeight;
  };

  const proposalCard = (t, i) => {
    const cur = opts.getTable();
    const curByName = new Map(cur.columns.map(c => [normName(c.name), c]));
    const newNames = new Set(t.columns.map(c => normName(c.name)));
    const same = (a, b) => a.description === b.description && !!a.header === !!b.header && !!a.key === !!b.key;
    const rows = t.columns.map(c => {
      const old = curByName.get(normName(c.name));
      const cls = !old ? "added" : same(old, c) ? "same" : "changed";
      return `<li class="${cls}"><code>${esc(c.name)}</code>${c.header ? ' <span class="badge">intestazione</span>' : ""}${c.key
        ? ' <span class="badge">chiave</span>' : ""}${c.description ? ` <span class="small muted">— ${esc(c.description)}</span>` : ""}</li>`;
    }).concat(cur.columns.filter(c => !newNames.has(normName(c.name)))
      .map(c => `<li class="removed" title="Non c'è nella proposta: verrebbe tolta"><code>${esc(c.name)}</code></li>`));
    const applied = cur.row === t.row && cur.columns.length === t.columns.length
      && t.columns.every(c => curByName.has(normName(c.name)) && same(curByName.get(normName(c.name)), c));
    return `<div class="chat-proposal">
      <div class="row"><strong>Proposta di tabella</strong>${applied ? ' <span class="badge ok">nella tabella</span>' : ""}</div>
      <p class="small"><span class="muted">Una riga =</span> ${esc(t.row)}</p>
      <ul class="chat-cols">${rows.join("")}</ul>
      ${t.instructions ? `<p class="small"><span class="muted">Indicazioni:</span> ${esc(t.instructions)}</p>` : ""}
      <p class="small muted chat-legend"><span class="added">nuova</span> · <span class="changed">cambiata</span> ·
        <span class="removed">tolta</span> rispetto alla tabella attuale</p>
      <div class="row">
        <button class="small" type="button" data-apply="${i}" ${applied ? "disabled" : ""}>Applica alla tabella</button>
        <button class="secondary small" type="button" data-apply-manual="${i}">Applica e modifica a mano</button></div>
    </div>`;
  };

  const catalogAdvice = list => {
    const included = new Set(opts.getIncluded());
    return `<ul class="chat-catalogs">${list.map(r => `
      <li class="${r.verdict === "consigliato" ? "ok" : "no"}">
        <span class="badge ${r.verdict === "consigliato" ? "ok" : "warn"}">${esc(r.verdict)}</span>
        <a href="#/biblioteca/c/${enc(r.document)}" target="_blank" rel="noopener">${esc(r.title)}</a>
        <span class="small muted">— ${esc(r.reason)}</span>
        ${included.has(r.document)
          ? `<button class="secondary small" type="button" data-include="${esc(r.document)}" data-on="0">Togli dal progetto</button>`
          : `<button class="${r.verdict === "consigliato" ? "" : "secondary"} small" type="button" data-include="${esc(r.document)}"
              data-on="1">${r.verdict === "consigliato" ? "Includi nel progetto" : "Includi comunque"}</button>`}</li>`).join("")}</ul>`;
  };

  // ---------------------------------------------------------------- azioni
  const bind = () => {
    $$("[data-suggest]", log).forEach(b => b.addEventListener("click", () => ask(b.dataset.suggest)));
    $$("[data-apply]", log).forEach(b => b.addEventListener("click", () => {
      opts.applyTable(state.data.messages[+b.dataset.apply].table, { manual: false }); draw();
    }));
    $$("[data-apply-manual]", log).forEach(b => b.addEventListener("click", () => {
      opts.applyTable(state.data.messages[+b.dataset.applyManual].table, { manual: true }); draw();
    }));
    $$("[data-include]", log).forEach(b => b.addEventListener("click", () => {
      opts.include(b.dataset.include, b.dataset.on === "1"); draw();
    }));
    const stop = $("#as-stop", log);
    if (stop) stop.addEventListener("click", () => busy(stop, () => api("POST", `/api/jobs/${state.pending.job}/cancel`)));
  };

  const follow = async (job, text) => {
    state.pending = { text, job: job.id, message: job.message };
    state.error = "";
    draw();
    const end = await pollJob(job, j => {
      state.pending.message = j.message;
      const el = $(".chat-status", log);
      if (el && j.message) el.textContent = j.message;
    });
    state.pending = null;
    if (end.status === "completato") state.data = await api("GET", base);
    else {
      state.error = end.status === "annullato" ? "Risposta fermata: il messaggio non è stato salvato."
        : `Gemini non ha risposto: ${end.error || "errore"}. Il messaggio è rimasto nella casella: puoi rimandarlo.`;
      if (!input.value.trim()) input.value = text;
    }
    draw();
  };

  const ask = async text => {
    text = (text ?? input.value).trim();
    if (!text || state.pending) return;
    const job = await busy(send, () => api("POST", base, body(text)));
    if (!job) return;
    if (input.value.trim() === text) input.value = "";
    await follow(job, text);
  };

  send.addEventListener("click", () => ask());
  input.addEventListener("keydown", e => {
    if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); ask(); }
  });
  if (opts.openManual) $("#as-manual", box).addEventListener("click", () => opts.openManual());
  $("#as-preview", box).addEventListener("click", e => busy(e.target, async () => {
    const p = await api("POST", `${base}/preview`, body(input.value.trim() || "(il tuo prossimo messaggio)"));
    showText("Prompt per Gemini", p.prompt, `${p.sent} schede della biblioteca su ${p.analyzed}; pagine allegate: ${
      p.pages.length ? p.pages.join(", ") : "nessuna"}.`);
  }));
  $("#as-reset", box).addEventListener("click", async e => {
    const ok = await confirmDialog({ title: "Ricominciare la conversazione?", ok: "Ricomincia", danger: true,
      html: "<p>I messaggi con l'assistente vengono cancellati. La tabella e i PDF inclusi restano come sono.</p>" });
    if (ok) await busy(e.target, async () => { state.data = await api("DELETE", base); state.error = ""; draw(); });
  });
  $("#as-pages", box).addEventListener("click", async e => {
    const d = state.data;
    const ok = await confirmDialog({ title: "Pagine allegate a ogni messaggio", ok: "Salva", html: `
      <p>Gemini le vede insieme alle informazioni scritte: servono a ragionare su ciò che c'è davvero nelle pagine.
        Ogni messaggio le rimanda tutte (al massimo ${d.max_pages}).</p>
      ${d.documents ? `<label for="as-pages-doc">PDF</label><select id="as-pages-doc">${d.documents.map(x =>
        `<option value="${esc(x.id)}" ${x.id === d.doc ? "selected" : ""}>${esc(x.title)}</option>`).join("")}</select>` : ""}
      <label for="as-pages-input">Pagine <span class="muted small">(es. 3, 7-8; vuoto = nessuna)</span></label>
      <input type="text" id="as-pages-input" value="${esc(d.pages.join(", "))}">
      <label class="row check"><input type="checkbox" id="as-pages-default" ${d.pages_default ? "checked" : ""}>
        quelle di default (${d.documents ? "tre tra le pagine da indicizzare" : "le prime pagine delle collezioni <em>dati</em>"})</label>` });
    if (!ok) return;
    const useDefault = $("#as-pages-default").checked, text = $("#as-pages-input").value;
    const doc = d.documents ? $("#as-pages-doc").value : undefined;
    await busy(e.target, async () => {
      state.data = await api("PUT", `${base}/pages`, { doc, pages: useDefault ? null : text });
      draw();
    });
  });

  const refresh = async () => {
    state.data = await api("GET", base);
    draw();
    if (state.data.job && state.data.job.status === "in_corso") follow(state.data.job, "(messaggio in corso)");
  };
  refresh();
  return { refresh, redraw: () => state.data && draw() };
}

// ------------------------------------------------------------------ nel progetto: solo discussione
function renderProjectAssistant(ctx) {
  const { pid, box } = ctx;
  box.innerHTML = `<div class="panel chat" id="p-assistant"></div>`;
  mountAssistant($("#p-assistant", box), {
    baseUrl: `/api/projects/${enc(pid)}/assistant`, helpKey: "project-assistant",
    promptUrl: "/api/library/assistant-project-prompt", instructionsKey: "assistant-project-instructions",
    intro: "Ciao! Possiamo ragionare su come migliorare il progetto: la **tabella**, i **PDF** da aggiungere o togliere, "
      + "le **pagine**, le **note** e la **guida**, oppure le **segnalazioni delle verifiche**. Ti dico cosa farei e "
      + "dove si cambia; le modifiche le fai tu, nei passi del progetto.",
    starters: ["Cosa miglioreresti di questo progetto?", "Quali altri cataloghi potrei aggiungere?",
               "Come leggo le segnalazioni delle verifiche?"],
    help: ["Ragiona con Gemini sul progetto: ti consiglia, ma le modifiche le fai tu nei passi ①–⑥.",
      `<p>Ogni messaggio è <strong>una richiesta a Gemini</strong> con la tabella, i PDF del progetto (pagine da
        indicizzare, note, guida, avanzamento), l'esito delle verifiche, alcune pagine di un PDF (si cambiano con
        <em>Pagine allegate</em>), la conversazione e le schede degli altri cataloghi analizzati della biblioteca.</p>
      <p>L'assistente non cambia niente: quando consiglia una modifica ti dice in quale passo farla. La conversazione
        resta salvata nel progetto.</p>`],
  });
}

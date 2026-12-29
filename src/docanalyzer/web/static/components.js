/* Componenti comuni dell'interfaccia: piccoli costruttori di HTML usati da tutte le schermate.
 *
 * - helpBlock(key, summary, details): una riga di spiegazione sempre visibile; il resto si apre
 *   con il "?" e la scelta (aperto/chiuso) resta ricordata nel browser per quella chiave.
 *
 * - renderMarkdown(text): Markdown semplice (paragrafi, elenchi, grassetto, corsivo, codice) da un testo
 *   NON fidato (es. una risposta di Gemini): tutto viene prima reso sicuro con esc().
 * - pollJob(job, onTick): aspetta la fine di un lavoro del server, chiamando onTick a ogni controllo.
 * - promptEditor(box, url, draftKey): indicazioni per Gemini modificabili (predefinito personale o
 *   di fabbrica); restituisce { value() }.
 *
 * Lo stile è in css/app.css (sezioni "aiuto" e "assistente"). Viene caricato prima degli altri script.
 */
"use strict";

const HELP_STORE = "docanalyzer:help-open";

function helpOpenKeys() {
  try { return new Set(JSON.parse(localStorage.getItem(HELP_STORE) || "[]")); } catch { return new Set(); }
}

/** Spiegazione a richiesta. ``summary`` e ``details`` sono HTML scritto dal programma (non dati). */
function helpBlock(key, summary, details) {
  const open = helpOpenKeys().has(key) ? " open" : "";
  return `<details class="help" data-help="${key}"${open}><summary>${summary}</summary>
    <div class="help-body">${details}</div></details>`;
}

// ricorda quali spiegazioni sono aperte (l'evento toggle non risale: si ascolta in cattura)
document.addEventListener("toggle", e => {
  const el = e.target;
  if (!(el instanceof HTMLDetailsElement) || !el.classList.contains("help")) return;
  const keys = helpOpenKeys();
  if (el.open) keys.add(el.dataset.help); else keys.delete(el.dataset.help);
  try { localStorage.setItem(HELP_STORE, JSON.stringify([...keys])); } catch { /* ignorato */ }
}, true);

// ------------------------------------------------------------------ Markdown semplice e sicuro
function renderMarkdown(text) {
  const inline = line => esc(line)
    .replace(/`([^`]+)`/g, "<code>$1</code>")
    .replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>")
    .replace(/(^|[\s(])[*_]([^*_\s][^*_]*)[*_](?=[\s).,;:!?]|$)/g, "$1<em>$2</em>");
  const out = [];
  let list = null;
  const close = () => { if (list) { out.push(`<${list.tag}>${list.items.join("")}</${list.tag}>`); list = null; } };
  String(text || "").split(/\r?\n/).forEach(raw => {
    const line = raw.trim();
    const bullet = line.match(/^[-*•]\s+(.*)$/), numbered = line.match(/^\d+[.)]\s+(.*)$/);
    if (bullet || numbered) {
      const tag = bullet ? "ul" : "ol";
      if (!list || list.tag !== tag) { close(); list = { tag, items: [] }; }
      list.items.push(`<li>${inline((bullet || numbered)[1])}</li>`);
    } else if (!line) close();
    else {
      close();
      const heading = line.match(/^#{1,6}\s+(.*)$/);
      out.push(heading ? `<p><strong>${inline(heading[1])}</strong></p>` : `<p>${inline(line)}</p>`);
    }
  });
  close();
  return out.join("");
}

// ------------------------------------------------------------------ lavori del server
/** Aspetta la fine di un lavoro (stato diverso da "in_corso") e restituisce il suo stato finale. */
async function pollJob(job, onTick = () => {}, interval = 1000) {
  while (job.status === "in_corso") {
    onTick(job);
    await new Promise(resolve => setTimeout(resolve, interval));
    job = await api("GET", `/api/jobs/${job.id}`);
  }
  return job;
}

// ------------------------------------------------------------------ indicazioni per Gemini
/** Casella con le indicazioni: il testo resta nella bozza del browser finché non lo salvi come predefinito. */
function promptEditor(box, url, draftKey) {
  let info = null;
  box.innerHTML = `
    <p class="hint">Il formato della risposta è fisso: lo aggiunge il programma dopo le tue indicazioni e prevale su
      qualsiasi richiesta diversa.</p>
    <textarea rows="7" data-pe-text></textarea>
    <div class="row">
      <button class="secondary small" type="button" data-pe-save>Salva come mio predefinito</button>
      <button class="secondary small" type="button" data-pe-reset>Ripristina quello di fabbrica</button>
      <span class="hint" data-pe-state></span></div>`;
  const text = $("[data-pe-text]", box), stateEl = $("[data-pe-state]", box);
  const show = () => {
    if (!info) return;
    stateEl.textContent = text.value.trim() === (info.custom || info.factory).trim()
      ? (info.custom ? "Il tuo predefinito." : "Quelle di fabbrica.") : "Modificate (valgono per i prossimi messaggi).";
  };
  api("GET", url).then(i => { info = i; text.value = drafts.get(draftKey) || i.effective; show(); });
  text.addEventListener("input", () => { drafts.set(draftKey, text.value); show(); });
  $("[data-pe-save]", box).addEventListener("click", e => busy(e.target, async () => {
    info = await api("PUT", url, { text: text.value }); toast("Indicazioni salvate come tuo predefinito."); show();
  }));
  $("[data-pe-reset]", box).addEventListener("click", async e => {
    const ok = await confirmDialog({ title: "Ripristinare le indicazioni di fabbrica?", ok: "Ripristina",
      html: "<p>Il tuo predefinito personale (se c'è) viene cancellato e la casella torna al testo originale.</p>" });
    if (!ok) return;
    await busy(e.target, async () => { info = await api("PUT", url, { text: "" }); text.value = info.factory;
      drafts.clear(draftKey); show(); });
  });
  // le indicazioni vanno al server solo se diverse da quelle in uso (vuoto = quelle salvate)
  return { value: () => (info && text.value.trim() === info.effective.trim() ? "" : text.value) };
}

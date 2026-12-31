"""Assistente di progetto: una conversazione con Gemini per decidere la tabella e i PDF.

Quando si crea un progetto, la schermata principale è una chat: l'utente ragiona con Gemini su
cosa deve rappresentare una riga, quali colonne servono, come indicizzare e quali altri cataloghi
della biblioteca unire. Gemini dà la sua opinione e, quando serve, risponde con:

- una **proposta di tabella** completa (nome, descrizione, riga, colonne, indicazioni);
- dei **consigli sui cataloghi** della biblioteca: *consigliato* o *sconsigliato*, con il motivo;
- qualche **risposta suggerita** per proseguire.

Nulla si applica da solo: proposte e consigli li applica l'utente dall'interfaccia, e la tabella
si può sempre modificare a mano.

Ogni messaggio è **una richiesta a Gemini** con: le indicazioni (modificabili, come per l'analisi),
una cornice fissa con il formato della risposta, la scheda e la guida del catalogo di partenza, le
schede della biblioteca scelte da :func:`select_catalogs`, la tabella attuale, la conversazione e,
in allegato, alcune pagine del PDF (di default le prime pagine delle collezioni *dati*).

**Le schede della biblioteca** (il recupero delle informazioni da mandare con la domanda): finché i
cataloghi analizzati sono pochi si mandano tutti; oltre :data:`MAX_CATALOGS` si scelgono i più
pertinenti alla domanda e alla tabella, con un punteggio sulle parole in comune
(:func:`select_catalogs`, il punto in cui inserire in futuro una ricerca per significato).

La conversazione è salvata per catalogo di partenza in ``data/library/assistant/<id>.json``.

**Dentro un progetto già creato** (:func:`project_ask`) l'assistente serve solo a discutere: riceve
la tabella del progetto, i suoi PDF (pagine da indicizzare, note, guida, avanzamento), l'esito delle
verifiche, alcune pagine di uno dei PDF e le schede degli altri cataloghi della biblioteca, e
risponde con un testo e qualche risposta suggerita. Non propone modifiche da applicare: le
modifiche le fa l'utente nei passi del progetto. La conversazione è in
``<progetto>/assistente.json``.
"""

from __future__ import annotations

import re
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from docanalyzer import verifiche
from docanalyzer.core.documents import Document
from docanalyzer.core.fileio import read_json, utc_now, write_json
from docanalyzer.core.gemini import LLMClient
from docanalyzer.core.library import LibraryCard, LibraryError
from docanalyzer.core.manifest import Manifest
from docanalyzer.core.pdf_tools import page_mapping_text
from docanalyzer.core.projects import AUTO_COLUMNS, Project, ProjectError, clean_columns
from docanalyzer.core.prompts import load_prompt, render_prompt
from docanalyzer.core.render import format_pages, parse_page_ranges
from docanalyzer.guided_project import describe_catalog
from docanalyzer.library_analysis import (
    InvalidAnswerError,
    _describe_errors,
    attachment,
    clean_instructions,
    sample_pages,
)

if TYPE_CHECKING:  # solo per i tipi: app.py non importa questo modulo
    from docanalyzer.app import App

VERDICTS = ("consigliato", "sconsigliato")
DEFAULT_PAGES = 3            # pagine del PDF allegate di default
MAX_PAGES = 10               # pagine allegate al massimo (ogni messaggio le rimanda tutte)
MAX_CATALOGS = 40            # schede della biblioteca inviate al massimo
HISTORY = 20                 # messaggi della conversazione inviati a Gemini (i più recenti)
GUIDE_CHARS = 6000           # guida del catalogo di partenza (caratteri)
OTHER_GUIDE_CHARS = 600      # inizio della guida degli altri cataloghi
MAX_SUGGESTIONS = 3


class AssistantError(LibraryError):
    """Richiesta non valida all'assistente, con messaggio per l'utente."""


# ---------------------------------------------------------------------------------- la tabella
class Table(BaseModel):
    """La tabella così com'è nel modulo (anche incompleta: si sta ancora decidendo)."""

    name: str = ""
    description: str = ""
    row: str = ""
    columns: list[dict] = Field(default_factory=list)
    instructions: str = ""

    @property
    def empty(self) -> bool:
        return not (self.row or self.columns or self.description or self.instructions)


def make_table(body: Any) -> Table:
    """La tabella dai dati del modulo, ripulita; colonne senza nome ignorate."""
    body = body if isinstance(body, dict) else {}
    columns = body.get("columns") if isinstance(body.get("columns"), list) else []
    try:
        cleaned = clean_columns(columns)
    except ProjectError:
        # una bozza può avere doppioni: a Gemini si mostra com'è, senza fermare la conversazione
        cleaned = [{"name": " ".join(str(c.get("name", "")).split()), "description": str(c.get("description", "")),
                    "header": bool(c.get("header")), "key": bool(c.get("key"))}
                   for c in columns if isinstance(c, dict) and str(c.get("name", "")).strip()]
    return Table(name=" ".join(str(body.get("name") or "").split()),
                 description=str(body.get("description") or "").strip(),
                 row=" ".join(str(body.get("row") or "").split()),
                 columns=cleaned, instructions=str(body.get("instructions") or "").strip())


def describe_table(table: Table) -> str:
    if table.empty:
        return "(ancora nessuna tabella: l'utente non l'ha scritta)"
    lines = [f"- Nome del progetto: {table.name or '(senza nome)'}"]
    if table.description:
        lines.append(f"- A cosa serve: {table.description}")
    lines.append(f"- Ogni riga rappresenta: {table.row or '(non ancora deciso)'}")
    if table.columns:
        lines.append("- Colonne:\n" + "\n".join(
            f"  {i}. {c['name']}" + (f": {c['description']}" if c.get("description") else "")
            + (" [intestazione]" if c.get("header") else "") + (" [chiave]" if c.get("key") else "")
            for i, c in enumerate(table.columns, 1)))
    else:
        lines.append("- Colonne: nessuna")
    if table.instructions:
        lines.append(f"- Altre indicazioni: {table.instructions}")
    return "\n".join(lines)


# ---------------------------------------------------------------------------------- conversazione
class Recommendation(BaseModel):
    document: str
    title: str = ""
    verdict: str
    reason: str = ""


class Message(BaseModel):
    role: str                                   # "user" | "assistant"
    text: str
    at: str = Field(default_factory=utc_now)
    table: dict | None = None                   # proposta di tabella (solo assistente)
    catalogs: list[Recommendation] = Field(default_factory=list)
    suggestions: list[str] = Field(default_factory=list)
    problems: list[str] = Field(default_factory=list)   # parti della risposta scartate


class Conversation(BaseModel):
    seed: str = ""                              # creazione: il catalogo di partenza
    doc: str = ""                               # progetto: il PDF di cui si allegano le pagine ("" = il primo)
    pages: list[int] | None = None              # None = pagine di default
    messages: list[Message] = Field(default_factory=list)
    updated_at: str = Field(default_factory=utc_now)


def _path(app: App, seed: Document) -> Path:
    return app.workspace.root / "library" / "assistant" / f"{seed.id}.json"


def load_conversation(app: App, seed: Document) -> Conversation:
    path = _path(app, seed)
    if path.exists():
        return Conversation.model_validate(read_json(path))
    return Conversation(seed=seed.id)


def save_conversation(app: App, conversation: Conversation, seed: Document) -> None:
    conversation.updated_at = utc_now()
    write_json(_path(app, seed), conversation.model_dump())


def reset_conversation(app: App, seed: Document) -> None:
    _path(app, seed).unlink(missing_ok=True)


# ---------------------------------------------------------------------------------- pagine allegate
def default_pages(doc: Document, card: LibraryCard) -> list[int]:
    """Le prime pagine delle collezioni *dati* (poi esempi e legende); se sono meno di
    :data:`DEFAULT_PAGES`, altre pagine distribuite nelle collezioni *dati*; senza collezioni, alcune
    pagine distribuite nel documento."""
    pages: list[int] = []
    data = sorted((c for c in card.collections if c.tag == "dati"), key=lambda c: c.start)
    for tag in ("dati", "esempio", "legenda"):
        for c in sorted((c for c in card.collections if c.tag == tag), key=lambda c: c.start):
            if c.start not in pages:
                pages.append(c.start)
    for fraction in (0.5, 1.0):                          # poi metà e fine di ogni collezione di dati
        for c in data:
            page = c.start + round((c.end - c.start) * fraction)
            if len(pages) < DEFAULT_PAGES and page not in pages:
                pages.append(page)
    if not pages:
        pages = sample_pages(doc.info.page_count, 0, DEFAULT_PAGES + 1)[1:] or [1]
    return sorted(pages[:DEFAULT_PAGES])


def check_pages(doc: Document, pages: Any) -> list[int] | None:
    """Pagine scelte dall'utente (``None`` = quelle di default)."""
    if pages is None:
        return None
    try:
        chosen = sorted({int(p) for p in pages})
    except (TypeError, ValueError) as e:
        raise AssistantError("Pagine allegate non valide.") from e
    if not chosen:
        return []
    if chosen[0] < 1 or chosen[-1] > doc.info.page_count:
        raise AssistantError(f"Pagine allegate fuori dal documento (1-{doc.info.page_count}).")
    if len(chosen) > MAX_PAGES:
        raise AssistantError(f"Al massimo {MAX_PAGES} pagine allegate: ogni messaggio le rimanda tutte a Gemini.")
    return chosen


# ---------------------------------------------------------------------------------- schede della biblioteca
_WORD = re.compile(r"[0-9a-zà-ÿ]{3,}")
_STOP = {"della", "delle", "degli", "dello", "dalla", "dalle", "nella", "nelle", "sono", "come", "anche", "ogni",
         "pagina", "pagine", "catalogo", "cataloghi", "riga", "righe", "colonna", "colonne", "tabella", "per", "con",
         "che", "non", "una", "uno", "gli", "dei", "del", "the", "and", "questo", "questa", "quale", "quali"}


def _words(text: str) -> set[str]:
    return {w for w in _WORD.findall(text.lower()) if w not in _STOP}


def card_text(doc: Document, card: LibraryCard) -> str:
    """Il testo di una scheda su cui si misura la pertinenza."""
    parts = [doc.info.title, card.description, " ".join(card.tags), card.guide[:OTHER_GUIDE_CHARS]]
    parts += [f"{f.name} {f.description}" for f in card.fields]
    parts += [c.comment for c in card.collections]
    return " ".join(parts)


def select_catalogs(app: App, exclude: set[str], query: str,
                    limit: int = MAX_CATALOGS) -> tuple[list[tuple[Document, LibraryCard]], int, int]:
    """Le schede della biblioteca da mandare con la domanda.

    Restituisce ``(scelte, analizzati, non_analizzati)``: tutti i cataloghi analizzati (tranne
    quelli in ``exclude``: il catalogo di partenza o i PDF del progetto) se sono al massimo
    ``limit``, altrimenti i ``limit`` con più parole in comune con ``query`` (domanda, tabella,
    schede di partenza), a parità di punteggio nell'ordine della biblioteca.
    """
    analyzed, excluded = [], 0
    for doc in app.documents.list():
        if doc.id in exclude:
            continue
        card = app.library.card(doc)
        if card.analyzed:
            analyzed.append((doc, card))
        else:
            excluded += 1
    if len(analyzed) <= limit:
        return analyzed, len(analyzed), excluded
    words = _words(query)
    scored = sorted(enumerate(analyzed), key=lambda x: (-len(words & _words(card_text(*x[1]))), x[0]))
    return [item for _, item in scored[:limit]], len(analyzed), excluded


def describe_other(code: str, doc: Document, card: LibraryCard) -> str:
    text = describe_catalog(code, doc, card)
    guide = " ".join(card.guide.split())
    if guide:
        text += f"\n- Inizio della guida: {guide[:OTHER_GUIDE_CHARS]}{'…' if len(guide) > OTHER_GUIDE_CHARS else ''}"
    return text


# ---------------------------------------------------------------------------------- prompt
class Prepared(BaseModel):
    """Ciò che verrebbe inviato, senza chiamare Gemini."""

    prompt: str
    pages: list[int]
    codes: dict[str, str]                       # "C1" -> id del documento
    analyzed: int                               # cataloghi analizzati nella biblioteca (escluso quello di partenza)
    sent: int                                   # schede inviate
    not_analyzed: int


def _history(messages: list[Message]) -> str:
    if not messages:
        return "(è il primo messaggio della conversazione)"
    out = []
    for m in messages[-HISTORY:]:
        if m.role == "user":
            out.append(f"**Utente**: {m.text}")
        else:
            text = f"**Assistente**: {m.text}"
            if m.table:
                text += f"\n(con una proposta di tabella: riga = {m.table.get('row', '')}; colonne: " \
                        + ", ".join(c["name"] for c in m.table.get("columns", [])) + ")"
            if m.catalogs:
                text += "\n(consigli: " + "; ".join(f"{r.title}: {r.verdict}" for r in m.catalogs) + ")"
            out.append(text)
    skipped = len(messages) - HISTORY
    return (f"({skipped} messaggi precedenti omessi)\n\n" if skipped > 0 else "") + "\n\n".join(out)


def prepare(app: App, seed: Document, conversation: Conversation, message: str, table: Table,
            included: list[str], instructions: str) -> Prepared:
    message = " ".join(message.split()) if "\n" not in message else message.strip()
    if not message:
        raise AssistantError("Scrivi un messaggio.")
    seed_card = app.library.card(seed)
    pages = conversation.pages if conversation.pages is not None else default_pages(seed, seed_card)
    query = " ".join([message, describe_table(table), card_text(seed, seed_card)])
    chosen, analyzed, excluded = select_catalogs(app, {seed.id}, query)
    codes, blocks, included_codes = {}, [], []
    for i, (doc, card) in enumerate(chosen, 1):
        code = f"C{i}"
        codes[code] = doc.id
        blocks.append(describe_other(code, doc, card) + ("\n- **Già incluso nel progetto dall'utente**"
                                                         if doc.id in included else ""))
        if doc.id in included:
            included_codes.append(code)
    note = f"{len(chosen)} cataloghi analizzati"
    if len(chosen) < analyzed:
        note = f"i {len(chosen)} più pertinenti alla domanda, su {analyzed} cataloghi analizzati"
    if excluded:
        note += f"; {excluded} non ancora analizzati (non descritti: non puoi valutarli)"
    guide = seed_card.guide.strip()
    prompt = render_prompt(
        load_prompt("assistant_frame"),
        instructions=clean_instructions(instructions) or load_prompt("assistant").strip(),
        seed=describe_catalog("P", seed, seed_card),
        seed_analyzed="" if seed_card.analyzed else "\n\nAttenzione: questo catalogo non è ancora stato analizzato: "
        "la scheda è vuota o incompleta, basati soprattutto sulle pagine allegate.",
        seed_guide=(guide[:GUIDE_CHARS] + ("\n\n(guida troncata)" if len(guide) > GUIDE_CHARS else ""))
        if guide else "(nessuna guida all'indicizzazione per questo catalogo)",
        pages_note=page_mapping_text(pages, seed.info.page_count) if pages
        else "Nessuna pagina allegata: basati sulla scheda.",
        table=describe_table(table),
        auto_columns=", ".join(AUTO_COLUMNS),
        catalogs_note=note,
        catalogs="\n\n".join(blocks) if blocks else "(nessun altro catalogo analizzato nella biblioteca)",
        included=", ".join(included_codes) if included_codes else "nessuno",
        history=_history(conversation.messages),
        message=message,
    ).strip() + "\n"
    return Prepared(prompt=prompt, pages=pages, codes=codes, analyzed=analyzed, sent=len(chosen),
                    not_analyzed=excluded)


def assistant_schema(prepared: Prepared) -> dict[str, Any]:
    codes = list(prepared.codes)
    text = {"type": "string"}
    column = {"type": "object", "properties": {"name": text, "description": text, "header": {"type": "boolean"},
                                               "key": {"type": "boolean"}},
              "required": ["name", "description", "header", "key"]}
    return {
        "type": "object",
        "properties": {
            "reply": text,
            "table_proposed": {"type": "boolean"},
            "table": {"type": "object", "properties": {
                "name": text, "description": text, "row": text, "instructions": text,
                "columns": {"type": "array", "items": column}},
                "required": ["name", "description", "row", "instructions", "columns"]},
            "catalogs": {"type": "array", "items": {"type": "object", "properties": {
                "catalog": {"type": "string", "enum": codes} if codes else text,
                "verdict": {"type": "string", "enum": list(VERDICTS)}, "reason": text},
                "required": ["catalog", "verdict", "reason"]}},
            "suggestions": {"type": "array", "items": text},
        },
        "required": ["reply", "table_proposed", "table", "catalogs", "suggestions"],
    }


# ---------------------------------------------------------------------------------- risposta
class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class _Column(_Strict):
    name: str
    description: str
    header: bool
    key: bool


class _Table(_Strict):
    name: str
    description: str
    row: str
    instructions: str
    columns: list[_Column]


class _Catalog(_Strict):
    catalog: str
    verdict: str
    reason: str


class _Answer(_Strict):
    reply: str
    table_proposed: bool
    table: _Table
    catalogs: list[_Catalog]
    suggestions: list[str]


def validate(raw: Any, prepared: Prepared, app: App) -> Message:
    """Struttura rigorosa (altrimenti :class:`InvalidAnswerError`), poi pulizia del contenuto.

    Non valida se manca o avanza un campo, un tipo è sbagliato o la risposta è vuota. Scartate e
    segnalate (in ``problems``): una tabella proposta senza riga o colonne, o con colonne doppie o
    riservate; consigli su codici sconosciuti, ripetuti o con un verdetto diverso.
    """
    if not isinstance(raw, dict):
        raise InvalidAnswerError([f"atteso un oggetto JSON, ricevuto {type(raw).__name__}"])
    try:
        answer = _Answer.model_validate(raw)
    except ValidationError as e:
        raise InvalidAnswerError(_describe_errors(e)) from e
    reply = answer.reply.strip()
    if not reply:
        raise InvalidAnswerError(["reply: la risposta è vuota"])
    problems: list[str] = []
    table = None
    if answer.table_proposed:
        t = answer.table
        try:
            columns = clean_columns([c.model_dump() for c in t.columns])
        except ProjectError as e:
            columns = []
            problems.append(f"Proposta di tabella scartata: {e}")
        else:
            if not " ".join(t.row.split()) or not columns:
                problems.append("Proposta di tabella scartata: mancano la riga o le colonne.")
        if columns and " ".join(t.row.split()):
            table = {"name": " ".join(t.name.split()), "description": t.description.strip(),
                     "row": " ".join(t.row.split()), "instructions": t.instructions.strip(), "columns": columns}
    catalogs, seen = [], set()
    for c in answer.catalogs:
        doc_id = prepared.codes.get(c.catalog)
        if doc_id is None or c.verdict not in VERDICTS or doc_id in seen:
            problems.append(f"Consiglio scartato sul catalogo '{c.catalog}' (codice sconosciuto, ripetuto "
                            "o verdetto non valido).")
            continue
        seen.add(doc_id)
        catalogs.append(Recommendation(document=doc_id, title=app.documents.get(doc_id).info.title,
                                       verdict=c.verdict, reason=" ".join(c.reason.split())))
    suggestions = []
    for s in answer.suggestions:
        s = " ".join(s.split())
        if s and s not in suggestions:
            suggestions.append(s[:120])
    return Message(role="assistant", text=reply, table=table, catalogs=catalogs,
                   suggestions=suggestions[:MAX_SUGGESTIONS], problems=problems)


# ---------------------------------------------------------------------------------- una domanda
def ask(app: App, client: LLMClient, seed: Document, message: str, table: Table, included: list[str],
        instructions: str, progress: Callable[[str], None] | None = None) -> Conversation:
    """Manda il messaggio a Gemini e salva domanda e risposta nella conversazione.

    Se Gemini fallisce o la risposta non è valida non si salva niente: il messaggio resta da
    rimandare.
    """
    conversation = load_conversation(app, seed)
    prepared = prepare(app, seed, conversation, message, table, included, instructions)
    with tempfile.TemporaryDirectory() as tmp:
        pdf = attachment(seed, prepared.pages, Path(tmp)) if prepared.pages else None
        if progress:
            progress("Gemini sta pensando…")
        raw = client.generate_json(prepared.prompt, assistant_schema(prepared), pdf=pdf)
    answer = validate(raw, prepared, app)
    conversation.messages += [Message(role="user", text=message.strip()), answer]
    save_conversation(app, conversation, seed)
    return conversation


def set_pages(app: App, seed: Document, pages: Any) -> Conversation:
    conversation = load_conversation(app, seed)
    conversation.pages = check_pages(seed, pages)
    save_conversation(app, conversation, seed)
    return conversation


def view(app: App, seed: Document) -> dict[str, Any]:
    """La conversazione per l'interfaccia, con le pagine allegate e i cataloghi disponibili."""
    conversation = load_conversation(app, seed)
    card = app.library.card(seed)
    _, analyzed, excluded = select_catalogs(app, {seed.id}, "")
    return {
        "messages": [m.model_dump() for m in conversation.messages],
        "pages": conversation.pages if conversation.pages is not None else default_pages(seed, card),
        "pages_default": conversation.pages is None,
        "analyzed": analyzed, "not_analyzed": excluded, "max_catalogs": MAX_CATALOGS, "max_pages": MAX_PAGES,
        "seed_analyzed": card.analyzed, "seed_guide": bool(card.guide.strip()),
    }


# ================================================================================== nel progetto
def _project_path(project: Project) -> Path:
    return project.folder / "assistente.json"


def load_project_conversation(project: Project) -> Conversation:
    path = _project_path(project)
    return Conversation.model_validate(read_json(path)) if path.exists() else Conversation()


def save_project_conversation(project: Project, conversation: Conversation) -> None:
    conversation.updated_at = utc_now()
    write_json(_project_path(project), conversation.model_dump())


def reset_project_conversation(project: Project) -> None:
    _project_path(project).unlink(missing_ok=True)


def _indexed_pages(project: Project, doc: Document) -> list[int]:
    settings = project.settings_for(doc.id)
    total = doc.info.page_count
    return (parse_page_ranges(settings.pages, total) if settings.pages else None) or list(range(1, total + 1))


def project_pages(app: App, project: Project, conversation: Conversation) -> tuple[Document | None, list[int]]:
    """Il PDF e le pagine allegate: quelle scelte o, di default, tre pagine distribuite tra quelle da
    indicizzare del primo PDF."""
    docs = app.project_documents(project)
    if not docs:
        return None, []
    doc = next((d for d in docs if d.id == conversation.doc), docs[0])
    if conversation.pages is not None and conversation.doc == doc.id:
        return doc, conversation.pages
    pages = _indexed_pages(project, doc)
    picks = sorted({pages[round(i * (len(pages) - 1) / (DEFAULT_PAGES - 1))] for i in range(DEFAULT_PAGES)}) \
        if len(pages) > DEFAULT_PAGES else pages
    return doc, picks


def set_project_pages(app: App, project: Project, doc_id: str, pages: Any) -> Conversation:
    conversation = load_project_conversation(project)
    if doc_id not in project.info.documents:
        raise AssistantError("Il PDF non fa parte del progetto.")
    conversation.doc = doc_id
    conversation.pages = check_pages(app.documents.get(doc_id), pages)
    save_project_conversation(project, conversation)
    return conversation


def describe_project_docs(app: App, project: Project) -> str:
    """I PDF del progetto: pagine da indicizzare, avanzamento, note, guida (copiata nel progetto)."""
    blocks = []
    for doc in app.project_documents(project):
        settings = project.settings_for(doc.id)
        pages = _indexed_pages(project, doc)
        done = 0
        manifest_path = doc.extraction_dir(project.id) / "manifest.json"
        if manifest_path.exists():
            done = len(set(pages) & Manifest.load_or_create(manifest_path, doc.info.page_count).done_pages())
        lines = [f"### {doc.info.title} ({doc.info.page_count} pagine)",
                 f"- Pagine da indicizzare: {format_pages(pages)} ({len(pages)}); già indicizzate: {done}"]
        card = app.library.card(doc)
        if card.description.strip():
            lines.append(f"- Descrizione nella biblioteca: {card.description.strip()}")
        if settings.notes.strip():
            lines.append(f"- Note per questo PDF: {settings.notes.strip()}")
        guide, limit = " ".join(settings.guide.split()), GUIDE_CHARS // 2
        cut = guide[:limit] + ("…" if len(guide) > limit else "")
        lines.append(f"- Guida all'indicizzazione: {cut or 'nessuna'}")
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks) or "(nessun PDF nel progetto)"


def describe_verifications(app: App, project: Project) -> str:
    if not project.info.has_table:
        return "(la tabella non è completa: niente indicizzazione né verifiche)"
    ov = verifiche.overview(app, project)
    labels = {c["id"]: c["label"] for c in ov["checks"]}
    lines = []
    for d in ov["documents"]:
        if not d["indexed"]:
            lines.append(f"- {d['title']}: non ancora indicizzato")
            continue
        cells = [f"{labels[k]}: " + ({"ok": "nessun problema", "non eseguita": "non eseguita",
                                       "superata": "da rieseguire"}.get(v["state"])
                                      or f"{v.get('problems', 0)} segnalazioni aperte")
                 for k, v in d["checks"].items()]
        lines.append(f"- {d['title']}: " + "; ".join(cells))
    if ov["corrections"]:
        lines.append(f"- Correzioni in uso: {ov['corrections']}")
    return "\n".join(lines) or "(nessun PDF)"


def project_table(project: Project) -> Table:
    info = project.info
    return Table(name=info.name, description=info.description, row=info.row, columns=info.fields,
                 instructions=info.instructions)


def project_prepare(app: App, project: Project, conversation: Conversation, message: str,
                    instructions: str) -> Prepared:
    message = message.strip()
    if not message:
        raise AssistantError("Scrivi un messaggio.")
    doc, pages = project_pages(app, project, conversation)
    table = project_table(project)
    query = " ".join([message, describe_table(table)]
                     + [card_text(d, app.library.card(d)) for d in app.project_documents(project)])
    chosen, analyzed, excluded = select_catalogs(app, set(project.info.documents), query)
    blocks = [describe_other(f"C{i}", d, card) for i, (d, card) in enumerate(chosen, 1)]
    note = f"{len(chosen)} cataloghi analizzati che non fanno parte del progetto"
    if len(chosen) < analyzed:
        note = f"i {len(chosen)} più pertinenti alla domanda, su {analyzed} cataloghi analizzati fuori dal progetto"
    if excluded:
        note += f"; {excluded} non ancora analizzati (non descritti: non puoi valutarli)"
    prompt = render_prompt(
        load_prompt("assistant_project_frame"),
        instructions=clean_instructions(instructions) or load_prompt("assistant_project").strip(),
        name=project.info.name,
        table=describe_table(table),
        auto_columns=", ".join(AUTO_COLUMNS),
        send_mode="più pagine per richiesta" if project.info.send_mode == "insieme" else "una pagina per richiesta",
        documents=describe_project_docs(app, project),
        verifications=describe_verifications(app, project),
        pages_note=f"Le pagine allegate sono di **{doc.info.title}**. "
        + page_mapping_text(pages, doc.info.page_count) if doc and pages else "Nessuna pagina allegata.",
        catalogs_note=note,
        catalogs="\n\n".join(blocks) if blocks else "(nessun altro catalogo analizzato nella biblioteca)",
        history=_history(conversation.messages),
        message=message,
    ).strip() + "\n"
    return Prepared(prompt=prompt, pages=pages, codes={}, analyzed=analyzed, sent=len(chosen),
                    not_analyzed=excluded)


PROJECT_SCHEMA = {"type": "object", "properties": {"reply": {"type": "string"},
                                                   "suggestions": {"type": "array", "items": {"type": "string"}}},
                  "required": ["reply", "suggestions"]}


class _ProjectAnswer(_Strict):
    reply: str
    suggestions: list[str]


def validate_project(raw: Any) -> Message:
    if not isinstance(raw, dict):
        raise InvalidAnswerError([f"atteso un oggetto JSON, ricevuto {type(raw).__name__}"])
    try:
        answer = _ProjectAnswer.model_validate(raw)
    except ValidationError as e:
        raise InvalidAnswerError(_describe_errors(e)) from e
    if not answer.reply.strip():
        raise InvalidAnswerError(["reply: la risposta è vuota"])
    suggestions = []
    for s in answer.suggestions:
        s = " ".join(s.split())
        if s and s not in suggestions:
            suggestions.append(s[:120])
    return Message(role="assistant", text=answer.reply.strip(), suggestions=suggestions[:MAX_SUGGESTIONS])


def project_ask(app: App, client: LLMClient, project: Project, message: str, instructions: str,
                progress: Callable[[str], None] | None = None) -> Conversation:
    """Come :func:`ask`, nel progetto: la risposta è solo testo (nessuna modifica da applicare)."""
    conversation = load_project_conversation(project)
    prepared = project_prepare(app, project, conversation, message, instructions)
    doc, _ = project_pages(app, project, conversation)
    with tempfile.TemporaryDirectory() as tmp:
        pdf = attachment(doc, prepared.pages, Path(tmp)) if doc and prepared.pages else None
        if progress:
            progress("Gemini sta pensando…")
        raw = client.generate_json(prepared.prompt, PROJECT_SCHEMA, pdf=pdf)
    answer = validate_project(raw)
    conversation.messages += [Message(role="user", text=message.strip()), answer]
    save_project_conversation(project, conversation)
    return conversation


def project_view(app: App, project: Project) -> dict[str, Any]:
    conversation = load_project_conversation(project)
    doc, pages = project_pages(app, project, conversation)
    _, analyzed, excluded = select_catalogs(app, set(project.info.documents), "")
    return {
        "messages": [m.model_dump() for m in conversation.messages],
        "doc": doc.id if doc else "", "doc_title": doc.info.title if doc else "",
        "documents": [{"id": d.id, "title": d.info.title} for d in app.project_documents(project)],
        "pages": pages, "pages_default": conversation.pages is None or conversation.doc != (doc.id if doc else ""),
        "analyzed": analyzed, "not_analyzed": excluded, "max_pages": MAX_PAGES,
    }

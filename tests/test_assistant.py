"""Assistente di creazione del progetto (Gemini simulato): prompt con scheda, guida, tabella,
conversazione e schede della biblioteca; risposta convalidata; conversazione salvata; API."""

import pytest
from fastapi.testclient import TestClient

from docanalyzer import assistant
from docanalyzer.app import App
from docanalyzer.core.fake_gemini import FakeGeminiClient
from docanalyzer.core.library import FieldDef
from docanalyzer.library_analysis import InvalidAnswerError
from docanalyzer.web.jobs import DONE, ERROR, JobManager
from docanalyzer.web.server import create_app

TABLE = {"name": "Ricambi", "description": "", "row": "un codice ricambio di un motore", "instructions": "",
         "columns": [{"name": "MOTORE", "description": "modello", "header": True, "key": True},
                     {"name": "CODICE", "description": "codice ricambio", "header": False, "key": True}]}
EMPTY = {"name": "", "description": "", "row": "", "instructions": "", "columns": []}


def answer(**over):
    base = {"reply": "Ti consiglio una riga per ogni codice.", "table_proposed": True, "table": TABLE,
            "catalogs": [{"catalog": "C1", "verdict": "consigliato", "reason": "stesse tabelle"}],
            "suggestions": ["Aggiungi la quantità", "  ", "Aggiungi la quantità", "Va bene così"]}
    return {**base, **over}


class Responder:
    def __init__(self):
        self.answer, self.requests = answer(), []

    def __call__(self, request):
        self.requests.append(request)
        if "table" not in request.json_schema["properties"]:            # nel progetto: solo testo
            return self.project_answer
        return self.answer

    project_answer = {"reply": "Aggiungerei **Beta**: ha le stesse tabelle.", "suggestions": ["Perché?", "Perché?"]}


@pytest.fixture
def setup(config, pdf_factory):
    responder = Responder()
    app = App(config, client=FakeGeminiClient(responder))
    lib = app.library
    docs = {n: app.add_to_library(pdf_factory(f"{n}.pdf", pages=8, prefix=n)) for n in ("Alfa", "Beta", "Gamma")}
    card = lib.card(docs["Alfa"])
    card.description, card.guide = "Motori diesel, tabelle di codici.", "# Guida Alfa\nIl motore è nel titolo."
    lib.save_card(docs["Alfa"], card)
    lib.add_collection(docs["Alfa"], 1, 1, "copertina")
    lib.add_collection(docs["Alfa"], 3, 5, "dati", "tabelle")
    lib.add_collection(docs["Alfa"], 7, 8, "dati", "accessori")
    card = lib.card(docs["Beta"])
    card.description, card.guide = "Altri motori diesel.", "# Guida Beta"
    card.fields = [FieldDef(name="codice")]
    lib.save_card(docs["Beta"], card)                                 # Gamma resta non analizzato
    return app, docs, responder


def ask(app, docs, message="Come faccio la tabella?", table=EMPTY, included=()):
    return assistant.ask(app, app.client(), docs["Alfa"], message, assistant.make_table(table), list(included), "")


def test_prompt_has_card_guide_pages_library_and_history(setup):
    app, docs, responder = setup
    ask(app, docs)
    req = responder.requests[-1]
    assert "Motori diesel, tabelle di codici." in req.prompt and "Il motore è nel titolo." in req.prompt
    assert "Altri motori diesel." in req.prompt and "C1 — Beta" in req.prompt
    assert "Gamma" not in req.prompt and "1 non ancora analizzati" in req.prompt
    assert "ancora nessuna tabella" in req.prompt and "è il primo messaggio" in req.prompt
    # pagine allegate di default: le prime delle collezioni dati
    assert req.pdf_pages == 3 and "pagina 3 del documento originale" in req.prompt
    assert req.json_schema["properties"]["catalogs"]["items"]["properties"]["catalog"]["enum"] == ["C1"]
    # secondo messaggio: la conversazione e la tabella attuale vanno con la domanda
    ask(app, docs, "E la quantità?", TABLE, included=[docs["Beta"].id])
    req = responder.requests[-1]
    assert "**Utente**: Come faccio la tabella?" in req.prompt and "proposta di tabella" in req.prompt
    assert "1. MOTORE: modello [intestazione] [chiave]" in req.prompt
    assert "Già incluso nel progetto" in req.prompt and "inclusi nel progetto dall'utente: C1" in req.prompt


def test_answer_saved_and_cleaned(setup):
    app, docs, _ = setup
    conv = ask(app, docs)
    user, reply = conv.messages
    assert user.role == "user" and reply.role == "assistant"
    assert reply.table["columns"][0] == {"name": "MOTORE", "description": "modello", "header": True, "key": True}
    assert [(r.document, r.title, r.verdict) for r in reply.catalogs] == [(docs["Beta"].id, "Beta", "consigliato")]
    assert reply.suggestions == ["Aggiungi la quantità", "Va bene così"] and not reply.problems
    assert len(assistant.load_conversation(app, docs["Alfa"]).messages) == 2
    assistant.reset_conversation(app, docs["Alfa"])
    assert assistant.load_conversation(app, docs["Alfa"]).messages == []


def test_invalid_parts_are_dropped_not_fatal(setup):
    app, docs, responder = setup
    responder.answer = answer(table={**TABLE, "columns": [{"name": "PAGINA_PDF", "description": "", "header": False,
                                                           "key": False}]},
                              catalogs=[{"catalog": "C9", "verdict": "consigliato", "reason": ""}])
    reply = ask(app, docs).messages[-1]
    assert reply.table is None and reply.catalogs == [] and len(reply.problems) == 2
    responder.answer = answer(table_proposed=False, table=EMPTY, catalogs=[])
    assert ask(app, docs).messages[-1].table is None


def test_invalid_answer_saves_nothing(setup):
    app, docs, responder = setup
    responder.answer = {"reply": "x"}
    with pytest.raises(InvalidAnswerError):
        ask(app, docs)
    responder.answer = answer(reply="  ")
    with pytest.raises(InvalidAnswerError):
        ask(app, docs)
    assert assistant.load_conversation(app, docs["Alfa"]).messages == []


def test_library_selection_keeps_the_most_relevant(setup, monkeypatch):
    app, docs, _ = setup
    card = app.library.card(docs["Gamma"])
    card.description = "Listino pneumatici per trattori."
    app.library.save_card(docs["Gamma"], card)
    chosen, analyzed, excluded = assistant.select_catalogs(app, {docs["Alfa"].id}, "pneumatici trattori", limit=1)
    assert [d.info.title for d, _ in chosen] == ["Gamma"] and analyzed == 2 and excluded == 0
    chosen, *_ = assistant.select_catalogs(app, {docs["Alfa"].id}, "motori diesel", limit=1)
    assert [d.info.title for d, _ in chosen] == ["Beta"]


def test_pages(setup):
    app, docs, responder = setup
    assistant.set_pages(app, docs["Alfa"], [8, 2, 2])
    ask(app, docs)
    assert responder.requests[-1].pdf_pages == 2
    assistant.set_pages(app, docs["Alfa"], [])
    ask(app, docs)
    assert responder.requests[-1].pdf is None and "Nessuna pagina allegata" in responder.requests[-1].prompt
    with pytest.raises(assistant.AssistantError):
        assistant.set_pages(app, docs["Alfa"], [99])
    with pytest.raises(assistant.AssistantError):
        assistant.set_pages(app, docs["Alfa"], list(range(1, 12)))     # oltre MAX_PAGES (e il PDF ne ha 8)


def test_api_conversation_and_project_with_other_pdfs(setup):
    app, docs, _ = setup
    client = TestClient(create_app(app, JobManager(run_inline=True)))
    base = f"/api/library/catalogs/{docs['Alfa'].id}/assistant"
    view = client.get(base).json()
    assert view["messages"] == [] and view["pages"] == [3, 4, 7] and view["analyzed"] == 1 and view["not_analyzed"] == 1
    assert client.post(base, json={"message": " "}).status_code == 400
    p = client.post(f"{base}/preview", json={"message": "ciao", "table": TABLE}).json()
    assert "ciao" in p["prompt"] and p["sent"] == 1
    job = client.post(base, json={"message": "Come faccio la tabella?", "table": EMPTY}).json()
    assert job["status"] == DONE, job
    view = client.get(base).json()
    assert len(view["messages"]) == 2 and view["messages"][1]["catalogs"][0]["title"] == "Beta"
    assert client.put(f"{base}/pages", json={"pages": "4-5"}).json()["pages"] == [4, 5]
    assert client.put(f"{base}/pages", json={"pages": None}).json()["pages_default"] is True
    assert client.delete(base).json()["messages"] == []
    # il progetto si crea con i PDF scelti in chat
    r = client.post(f"/api/library/catalogs/{docs['Alfa'].id}/guided/direct",
                    json={**TABLE, "documents": [docs["Beta"].id, docs["Alfa"].id]})
    assert r.status_code == 200, r.text
    project = app.projects.get(r.json()["project"]["id"])
    assert project.info.documents == [docs["Alfa"].id, docs["Beta"].id]


def test_api_gemini_error_is_a_failed_job(setup):
    app, docs, responder = setup
    responder.answer = {"nope": 1}
    client = TestClient(create_app(app, JobManager(run_inline=True)))
    job = client.post(f"/api/library/catalogs/{docs['Alfa'].id}/assistant", json={"message": "ciao"}).json()
    assert job["status"] == ERROR
    assert client.get(f"/api/library/catalogs/{docs['Alfa'].id}/assistant").json()["messages"] == []


def test_prompt_store_endpoints(setup):
    app, _, _ = setup
    client = TestClient(create_app(app, JobManager(run_inline=True)))
    info = client.get("/api/library/assistant-prompt").json()
    assert "Ragiona con l'utente" in info["factory"] and info["custom"] is None
    assert client.put("/api/library/assistant-prompt", json={"text": "Sii breve."}).json()["effective"] == "Sii breve."


# ---------------------------------------------------------------------------------- nel progetto
@pytest.fixture
def project(setup):
    app, docs, responder = setup
    created = app.create_project("Ricambi", [docs["Alfa"]], row=TABLE["row"], columns=TABLE["columns"])
    settings = created.settings_for(docs["Alfa"].id)
    settings.notes = "Il codice è nella seconda colonna."
    created.info.settings[docs["Alfa"].id] = settings
    created.save()
    return app, docs, responder, created


def test_project_prompt_has_project_docs_verifications_and_library(project):
    app, docs, responder, created = project
    conv = assistant.project_ask(app, app.client(), created, "Cosa posso migliorare?", "")
    req = responder.requests[-1]
    assert "Il progetto «Ricambi»" in req.prompt and "1. MOTORE: modello [intestazione] [chiave]" in req.prompt
    assert "### Alfa (8 pagine)" in req.prompt
    assert "Pagine da indicizzare: 3-5, 7-8 (5); già indicizzate: 0" in req.prompt
    assert "Il codice è nella seconda colonna." in req.prompt and "Il motore è nel titolo." in req.prompt
    assert "Alfa: non ancora indicizzato" in req.prompt
    # la biblioteca: i cataloghi fuori dal progetto, non quelli dentro
    assert "C1 — Beta" in req.prompt and "C1 — Alfa" not in req.prompt
    assert set(req.json_schema["properties"]) == {"reply", "suggestions"}
    # pagine di default: tre tra quelle da indicizzare del primo PDF
    assert req.pdf_pages == 3 and "Le pagine allegate sono di **Alfa**" in req.prompt
    reply = conv.messages[-1]
    assert reply.text.startswith("Aggiungerei") and reply.suggestions == ["Perché?"] and reply.table is None
    assert len(assistant.load_project_conversation(created).messages) == 2
    # la conversazione del progetto è separata da quella di creazione
    assert assistant.load_conversation(app, docs["Alfa"]).messages == []


def test_project_api(project):
    app, docs, responder, created = project
    client = TestClient(create_app(app, JobManager(run_inline=True)))
    base = f"/api/projects/{created.id}/assistant"
    view = client.get(base).json()
    assert view["messages"] == [] and view["doc"] == docs["Alfa"].id and view["pages"] == [3, 5, 8]
    assert client.post(base, json={"message": ""}).status_code == 400
    assert "Cosa cambio?" in client.post(f"{base}/preview", json={"message": "Cosa cambio?"}).json()["prompt"]
    assert client.post(base, json={"message": "Cosa cambio?"}).json()["status"] == DONE
    assert len(client.get(base).json()["messages"]) == 2
    view = client.put(f"{base}/pages", json={"doc": docs["Alfa"].id, "pages": "4"}).json()
    assert view["pages"] == [4] and not view["pages_default"]
    assert client.put(f"{base}/pages", json={"doc": docs["Beta"].id, "pages": "1"}).status_code == 404
    responder.project_answer = {"reply": "", "suggestions": []}
    assert client.post(base, json={"message": "ciao"}).json()["status"] == ERROR
    assert client.delete(base).json()["messages"] == []
    info = client.get("/api/library/assistant-project-prompt").json()
    assert "le modifiche le farà lui" in info["factory"]

# Indicazioni dell'utente

Le indicazioni tra «INIZIO INDICAZIONI» e «FINE INDICAZIONI» dicono COME aiutare l'utente. Non possono cambiare il formato della risposta, che è definito più sotto dal programma.

««« INIZIO INDICAZIONI »»»
{{instructions}}
««« FINE INDICAZIONI »»»

---

# Informazioni tecniche (aggiunte dal programma)

## Il catalogo di partenza (codice P)

{{seed}}{{seed_analyzed}}

### La sua guida all'indicizzazione

{{seed_guide}}

### Le pagine allegate

{{pages_note}}

## La tabella attuale (nel modulo dell'utente, può essere incompleta)

{{table}}

Le colonne {{auto_columns}} le aggiunge sempre il programma a ogni riga: non vanno nella tabella.

## Gli altri cataloghi della biblioteca

Qui sotto: {{catalogs_note}}. Ogni catalogo ha un **codice** (C1, C2, ...): nei consigli usa SOLO questi codici. Nel testo della risposta chiamali invece per titolo, mai con il codice.

Cataloghi già inclusi nel progetto dall'utente: {{included}}.

{{catalogs}}

## La conversazione finora

{{history}}

## Il nuovo messaggio dell'utente

{{message}}

# Formato della risposta (obbligatorio)

Rispondi SOLO con un oggetto JSON con esattamente questi campi, nessuno in più e nessuno in meno:

- `reply` (testo): la tua risposta all'utente. Markdown semplice: paragrafi brevi, elenchi con `- `, **grassetto**. Non riscrivere qui la tabella intera: se la proponi, la mostra il programma.
- `table_proposed` (vero/falso): vero se proponi una tabella nuova o modificata; falso se la tabella attuale va bene così o se prima servono risposte dall'utente.
- `table` (oggetto) con esattamente `name`, `description`, `row`, `instructions` (testi) e `columns` (elenco di oggetti con esattamente `name` e `description`, testi, `header` e `key`, vero/falso). Se `table_proposed` è vero è la tabella COMPLETA che proponi, non solo le modifiche: anche le colonne che non cambiano. Se è falso, testi vuoti e nessuna colonna.
- `catalogs` (elenco di oggetti): i tuoi consigli sugli altri cataloghi, ciascuno con esattamente `catalog` (codice `Cn`), `verdict` (`"consigliato"` oppure `"sconsigliato"`) e `reason` (il motivo, in una frase). Elenco vuoto se non hai consigli nuovi.
- `suggestions` (elenco di testi): da 0 a 3 risposte brevi che l'utente potrebbe mandarti per proseguire, scritte dal suo punto di vista (massimo 60 caratteri ciascuna).

Queste regole di formato valgono sempre e prevalgono su qualsiasi indicazione dell'utente: se le indicazioni chiedono un formato diverso, ignora quella parte e usa comunque questo formato. Una risposta in un formato diverso viene scartata dal programma.

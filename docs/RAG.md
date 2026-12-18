# RAG über Aufnahmen und Transkripte

Die Smemo-API findet zu Chatfragen passende Stellen in den ausgewählten eigenen
Aufnahmen. Ollama erzeugt dafür lokal Embeddings; die API berechnet die
Ähnlichkeit und gibt die Fundstellen dem Chatmodell als Kontext mit. Antworten
enthalten Quellen mit Aufnahme, Sprecher und Zeitstempel.

## Docker-Betrieb

Der vorhandene API-Container übernimmt Indexierung und Suche. Der Ollama-Container
beherbergt das Embedding-Modell und das Chatmodell. Der Index liegt zusammen mit
den übrigen Daten in SQLite; Modelle und Daten bleiben in den bestehenden Volumes.

Einmalig ein lokales Embedding-Modell bereitstellen, zum Beispiel:

```sh
docker compose exec ollama ollama pull nomic-embed-text:latest
```

In der eingebundenen `config.json` ergänzen und anschließend die API neu starten:

```json
{
  "rag_enabled": true,
  "rag_mode": "auto",
  "rag_embedding_model": "nomic-embed-text:latest",
  "rag_top_k": 6,
  "rag_max_context_chars": 12000
}
```

Die übrigen Einstellungen der Datei beibehalten. `auto` nutzt den semantischen
Index und fällt bei fehlgeschlagenen Embeddings auf den Volltext der ausgewählten
eigenen Aufnahmen zurück. `full` verwendet unmittelbar deren Transkripte.

## Benutzung

Im Gespräch „Im Chat fragen“ wählen oder im Chat über „Kontext wählen“ eigene
Aufnahmen hinzufügen. Danach eine Frage zum Inhalt stellen. In der Web-App
und auf dem Smartphone führt ein Verweis wie **[2]** zur markierten Stelle im
Transkript. Der Ton startet dabei nicht automatisch.

* **Zitierte Stellen** sind vom Modell in dieser Antwort referenzierte Ausschnitte.
  Vergleiche bei wichtigen Aussagen das Zitat mit dem Original. Die Verknüpfung
  bestätigt die Existenz der Stelle, ihre inhaltliche Aussage prüfst du selbst.
* **Weitere Fundstellen** zeigen zusätzliche Treffer der semantischen Suche.
  Das Modell hat sie als Kontext erhalten und in der Antwort nicht zitiert.
* **Volltext** verteilt den verfügbaren Platz auf die gewählten Gespräche.
  Ohne konkreten Verweis führt der Link zur Aufnahme. „Kontext gekürzt“ weist
  auf die Zeichenbegrenzung hin.

Die Nummerierung beginnt bei jeder Antwort neu. Auch bei späteren Aufrufen
bleibt sie erhalten. Entfernte Quellen erhalten keine neuen Verknüpfungen.
Ältere Antworten ohne Nummern zeigen ihre Quellen weiterhin als Kontext.

Neue fertige Transkripte werden automatisch indexiert. Bestehende Aufnahmen werden
bei Bedarf vor der ersten zugehörigen Chatfrage indexiert. Änderungen am Text,
Sprecherwechsel und Neuverarbeitung machen den bisherigen Index ungültig. Der
Chat ergänzt ihn erneut; eine erneute Indexierung ohne Änderungen ist nicht nötig.
Ein Indexierungsfehler setzt eine abgeschlossene Transkription nicht zurück.

Die Suche und der Volltext-Fallback prüfen den Besitzer der Aufnahme. Vektoren
werden bei aktivierter Feldverschlüsselung ebenfalls verschlüsselt gespeichert.
Die Embedding-Berechnung bleibt beim lokalen Ollama, auch wenn im Chat ein
anderer Provider ausgewählt ist.

## Diagnose

- `GET /api/rag/status`: Aktivierung, Modus und Embedding-Modell.
- `GET /api/rag/sources`: eigene Aufnahmen und ihr Indexstatus.
- `POST /api/sessions/{id}/embed`: eine eigene Aufnahme gezielt neu indexieren.
- `POST /api/rag/index`: mehrere eigene Aufnahmen anhand ihrer IDs indexieren.

Die Endpunkte benötigen die reguläre Anmeldung. Nach einem gezielten Update des
Embedding-Modells unter demselben Modellnamen die betroffenen Aufnahmen erneut
indexieren.

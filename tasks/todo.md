# Bug: Buchung trotz fuer Warteliste reserviertem Credit (19.11.2026)
Auf Prod (`8c8eab7`).
- [x] Tests (rot) `course/test_booking_waitlist_conflict.py` (18 Tests)
- [x] `booking.book(..., release=)`: Konflikt, wenn Credits - Wartelisten
      anderer kommender Kurse < 1 -> WAITLIST_CONFLICT + Eintraege; release
      wird nur bei erfolgreicher Buchung aufgehoben (atomar, gesperrt).
      `active_waitlists` nach booking.py verschoben (eine Regel fuer
      Buchen und Eintragen).
- [x] Dialog `partials/booking_conflict.html`: Ja (entfernen + buchen, pro
      Warteliste ein Button) / Credits kaufen / Abbrechen
- [x] Mein Konto `?tab=credits` oeffnet Credits-Tab mit Kaufbereich offen
- [x] 174 Tests gruen, Browser geprueft (Dialog, Abbrechen, Ja, Kaufen)
- Prod-Befund: 2 Kundinnen haben die Luecke schon genutzt (Dunja: 2
  Wartelisten/1 Credit, Rautzi: 1 Warteliste/0 Credits). Nichts geaendert;
  beim Nachruecken greift die bestehende Meldung "keine Credits".
- [x] Deploy `8c8eab7` (Backup `yoga_pre_bookfix_20261119_0945.sql.gz`, keine Migration), 174 Tests im Prod-Container gruen, gepusht

# Deploy-Schema & uv (13.11.2026, PLAN – noch nicht umgesetzt)

Ziel: Kein Code-Mount mehr (Image = deployter Stand), pip → uv mit
pyproject.toml + uv.lock. Vorlage: MamiFit (`~/mamifit`), dort läuft das
Muster bereits produktiv.

## Ist-Analyse
| # | Befund | Risiko |
|---|--------|--------|
| 1 | `volumes: .:/app` – jeder Edit/`git checkout` im Repo ist sofort live | hoch |
| 2 | CMD führt bei JEDEM Start `makemigrations` aus → Prod erzeugt eigene, nicht versionierte Migrationen | hoch |
| 3 | `runserver` (Dev-Server) in Prod, kein gunicorn | hoch |
| 4 | Port `8020:8020` auf dem Host publiziert → App an Traefik vorbei erreichbar | mittel |
| 5 | Keine `.dockerignore` → `COPY . .` backt `.env` (Stripe Live, OIDC, SMTP), Logs mit Dritt-Mails, `db.sqlite3`, `.git` ins Image | hoch (wird ohne Mount relevant) |
| 6 | `settings.py` liest `.env` aus BASE_DIR (`read_env`) – funktioniert heute nur dank Mount | Blocker |
| 7 | Audit-Logs (`purge_inactive_users`, `sync_phones_from_workbench`, `announce_waitlist`) schreiben nach `/app/*.log` → ohne Mount nach jedem Deploy weg | Blocker (Traceability!) |
| 8 | `collectstatic` zur Laufzeit; `staticfiles/` trotz .gitignore mit 142 Dateien versioniert | niedrig |
| 9 | Python 3.8 (EOL 10/2024), Basis-Image ohne Security-Updates; Django 4.2 (EOL 04/2026) | mittel |
| 10 | `requirements.txt` teils ungepinnt (`stripe>=7.0` → Prod hat 14.4.1, `mozilla-django-oidc>=4.0`), keine Transitiv-Pins | mittel |
| 11 | Kein Healthcheck, kein Deploy-Skript, Tests laufen nicht vor dem Deploy | mittel |
| 12 | Kein Yoga-Cronjob ausser DB-Backup (`~/yoga_backup/backup_script.sh`) | – |

Ausserhalb Scope, aber notiert: `backup_script.sh` enthält das MySQL-Root-Passwort im Klartext.

## Plan

### Phase 1 – uv / pyproject
- [ ] `pyproject.toml` (`package = false`), Untergrenzen = heute in Prod laufende Versionen (`pip freeze` aus yoga-app), Obergrenzen auf Major (`stripe>=14.4,<15`, `django>=4.2,<5` …)
- [ ] `gunicorn` als Dependency; Dev-Gruppe (`coverage`, `ruff`) optional
- [ ] `uv lock` → `uv.lock` committen; `requirements.txt` löschen
- [ ] Python-Version gemäss Entscheid (siehe Rückfragen)

### Phase 2 – Image
- [ ] `.dockerignore`: `.env*`, `*.log`, `db.sqlite3`, `.git`, `venv/`, `.venv`, `staticfiles/`, `tasks/`, `*.bak*`, `*.md`, `stripe_products.csv`
- [ ] Dockerfile Multi-Stage (wie MamiFit): Builder mit `uv sync --frozen --no-dev` → `/opt/venv`; Runtime ohne build-essential, nur `libmariadb3`/`default-mysql-client`-Libs + Locale de_DE
- [ ] `collectstatic` im Build; `git rm -r --cached staticfiles/`
- [ ] Non-root-User mit fester UID; `/app` read-only für den App-User
- [ ] `entrypoint.sh`: `migrate --check` (bricht ab statt makemigrations/migrate) → `exec gunicorn`
- [ ] `gunicorn.conf.py` (bind 0.0.0.0:8020, 3 Worker, forwarded_allow_ips, Access-Log auf stdout)
- [ ] `/healthz/` View + Docker-`HEALTHCHECK`

### Phase 3 – Settings & Laufzeit-Daten
- [ ] `read_env` nur noch, wenn `.env` existiert (lokal/Tests); in Prod via `env_file: .env` in Compose
- [ ] `LOG_DIR = env('LOG_DIR', default=BASE_DIR)`; die 3 Commands nutzen `settings.LOG_DIR`
- [ ] Bestehende `*.log` nach `./logs/` verschieben (Bind-Mount `./logs:/app/logs`, nur dieses Verzeichnis beschreibbar)

### Phase 4 – Compose
- [ ] Mount `.:/app` entfernen, `env_file`, `./logs:/app/logs`, `healthcheck`
- [ ] `ports: 8020:8020` entfernen (Traefik spricht über `daniel_default`)
- [ ] `version: "3"` entfernen; Image-Tag `yoga-app:latest` (+ `:previous` für Rollback)
- [ ] yoga-db: Healthcheck + `depends_on: condition: service_healthy`

### Phase 5 – deploy.sh (Kopie MamiFit, angepasst)
- [ ] pull `--ff-only` (nur main) → tag `:previous` → build → Tests im Image (`yoga.settings_test`) → DB-Backup (bestehendes Skript) → stop → `migrate` → up → Healthcheck → Smoke-Test `https://kurse.mileja.ch/healthz/`
- [ ] `--rollback` und `--no-pull`
- [ ] Test-Branches: Code auschecken ändert Prod nicht mehr; Test auf Prod nur noch bewusst via `./deploy.sh --no-pull`

### Phase 6 – Verifikation & Cutover
- [ ] Lokal: `docker compose build`, Tests im Image grün
- [ ] Image-Inhalt prüfen: keine `.env`, keine Logs, kein `.git` (`docker run --rm … ls -la /app`)
- [ ] `pip freeze` alt vs. `uv pip freeze` neu diffen (gleiche Versionen, ausser bewusst geändert)
- [ ] `migrate --check` gegen Prod-DB vorab (muss sauber sein, sonst erst klären, ob Prod-only-Migrationen existieren)
- [ ] Cutover via `./deploy.sh` (kurze Downtime ~30 s), danach Login (OIDC + Passwort), Kursbuchung, Stripe-Checkout (Testkauf/Webhook), Admin, Static-Files prüfen
- [ ] Rollback-Probe: `./deploy.sh --rollback` einmal durchspielen
- [ ] Commit je Phase; CLAUDE.md/README-Abschnitt „Deploy“

## Rückfragen (vor Umsetzung)
1. Python: bei 3.8 bleiben oder gleich auf 3.12?
2. gunicorn statt runserver im selben Change?
3. Django 4.2 → 5.2 LTS: separater Change?

---

# Warteliste (13.11.2026, auf Prod)

Ziel: Ausgebuchte Kurse sind nicht gesperrt; Kundinnen tragen sich auf die
Warteliste ein. Wird ein Platz frei (Abmeldung, Storno, Umbuchung, Admin
erhoeht Plaetze), bekommen alle Wartenden EINE zweisprachige Mail (DE+EN).
First come, first serve ueber eine Zwischenseite.

## Entscheide (Rueckfragen 1-6)
1. Mail-Link -> Zwischenseite (GET) mit Button "Platz jetzt sichern" (POST,
   Schutz vor Mail-Scannern) -> gruen (gebucht, 1 Credit) / rot (zu spaet,
   bleibt auf Warteliste).
2. Eintragen nur mit >= 1 Credit. Fehlt der Credit beim Nachruecken: rote
   Meldung "keine Credits" + Kauf-Link, bleibt auf der Warteliste.
3. Kein Login: persoenlicher signierter Link (wie "Erhalt bestaetigen").
4. Ausloesen bis Kursbeginn. Nach Beginn zeigt der Link "Kurs hat begonnen".
5. Kursabsage: kurze Info-Mail (DE+EN) an Wartende, Eintraege bleiben.
6. Keine Team-Mails; Warteliste mit Status im Kurs-Admin sichtbar.

## Design
- **Modell** `WaitlistEntry` (Migration course.0014, rein additiv):
  course, user, created_at, status (waiting / booked / left /
  course_cancelled), notified_count, last_notified_at, booked_at.
  unique (course, user).
- **Service** `course/waitlist.py` (Muster wie cancellation.py):
  - `join(user, course)`: nur wenn ausgebucht, nicht abgesagt, nicht
    begonnen, nicht schon gebucht, Credits >= 1.
  - `leave(user, course)`.
  - `notify_seat_freed(course)`: Mail an alle `waiting` (nach Commit,
    Mailfehler einzeln geloggt). Nur wenn nicht abgesagt/nicht begonnen.
  - `claim(entry)`: atomar, `select_for_update` auf Kurs + Credits ->
    Ergebnis SUCCESS / TOO_LATE / NO_CREDITS / ALREADY_BOOKED /
    COURSE_CANCELLED / COURSE_STARTED.
  - `notify_course_cancelled(course)`: aus `cancel_course()` aufgerufen.
- **Ausloeser zentral**: pre_save/post_save auf `Courses` erkennt
  "capacity gestiegen" und ruft `notify_seat_freed` per
  `transaction.on_commit`. Deckt damit alle Pfade ab: Abmeldung,
  Admin-Storno (mit/ohne Credit), Umbuchen (alter Kurs), Admin-Formular.
  Mehrfach pro Kurs = jede Erhoehung feuert erneut. Kursabsage feuert nicht
  (is_cancelled).
- **Normale Buchung** (`create_booking`) bekommt dieselbe Sperre; wer
  bucht, wird von der Warteliste genommen (status booked).
- **Frontend Kurskarte**: ausgebucht -> Button "Auf Warteliste" bzw.
  "Auf der Warteliste ✓ · austragen"; Anzeige "N auf der Warteliste"
  (ohne Namen), auch bei freien Plaetzen, solange N > 0.
- **Mail** `waitlist_seat_freed.{txt,html}`: Kurs, Datum, Uhrzeit, Button
  "Jetzt einschreiben / Book now", Hinweis first come, first serve. DE oben,
  EN unten, eine Mail.
- **Zwischen-/Ergebnisseite** `/kurse/warteliste/<token>/` (DE+EN), gruener
  Haken bzw. rotes X.
- **Admin**: Inline "Warteliste" auf der Kursseite (Kundin, Telefon,
  eingetragen, benachrichtigt x-mal, Status); Spalte "Warteliste" in der
  Kursliste.

## Mitbehobene Fehler (noetig, sonst feuert die Warteliste falsch/nie)
- `cancel_booking`: `min(capacity + 1, 7)` entfernen (Kurse > 7 Plaetze).
- `cancel_booking`: fehlendes `f` im Text nach Ablauf der Abmeldefrist.
- Admin-Inline: geloeschte Buchung gibt den Platz nicht zurueck ->
  `CourseAdmin.save_formset` zaehlt capacity hoch.
- `create_booking`: Race Condition beim letzten Platz (select_for_update).

## Aufgaben
- [x] Tests schreiben (rot, 64 Tests in `course/test_waitlist.py`, Worktree `../yoga-waitlist`, Branch `feature/warteliste`): Modell/Service, Ausloeser je Pfad, Claim inkl.
      Wettlauf, Views, Mail-Inhalt DE+EN, Kursabsage, Admin, Bugfixes
- [x] Modell + Migration
- [x] Service waitlist.py
- [x] Ausloeser (Signal) + Bugfixes
- [x] Views/URLs/Templates (Karte, Zwischenseite, Mails)
- [x] Admin-Inline + Spalte
- [x] Alle Tests gruen (125), Wettlauf auf MySQL 8 geprueft (8 gleichzeitige
      Klicks, 1 Platz: 1 Buchung, 7x too_late, 1 Credit), UI per Playwright
      geprueft (Mail, Zwischenseite gruen/rot, Admin)
- [x] UI/UX-Ueberarbeitung /kurse/ (Sub-Agent, Feedback Daniel 13.11.):
      Filter-Chips, nur "Buchen" gefuellt, Plaetze als Text, Kontrast.
      Dabei gefunden + behoben: Sortierung nach Datum fehlte (annotate).
- [x] Command `announce_waitlist` + Tests (Text freigegeben inkl. Bitte ums
      Abmelden auch nach 24h; eine Kopie an hebammen@ nach dem Versand)
- [x] Testmail an Daniel (daniel.horn@ik.me), Probelauf: 52 Empfaengerinnen
- [x] Deploy: Backup `yoga_pre_waitlist_20261113_1331.sql.gz`, Stop,
      ff-Merge `130a8d6` auf main (nicht gepusht), Start, Migration 0014 OK,
      /kurse/ 200, ungueltiger Link 404, 134 Tests im Prod-Container gruen
- [x] Gepusht; Ankuendigung versendet: 52 SENT, 0 Fehler, Kopie an
      hebammen@ (Log `waitlist_announcement.log`)
- [x] News-Eintrag pk=6 "Neu: Warteliste fuer ausgebuchte Kurse" (nur DE)

# Warteliste-Status "ausgetragen" beim Admin (13.11.2026, geprueft)
- Kein Bug: Zugriffslog zeigt Austragen 22.11. um 13:50:52 aus der
  Admin-Session, direkt nach zwei abgelehnten Eintragungen fuer den 25.11.
  (Credit-Regel). Status in DB und Admin korrekt.
- Regressionstest `course/test_waitlist_status.py` (4 Tests, gruen) auf
  lokalem Branch `test/warteliste-status` (`git log test/warteliste-status`),
  nicht gemergt, nicht gepusht.
- Nicht umgesetzt (Daniel: passt so): Rueckfrage beim Austragen,
  Ablehnungsmeldung mit Kursnamen.

# Folgepunkte (13.11.2026, auf Prod, `2efeb8e`)
- [x] Filter bleibt nach Buchen/Abmelden/Warteliste erhalten (#active-filter
      + hx-include, Server wendet ?filter= an)
- [x] Abmelden mit Rueckfrage (hx-confirm), Text je nach 24h-Regel
- [x] 24h-Frist in Schweizer Zeit (booking.course_start /
      cancellation_refundable, auch fuer waitlist.has_started)
- [x] News: Absaetze/Zeilenumbrueche (|linebreaks)
- [x] Warteliste: pro aktiver Warteliste 1 Credit reserviert
      (Credits - aktive Wartelisten kommender Kurse >= 1), Credits-Zeile
      gesperrt. Prod-Check: niemand verletzt die Regel (1 Eintrag).
- [x] 156 Tests gruen, Browser geprueft (Filter, Rueckfrage, News, keine JS-Fehler)
- [x] Deploy: Backup `yoga_pre_followups_20261113_1348.sql.gz`, Stop,
      ff-Merge, Start (keine Migration), /kurse/ 200, Filterfeld da, News mit
      Absaetzen, 156 Tests im Prod-Container gruen, gepusht
- [ ] Ankuendigung: Command `announce_waitlist` (--dry-run, --test-to,
      --send), Empfaenger = aktive User mit E-Mail, die je MamiFit gebucht
      haben (Booking + CancellationNotice; heute 52+). Text (DE+EN) vorher
      zur Freigabe, Testmail an Daniel, Versand mit Log-Datei.

# Docker-Log yoga-app kaputt (NUL-Bytes), Log-Rotation (10.11.2026, offen)
- Befund: `docker logs --since ...` bricht ab mit `invalid character '\x00'`.
  Ursache: unsauberer Host-Absturz am 05.10.2026 ~07:12 (kein Shutdown in
  `last -x`, md0 "not clean"). Loch im Log 02.10. 20:25 bis 05.10. 10:04.
  Ohne max-size wird die Datei nie rotiert, der Schaden bleibt fuer immer.
- [x] `logging: json-file, max-size 10m, max-file 5` fuer yoga-app in
      docker-compose.yml (nicht committet, nicht deployed)
- [ ] Freigabe Daniel, dann `docker compose up -d --no-deps yoga-app`
      (Recreate, ca. 10-20 s Ausfall; altes Log wird mit dem Container geloescht)
- [ ] Danach pruefen: LogConfig in `docker inspect`, `docker logs --since` geht
- Weitere betroffene Container (nur gemeldet): supportelle-web,
  subs-watch-web-1, smuensterli-web, daniel-traefik-1, abendroutine,
  ent_jellyseerr, netdata, authentik-worker, duckdns

# Absage: Zusammenfassung an Team + "Erhalt bestätigen" (26.10.2026, auf Prod)
- [x] Zusammenfassung jeder Absage an hebammen@mileja.ch (wer abgesagt hat,
      Teilnehmerinnen mit E-Mail, Natel, Credits, Mailstatus). Grund: per SMTP
      versendete Mails landen in keinem Gesendet-Ordner. (`116c363`)
- [x] Absage-Mail: "Bitte bestätige kurz, dass Du die Nachricht erhalten
      hast." plus Reply-To hebammen@mileja.ch
- [x] Button "Erhalt bestätigen": `CancellationNotice` (Migration
      course.0013), signierter Link (60 Tage) auf eine Seite, bestätigt wird
      per POST (gegen Mail-Scanner), idempotent. Danach Mail an hebammen@,
      Admin-Liste mit Status ✔/offen. (`3fc8f8f`)
- [x] 55 Tests grün, UI geprüft (Handy und Admin), Backup
      `yoga_pre_confirm_20261026_2022.sql.gz`, gepusht.
- Hinweis: Die Absage vom 27.10. (pk=428, Nina Jakober) lief noch ohne Button
  und ohne Notice-Einträge.

# Telefon-Spalte in der Buchungsliste (Kursdetailseite)
- [x] `BookingInline`: Spalte "Telefon" (tel:-Link + WhatsApp-Link), Profil
      wird mitgeladen. 2 neue Tests, 44 grün, UI per Screenshot geprüft.
- [x] Auf Prod gemergt (`542e2a1`, ohne Migration). Check: Kurs vom 27.10.
      hat 4 Buchungen, davon 1 mit Nummer. Die anderen 3 waren seit dem
      Deploy nicht eingeloggt und werden beim nächsten Besuch aufgefordert.

# Kurs absagen (Admin-Button)

Ziel: Auf der Kurs-Detailseite im django-admin gibt es einen roten Button
"Kurs absagen". Ein Klick setzt den Kurs auf abgesagt (im Frontend grau,
nicht buchbar), storniert alle Buchungen und schreibt jeder Kundin ihren
Credit wieder gut. Beim Hover zeigt der Button genau, was passiert.

## Design-Entscheide
- **Modell**: `Courses.is_cancelled` (Bool, default False) plus
  `cancelled_at` (DateTime, null). Rein additive Migration.
- **Admin-Button** auf der Change-Seite (eigenes `change_form.html`), als
  POST mit CSRF auf `admin/course/courses/<pk>/absagen/`.
  - Hover-Tooltip mit der genauen Wirkung: Kurs wird abgesagt und
    nicht mehr buchbar, N Buchungen werden storniert, je +1 Credit für die
    namentlich aufgeführten Kundinnen.
  - Vor dem Ausführen ein Bestätigungsdialog, weil die Aktion nicht
    automatisch rückgängig zu machen ist.
  - Bei einem schon abgesagten Kurs erscheint statt des Buttons ein
    Hinweis "Abgesagt am …".
- **Logik** atomar (eine Transaktion, Credits mit `select_for_update`):
  pro Buchung +1 Credit und die Buchung löschen, freie Plätze wieder
  hochzählen, dann `is_cancelled`/`cancelled_at` setzen.
  Gutschrift immer, unabhängig von der 24h-Abmeldefrist, denn wir sagen ab.
  - Nachvollziehbarkeit: Admin-Historie (LogEntry) mit allen betroffenen
    Kundinnen und Credits vorher/nachher.
- **Frontend**: Kurskarte grau mit Badge "Abgesagt", ohne Buchen-Button.
  `create_booking` verweigert serverseitig.
- **Kursliste im Admin**: Spalte und Filter "Abgesagt".
- **Teilnehmerliste-Mail** (`send_course_reminder`) überspringt abgesagte
  Kurse.

## Aufgaben
- [x] Modell + Migration
- [x] Service `cancel_course()` + Tests (Credits, Buchungen, Idempotenz, LogEntry)
- [x] Admin-URL, View, Template-Button mit Tooltip und Bestätigung + Tests
- [x] Frontend-Karte grau, Buchung blockiert + Tests
- [x] Reminder überspringt abgesagte Kurse
- [x] Tests grün, Deploy (Backup, Stop, Merge, Start), Prüfung auf Prod


## Review (26.10.2026, auf Prod)
- Commit `3b584ab` auf `main` (ff-merge), noch nicht gepusht.
- 42 Tests grün: Gutschrift, Stornos, Rollback bei Fehler, Mailfehler
  macht die Absage nicht rückgängig, keine doppelte Absage, nur per POST
  und nur Staff, Frontend grau, Buchung serverseitig blockiert,
  Teilnehmerliste-Mail überspringt abgesagte Kurse.
- UI per Playwright geprüft: Tooltip, Bestätigungsdialog, Zustand nach der
  Absage, graue Kurskarte. Gefunden und behoben: Die Admin-CSS für
  `.object-tools li` zerschoss die Tooltip-Liste. Ausserdem war
  `course_card.html` toter Code, die Karten kommen aus `course_list.html`.
- Backup: `~/yoga_backup/yoga_pre_cancel_20261026_0841.sql.gz`.
  Migration `course.0012` auf Prod angewendet.
- Prod-Check (lesend, zurückgerollt): Button und Tooltip mit 4 Kundinnen
  beim Kurs vom 27.10.

---- Vorheriges ----
# Natelnummer von Usern erfassen

Kontext: Bei kurzfristigen Absagen (Yoga, Pilates, MamiFit; z. B. wenn die
Kursleiterin krank ist) erreichen wir Teilnehmerinnen nur per E-Mail. Neu soll
von jedem User eine Natelnummer gespeichert sein.
Ausgangslage: 341 User (338 aktiv, 7 Staff), Django-Standard-`User`
(kein Custom User Model), Credits hängen bereits als OneToOne am User.

## Design-Entscheide
- **Modell**: neues `users.Profile` (OneToOne zu User, `phone` CharField,
  blank). Wie bei `Credits` per post_save-Signal angelegt; eine Migration legt
  Profile für alle bestehenden User an (rein additiv, nichts wird gelöscht).
  Ein Custom User Model nachträglich einzuführen wäre ein riskanter Umbau.
- **Format**: einheitlich normalisiert auf E.164 (`+41791234567`).
  `079 123 45 67`, `0041 79…`, `+41 (0)79…` werden akzeptiert. Ohne neue
  Library, ein kleiner Normalizer plus Validator in `users/phone.py`.
- **Registrierung**: Pflichtfeld `phone` im `CustomUserCreationForm` und im
  Template (nach E-Mail), wird mit dem User zusammen gespeichert.
- **Workbench-Abgleich**: Management-Command `sync_phones_from_workbench`
  in der Yoga-App. Ruft den bestehenden Workbench-Endpunkt
  `GET /api/customers/profile/?email=` auf (intern `http://miwb-prod:8001`,
  X-API-KEY), dadurch sind an der Workbench keine Code-Änderungen nötig.
  Der Command überschreibt nur leere Nummern. Standard ist ein Dry-Run,
  geschrieben wird erst mit `--apply`. Jede Änderung landet im Audit-Log
  `phone_sync.log`. Ungültige Workbench-Nummern werden übersprungen und
  geloggt.
  -> Braucht einen **neuen Workbench-API-Key** (Workbench -> API-Keys)
     als `WORKBENCH_OUTBOUND_API_KEY` in der Yoga-`.env`.
- **Pflicht-Erfassung**: Middleware `RequirePhoneMiddleware`. Fehlt bei einem
  eingeloggten User die Nummer, wird jeder Request auf
  `/users/telefonnummer/?next=…` umgeleitet. Das gilt direkt nach dem Login
  und in laufenden Sessions. Bei HTMX-Requests geschieht das über den
  `HX-Redirect`-Header. Die Seite hat keinen Schliessen- oder Zurück-Weg,
  nur Speichern (oder Logout).
  Ausgenommen: die Seite selbst, Logout, `/admin/`, `/oidc/`, `/api/`,
  Stripe-Webhook, Static. Staff-User (OIDC-Admins, Mitarbeiterinnen) werden
  nicht blockiert.
- **Mein Konto**: Nummer anzeigen und ändern (sonst kann man sie nie
  korrigieren).
- **Admin**: Profil inline beim User und Spalte `phone` in der User-Liste.

## Aufgaben
- [x] Branch `feature/user-phone` in separatem Worktree (Prod-Verzeichnis
      ist live gemountet!)
- [x] `users/phone.py` Normalizer/Validator + Tests
- [x] `Profile`-Modell, Signal, Migration (Schema + Profile für Bestand)
- [x] Registrierung: Feld, Speichern, Template + Tests
- [x] Middleware + Telefonnummer-View/Template + Tests (inkl. HTMX, Staff,
      Ausnahmen)
- [x] Mein Konto: Nummer anzeigen und ändern
- [x] Admin-Inline
- [x] `sync_phones_from_workbench` (Dry-Run/--apply/Log) + Tests mit
      gemocktem HTTP
- [x] Volle Testsuite grün (SQLite)
- [x] Deploy: DB-Backup -> merge -> Container neu starten -> migrate prüfen
- [x] Workbench-API-Key anlegen, Dry-Run auf Prod, Ergebnis prüfen
- [x] `--apply` am 26.10.2026: 210 Nummern übernommen, 122 aktive Kundinnen erfassen sie selbst über das Formular
- [x] Verifikation auf Prod (Registrierung, Login ohne Nummer -> Formular)
## Review (26.10.2026, auf Prod)
- Commits `8c0f933` + Normalizer-Fix auf `main` (ff-merge aus
  `feature/user-phone`), noch nicht nach origin gepusht.
- 31 Tests grün (SQLite). `makemigrations --check` sauber, Migration und
  Rollback mit Bestandsusern getestet.
- DB-Backup: `~/yoga_backup/yoga_pre_phone_20261026_0758.sql.gz`,
  `.env`-Backup: `~/yoga/yoga_env.bak-2026-10-26`.
- Migration 0012 auf Prod: 341 User, 341 Profile.
- Workbench: ApiKey `yoga-phone-sync` (pk=8, User admin) angelegt, Klartext
  nur in der Yoga-`.env` (`WORKBENCH_OUTBOUND_API_KEY`).
- Dry-Run Sync (338 aktive User ohne Nummer): would-update=210,
  not-in-workbench=100, workbench-without-phone=27, invalid=1
  (pk=189, Adresse im Telefonfeld der Workbench).
  Der Normalizer wurde nach dem ersten Dry-Run ergänzt: Natel ohne führende
  0 (Excel) und `+410…`.
- E2E auf Prod (Transaktion zurückgerollt): Login -> Redirect aufs
  Formular, HTMX -> HX-Redirect, Speichern -> zurück zu Mein Konto, danach
  keine Blockade mehr.
- Bekannte Grenze: Die Workbench liefert pro E-Mail nur die aktive bzw.
  jüngste Akte. Hat nur eine ältere archivierte Akte eine Nummer, wird sie
  nicht gefunden. Diese User erfassen ihre Nummer über das Formular.

---- Altes Review ----
# Registrierungs-Bot-Welle: Härtung, Cleanup, Email-Fix

Kontext: Seit 30.05.2026 registrieren Bots Accounts mit Zufalls-Daten
(Username + Vorname + Nachname = je 10 zufällige Kleinbuchstaben) und echten
Dritt-E-Mail-Adressen. Bestätigungsmails an diese Dritten bouncen auf
admin@mileja.ch. Risiko: Backscatter/Reputation/Blacklist + DB-Müll.

## Aufgaben

- [ ] 1+2. Bot-Schutz im `CustomUserCreationForm`
  - [ ] Honeypot-Feld `website` (CSS-versteckt) -> befüllt = Reject
  - [ ] Signierte Zeit-Falle `form_ts` -> Submit < 3s = Reject
  - [ ] Template `register.html`: Honeypot + ts rendern
- [ ] 3. Cleanup inaktiver Fake-Accounts
  - [ ] Management-Command `purge_inactive_users` (Dry-Run default, --apply)
  - [ ] Audit-Log jeder Löschung (Migration-Logging-Grundsatz)
  - [ ] Dry-Run auf Prod prüfen, dann --apply
- [ ] 4. Aktivierungs-Email
  - [ ] Neues HTML-Template (Inline-Styles, Table-Layout, keine Scripts/CDN)
  - [ ] Plaintext-Fallback MIT Aktivierungslink
  - [ ] `https` statt `http`
- [ ] Container neu bauen & starten, Verifikation

## Review (umgesetzt am 02.06.2026, auf Prod)

- [x] 1+2. Bot-Schutz in `users/forms.py` (`CustomUserCreationForm`):
  Honeypot-Feld `website` + signierte Zeit-Falle `form_ts` (Submit <3s = Bot,
  Token 24h gueltig). Greift in `clean()` VOR `user.save()`/`send_mail` ->
  keine DB-Eintraege und keine Bounce-Mails mehr. Bewusst KEIN Google
  reCAPTCHA (DSG/CH, kein Drittanbieter-Tracking). `register.html` rendert
  Honeypot (CSS-versteckt) + Zeitstempel + non_field_errors.
  Verifiziert: Honeypot-POST und Instant-POST -> "konnte nicht verarbeitet",
  kein User angelegt.
- [x] 3. `users/management/commands/purge_inactive_users.py` (Dry-Run default,
  `--apply`, Audit-Log `inactive_user_purge.log`). Kriterium: inaktiv UND
  (Bot-Signatur ODER Aktivierungsfenster >3 Tage abgelaufen). Auf Prod
  ausgefuehrt: 89 inaktive Fake-Accounts geloescht (83 Bot, 8 abgelaufen),
  0 legitime offene Registrierungen, 269 aktive unberuehrt. Wiederverwendbar
  fuer kuenftige Wellen.
- [x] 4. `activation_email.html` neu (Inline-Styles, Table-Layout, Markenfarben,
  KEINE Scripts/CDN) + neuer Plaintext-Fallback `activation_email.txt` MIT
  Aktivierungslink. `views.py`: `https`-Link, beide Templates gerendert.
- [x] Container `docker compose up -d --build yoga-app` -> neu gebaut & gestartet,
  System-Check ok, Register-Seite HTTP 200.

### Bewertung Sicherheit (Punkt 1)
Keine klassische Luecke (inaktive Accounts koennen sich nicht einloggen,
Token-Generierung sicher, E-Mail-Eindeutigkeit erzwungen). ABER: das Formular
war ein offener Missbrauchsvektor (unauth. POST -> Mailversand an beliebige
Drittadresse, kein Rate-Limit/Bot-Schutz) -> Backscatter-/Reputations-/
Blacklist-Risiko fuer mileja.ch. Genau das ist jetzt geschlossen.

### Offen / optional
- `inactive_user_purge.log` ggf. in `.gitignore` aufnehmen (Audit-Artefakt).
- Gleiches Email-Modernisierungs-Muster koennte auf `password_reset_email.html`
  angewendet werden (nicht Teil dieses Auftrags).

## Review: Abmeldungen protokollieren + Admin-Transparenz (06.12.2026, auf Prod, Commit b8b973e)

- [x] 1. Modell `BookingCancellation` (Migration 0015). Protokolliert werden Selbst-Abmeldungen (rechtzeitig/kurzfristig), Kursabsagen, Admin-Stornos mit/ohne Rückerstattung und Löschungen in der Inline.
- [x] 2. Admin: Bereich «Abmeldungen» auf der Kursseite, Spalte und Filter «Kurzfristige Abmeldungen» in der Kursliste, eigene Übersicht «Abmeldungen» (nur lesen), Hinweis im «Kurs absagen»-Kasten, Zusammenfassungs-Mail.
- [x] 3. Regel per Test abgesichert: Wer sich kurzfristig abgemeldet hat, bekommt bei der Kursabsage keinen Credit (`test_cancellation_log.py`).
- [x] 4. Buchen/Abmelden/Warteliste nur per POST mit CSRF-Token (hx-headers in base.html); Abmeldung atomar mit Sperre; Umbuchen überbucht nicht mehr.
- Tests: 186/186 grün. Smoke-Test auf Prod: Admin-Seiten 200, GET auf cancel-booking → 405.
- Historische Abmeldungen vor dem 06.12.2026 sind nicht rekonstruierbar (Buchungen wurden gelöscht).

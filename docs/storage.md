# storage.py – Datenspeicherung auf der SD-Karte

`pico/storage.py` hält die dauerhafte Kopie aller Records des Pico 2 W auf der
microSD-Karte, eine Zeile pro Record im Format JSON Lines. Fällt die Karte aus,
puffert das Modul die Zeilen begrenzt im internen Flash des Pico (und nur wenn
der Flash versagt, im RAM) und schreibt sie in der ursprünglichen Reihenfolge
nach, sobald die Karte wieder eingehängt ist. Der Flash-Puffer übersteht auch
einen Neustart.

Stand: Datenspec v0.3.0 (Schema v2), Firmware-Branch `main` mit Flash-Puffer
(Phase B des At-least-once-Uplinks).

## Inhalt

- [Aufgabe und Abgrenzung](#aufgabe-und-abgrenzung)
- [Schnellstart](#schnellstart)
- [Zustandsmodell](#zustandsmodell)
- [Öffentliche Schnittstelle](#öffentliche-schnittstelle)
- [Schreibweg eines Records](#schreibweg-eines-records)
- [Fehlerberichte über on_error](#fehlerberichte-über-on_error)
- [Flash-Puffer](#flash-puffer)
- [RAM-Puffer](#ram-puffer)
- [Dateiebene](#dateiebene)
- [Flush-Policy und Zeitbasis](#flush-policy-und-zeitbasis)
- [Kartenlog lesen: position und read_lines](#kartenlog-lesen-position-und-read_lines)
- [Statuswerte für tele und info](#statuswerte-für-tele-und-info)
- [Konfiguration](#konfiguration)
- [Tests](#tests)
- [Offene Punkte](#offene-punkte)

## Aufgabe und Abgrenzung

Storage **bekommt fertige Records und schreibt sie**. Es erzeugt selbst keinen
Record und keinen Header.

| Gehört zu storage.py | Gehört nicht zu storage.py |
|---|---|
| Records serialisieren und als Zeile auf die Karte schreiben | Header bauen (`v`, `k`, `dev`, `fw`, `boot`, `run`, `seq`, `up`, `ts`) |
| Flash- und RAM-Puffer bei Kartenausfall, Nachschreiben nach dem Mount | MQTT-Versand (Storage liefert aber die Zeile dafür) |
| Kartenlog vorwärts lesen (`position`, `read_lines`) | Nachsenden verpasster Records (Phase C, eigenes Modul) |
| Rotation der Logdateien, Reparatur einer abgeschnittenen letzten Zeile | NTP, Runs, `cmd`/`ack` |
| Flush-Policy | `err`-Records bauen (Storage meldet nur die Fehlerdaten, siehe [on_error](#fehlerberichte-über-on_error)) |
| Werte für `tele.sd`, `tele.buf` und `info.sd` | Zusammensetzen der `tele`- und `info`-Records |

Der Grund für diese Trennung: Storage kennt weder `dev` noch `boot` noch `seq`.
Würde es Records bauen, bräuchte es den ganzen Zustand des Record-Builders. So
bleibt es unabhängig und auf dem Host testbar.

## Schnellstart

```python
from storage import Storage

def on_error(module, reason, code, state):
    # Baut den err-Record mit Header und gibt ihn zurück an Storage und MQTT.
    record = records.build("err", {
        "module": module, "reason": reason, "code": code, "state": state,
    })
    line = storage.write_record(record, flush=True)
    if line is not None:
        mqtt.publish_line("err", line)

storage = Storage(on_error=on_error)
storage.mount()                       # einmal beim Boot

# pro Zyklus
storage.uplink_status = mqtt.connected
line = storage.write_record(data_record)
if line is not None:
    mqtt.publish_line("data", line)   # dieselben Bytes wie auf der Karte

if storage.state_name == "DEGRADED":
    storage.mount()                   # Karte zurückholen
```

`records.build` und `mqtt.publish_line` gibt es noch nicht. Sie stehen im
Firmware-Projekt (Phase 1 und 2) und sind hier nur zur Veranschaulichung
eingesetzt.

## Zustandsmodell

Storage kennt drei Zustände. Ihre Namen sind genau die Enum-Werte der Datenspec
für `tele.sd.state` und `err.state` und kommen aus `datenspec_const.py`
(`STATE_DISCONNECTED`, `STATE_CONNECTED`, `STATE_DEGRADED`).

```mermaid
stateDiagram-v2
    [*] --> DISCONNECTED
    DISCONNECTED --> CONNECTED: mount() erfolgreich
    DISCONNECTED --> DEGRADED: mount() schlägt fehl
    CONNECTED --> DEGRADED: Fehler bei write, flush, rotate, drain oder statvfs
    DEGRADED --> CONNECTED: mount() erfolgreich
    DEGRADED --> DEGRADED: mount() schlägt erneut fehl
    CONNECTED --> DISCONNECTED: unmount()
    DEGRADED --> DISCONNECTED: unmount()
```

| Zustand | Bedeutung | Wohin gehen Records? |
|---|---|---|
| `DISCONNECTED` | Nicht eingehängt, z. B. vor dem ersten `mount()` oder nach `unmount()` | Flash-Puffer, bei Flash-Fehler RAM-Puffer |
| `CONNECTED` | Karte eingehängt, Logdatei offen | Direkt auf die Karte |
| `DEGRADED` | Die Karte ist ausgefallen und wurde freigegeben | Flash-Puffer (bei Flash-Fehler RAM), bis ein `mount()` gelingt |

Intern sind die Zustände kleine Ganzzahlen (`DISCONNECTED = 0`, `CONNECTED = 1`,
`DEGRADED = 2`) für billige Vergleiche. Nach außen geht nur `state_name`, also
der String. In einem Record landet nie die Zahl.

`_degrade()` ist die einzige Stelle, die in `DEGRADED` wechselt. Sie schließt
die Logdatei und gibt die Karte bei **jedem** Aufruf frei, nicht nur beim
Übergang. Sonst bliebe nach einem `mount()` aus `DEGRADED`, das die Karte zwar
einhängt, die Datei aber nicht öffnen kann, die Karte im VFS eingehängt, und
jedes weitere `vfs.mount` schlüge bis zum Neustart mit `EPERM` fehl.

**Keine öffentliche Methode wirft bei einem Kartenfehler.** Jeder Fehler führt
zu `DEGRADED`, wird über `on_error` gemeldet und vom nächsten `mount()` erneut
versucht.

## Öffentliche Schnittstelle

### Konstruktor

```python
Storage(
    driver=sd_driver,
    mount_point=SD_MOUNT_POINT,
    on_Event=True,
    buffer_cap=LOG_BUFFER_RECORDS,
    buffer_bytes=LOG_BUFFER_BYTES,
    on_error=print_error,
    flash_bytes=LOG_FLASH_BUFFER_BYTES,
)
```

| Parameter | Bedeutung |
|---|---|
| `driver` | Kartenschicht mit `mount(mount_point)` und `unmount(mount_point)`. Standard ist `sd_driver`, die Tests geben einen Fake. |
| `mount_point` | Einhängepunkt des Dateisystems, Standard `/sd` |
| `on_Event` | Ungenutzt, nur noch vorhanden, damit bestehende Aufrufe nicht brechen |
| `buffer_cap` | Obergrenze des RAM-Puffers in Records; das ist `tele.buf.cap` |
| `buffer_bytes` | Obergrenze des RAM-Puffers in Bytes; die Grenze, die den Heap tatsächlich schützt |
| `on_error` | Empfänger für Fehler, siehe [unten](#fehlerberichte-über-on_error). Standard `print_error` gibt nur auf der Konsole aus. |
| `flash_bytes` | Obergrenze des Flash-Puffers in Bytes, beide Hälften zusammen. `0` schaltet den Flash-Puffer ab, dann bleibt nur der RAM-Puffer. |

Der Konstruktor berührt weder die Karte noch den Flash. Die Flash-Hälften werden
erst beim ersten Gebrauch gelesen (erster gepufferter Record oder erster
`mount()`).

### Methoden

| Methode | Rückgabe | Zweck |
|---|---|---|
| `write_record(record, flush=False)` | `str` oder `None` | Einziger Weg, einen Record zu speichern. Gibt die gespeicherte Zeile zurück, `None` wenn der Record nicht serialisierbar war. |
| `mount()` | `bool` | Karte einhängen, Logdatei öffnen, Flash- und RAM-Puffer nachschreiben. `True`, wenn danach `CONNECTED`. Mehrfach aufrufbar. |
| `unmount()` | `bool` | Datei schließen und Karte freigeben. Läuft auch bei Fehlern bis zum Ende durch. `True` nur, wenn alles fehlerfrei war und der Treiber tatsächlich etwas aushängen konnte; aus `DEGRADED` ist die Karte schon freigegeben, dann kommt `False`. |
| `remount()` | `bool` | `unmount()` und dann `mount()`. Für die Erholung, nicht als regelmäßiges Auffrischen (jeder Mount erzeugt neue SPI- und Pin-Objekte). |
| `capacity()` | `(total, free)` oder `None` | Größe und freier Platz in Bytes, nur bei `CONNECTED` |
| `tele_sd()` | `dict` | Gruppe `tele.sd` |
| `tele_buf()` | `dict` | Gruppe `tele.buf` |
| `info_sd()` | `dict` oder `None` | Gruppe `info.sd` |
| `read_lines(pos, max_lines)` | `(lines, next_pos)` | Bis zu `max_lines` gültige Zeilen des Kartenlogs ab `pos`, siehe [unten](#kartenlog-lesen-position-und-read_lines) |

Außerdem funktioniert Storage als Kontextmanager: `with Storage(...) as s:`
hängt beim Eintritt ein und beim Verlassen aus. Ein fehlgeschlagener Mount
betritt den Block trotzdem, dann in `DEGRADED`.

### Eigenschaften

| Eigenschaft | Typ | Bedeutung |
|---|---|---|
| `state` | `int` | Interner Zustand |
| `state_name` | `str` | Zustand als Datenspec-Wert, z. B. `"CONNECTED"` |
| `buffer_fill` | `int` | Records im RAM-Puffer, nie größer als `buffer_cap` |
| `buffer_cap` | `int` | Kapazität des RAM-Puffers in Records |
| `flash_buffer_bytes` | `int` | Bytes im Flash-Puffer, beide Hälften. Nur für Konsole und Tests, geht in keinen Record. |
| `dropped` | `int` | Seit dem Boot aus dem vollen RAM- oder Flash-Puffer verworfene Zeilen |
| `position` | `(file_no, offset)` oder `None` | Wo die nächste Zeile im Kartenlog beginnen wird; `None`, wenn nicht `CONNECTED` |
| `errors_suppressed` | `int` | Fehler, die nicht gemeldet wurden, weil sie innerhalb von `on_error` auftraten |
| `uplink_status` | `bool` (Attribut) | Erreichen Records den Broker? Wählt die Flush-Policy. Setzt die Hauptschleife einmal pro Zyklus. |

## Schreibweg eines Records

```mermaid
flowchart TD
    A["write_record(record, flush)"] --> B{"json.dumps<br/>erfolgreich?"}
    B -- nein --> C["on_error: serialise, 22<br/>Rückgabe None"]
    B -- ja --> D{"Zustand<br/>CONNECTED?"}
    D -- nein --> P["Zeile in den Flash-Puffer<br/>(bei Flash-Fehler RAM)"]
    D -- ja --> E["Zeile schreiben"]
    E --> F{"flush=True?"}
    F -- ja --> G["sofort flushen"]
    F -- nein --> H["flushen, wenn die Policy es verlangt"]
    G --> R["rotieren, falls Datei voll"]
    H --> R
    E -. OSError .-> X["_degrade()"]
    G -. OSError .-> X
    H -. OSError .-> X
    R -. OSError .-> X
    X --> P
    P --> Z["Rückgabe: die Zeile"]
    R --> Z
```

Wichtige Eigenschaften dieses Wegs:

- **Einmal serialisieren, vor dem ersten Byte.** `json.dumps` läuft, bevor
  irgendetwas die Datei berührt. Ein Wert, den JSON nicht kodieren kann,
  hinterlässt deshalb nie eine halbe Zeile auf der Karte.
- **Die Rückgabe ist die Zeile für MQTT.** Wer die zurückgegebene Zeile
  publiziert, schickt genau dieselben Bytes, die auf der Karte stehen. Das ist
  der Grund, warum `write_record` die Zeile und kein `bool` zurückgibt. Ob die
  Zeile die Karte erreicht hat, steht in `state_name`.
- **Kompakte Ausgabe.** Beim Import prüft das Modul einmal, ob `json.dumps` den
  Parameter `separators` kennt (MicroPython ab 1.20). Wenn ja, schreibt es
  `{"a":1,"b":2}` wie die Beispiele der Datenspec, sonst die Standardform mit
  Leerzeichen.
- **Der Record wird nicht verändert.** Storage liest das dict nur.
- **Binär, einmal kodiert.** Die Logdatei ist binär geöffnet (`"ab"`). Jede
  Zeile wird genau einmal nach UTF-8 kodiert; die gezählten Bytes sind die
  geschriebenen, und `position` gibt sie als Byte-Offset heraus. Das zählt,
  weil MicroPythons `json.dumps` Nicht-ASCII-Zeichen (etwa in einer SSID)
  nicht maskiert, Zeichen und Bytes also auseinanderfallen können.
- **Zeile und Umbruch in zwei Aufrufen** in denselben FatFs-Sektorpuffer,
  statt einer zusätzlichen Kopie mit angehängtem `\n`. Ein Stromausfall
  dazwischen hinterlässt höchstens eine vollständige Zeile ohne Umbruch; die
  Reparatur beim nächsten Mount schließt sie wie jede unvollständige Zeile.
- **`flush=True` für Records, deren Verlust die Auswertung beschädigt**: `run`
  (Start und Ende), `info` und `err`. Ohne `run`-Ende markiert die Pipeline den
  Run als abgebrochen. Ist Storage nicht `CONNECTED`, wird auch ein solcher
  Record nur gepuffert. Im Flash ist er dann allerdings sofort festgeschrieben,
  weil jede Flash-Zeile die Datei schließt.

**NaN und Unendlich:** `json.dumps` wirft dabei keinen Fehler, MicroPython
schreibt `nan` bzw. `inf` als nacktes Token, und das ist kein gültiges JSON. Der
Record-Builder muss solche Werte vorher durch `None` ersetzen. Storage fängt nur
`TypeError` und `ValueError` ab.

## Fehlerberichte über on_error

Storage meldet jeden Fehler als Aufruf

```python
on_error(module, reason, code, state)
```

mit `module = "storage"`, einem lesbaren `reason`, einem ganzzahligen `code`
(meist eine errno) und dem Zustand als Datenspec-String. Hat eine Ausnahme
keine errno, ist `code` gleich -1: Der vendorte `sdcard`-Treiber wirft etwa
`OSError("no SD card")` mit einem Text als einzigem Argument, und `err.code`
muss nach der Datenspec eine Ganzzahl sein. Der Empfänger baut
daraus den vollständigen `err`-Record mit Header und gibt ihn über
`write_record(record, flush=True)` zurück an Storage und an den Uplink.

### Zusagen an den Empfänger

1. **Gleiche Fehler nur einmal pro Serie.** Scheitert die Karte bei jedem
   Schreibversuch auf dieselbe Weise, entsteht ein `err`-Record, nicht einer pro
   Record. Ein erfolgreiches `mount()` oder ein `unmount()` beginnt eine neue
   Serie; wiederholt fehlschlagende Mounts werden also nur einmal gemeldet.
2. **Storage ist beim Aufruf in einem konsistenten Zustand.** Der Empfänger darf
   aus dem Callback heraus `write_record` aufrufen. Deshalb sammelt `unmount()`
   seine Fehler und meldet sie erst, nachdem die Karte freigegeben ist, und
   `_drain_buffers()` prüft nach seiner Überlaufmeldung erneut den Zustand.
3. **Kein err über einen err.** Tritt beim Schreiben des `err`-Records selbst
   ein Fehler auf, wird dieser nicht erneut gemeldet, sondern in
   `errors_suppressed` gezählt. Der `err`-Record geht dabei nicht verloren, er
   landet im Puffer.
4. **Eine Exception des Empfängers wird ausgegeben und verschluckt.** Ein Fehler
   in der Fehlermeldung darf das Logging, über das er berichtet, nicht stoppen.

Ohne eigenen Empfänger (`print_error`) erscheinen Fehler nur auf der Konsole
und **nicht** auf der Karte.

### Mögliche Fehlermeldungen

| `reason` | `code` | Wann |
|---|---|---|
| `mounting` | errno | `driver.mount()` scheitert, z. B. keine Karte |
| `path_assigning` | errno | Logverzeichnis anlegen oder auflisten scheitert |
| `read_tail` | errno | Letztes Byte der Logdatei nicht lesbar |
| `open_file` | errno | Logdatei lässt sich nicht öffnen |
| `repair_tail` | errno | Zeilenumbruch für die Reparatur lässt sich nicht schreiben |
| `write` | errno | Schreiben einer Zeile scheitert |
| `flush` | errno | Flush scheitert |
| `rotate` | errno | Flush, Schließen oder Öffnen bei der Rotation scheitert |
| `drain` | errno | Nachschreiben des Puffers scheitert |
| `statvfs` | errno | Kartengröße nicht abfragbar (in `capacity()`) |
| `read_lines` | errno | `read_lines()` stellt fest, dass die Karte fehlt (`EBUSY`, `ENODEV`) |
| `read_lines_skipped` | errno | Der zweite Handle in `read_lines()` kann gerade nicht lesen (jede andere errno, auch `EIO`); die Karte bleibt `CONNECTED` |
| `unmount_flush` | errno | Flush beim Aushängen scheitert |
| `unmount_close` | errno | Schließen beim Aushängen scheitert |
| `serialise` | 22 (`EINVAL`) | Record nicht serialisierbar, er wurde verworfen |
| `buffer_overflow: N lines dropped` | 12 (`ENOMEM`) | Beim Nachschreiben: N Zeilen gingen im vollen RAM- oder Flash-Puffer verloren |
| `repaired unfinished last line` | 0 | Beim Mount: die letzte Zeile war unvollständig und wurde abgeschlossen |
| `flash_load` | errno | Flash-Hälften lassen sich nicht lesen; Zeilen gehen in den RAM |
| `flash_write` | errno | Anhängen an eine Flash-Hälfte scheitert, z. B. `ENOSPC`; die Zeile geht in den RAM |
| `flash_switch` | errno | Löschen der älteren Hälfte beim Wechsel scheitert; die Zeile geht in den RAM |
| `flash_read` | errno | Beim Nachschreiben lässt sich eine Hälfte nicht lesen; sie bleibt im Flash für den nächsten Mount |
| `flash_clear` | errno | Löschen der Hälften nach dem Nachschreiben scheitert; der nächste Mount schreibt sie erneut |
| `repaired unfinished flash line` | 0 | Beim ersten Lesen des Flash: eine Hälfte endete mitten in einer Zeile und wurde abgeschlossen |

Die Meldungen von `mounting` bis `read_lines` gehen mit einem Wechsel nach
`DEGRADED` einher, `read_lines_skipped` nicht. Nach `unmount_flush` und `unmount_close` ist der Zustand
`DISCONNECTED`, denn das Aushängen läuft trotz Fehler bis zum Ende. Die übrigen
ändern den Zustand nicht: Ein Flash-Fehler betrifft nie die Karte.

## Flash-Puffer

Solange die Karte nicht `CONNECTED` ist, gehen alle Zeilen (Daten, Telemetrie
und Fehler, in Eingangsreihenfolge) in ein Log im internen Flash des Pico
(LittleFS). Anders als der RAM überlebt es einen Neustart: Eine fehlende Karte
**und** ein Reset kosten so keine Daten mehr, solange der Puffer reicht.
Während die Karte da ist, wird der Flash nicht beschrieben.

### Ring aus zwei Hälften

Der Puffer besteht aus zwei Dateien, `/buf_a.jsonl` und `/buf_b.jsonl`
(`LOG_FLASH_BUFFER_PATHS`), mit je `LOG_FLASH_BUFFER_BYTES / 2` Bytes.

- Zeilen werden binär an die **aktuelle** Hälfte angehängt, und die Datei
  wird danach geschlossen. Das schließt den Eintrag
  in LittleFS ab; ein Reset verliert höchstens die Zeile, die gerade
  geschrieben wird.
- Würde die nächste Zeile die aktuelle Hälfte füllen, wird **zuerst** die
  andere Hälfte gelöscht, dann die Zeile angehängt, und danach ist die
  gelöschte Hälfte die aktuelle. Ihre Zeilen zählen als verworfen.
- Es gibt nur Anhängen und das Löschen ganzer Dateien, kein Umschreiben. Das
  schont den Flash.

Im Puffer stehen damit zwischen einer und zwei Hälften, also zwischen 64 und
128 kB. Bei 1,2 kB alle 5 s sind das etwa 4,5 bis 9 Minuten.

```mermaid
flowchart LR
    A["Zeile"] --> B{"aktuelle Hälfte +<br/>Zeile ≥ Hälfte?"}
    B -- nein --> W["anhängen"]
    B -- ja --> D["andere Hälfte löschen<br/>(Zeilen = verworfen)"]
    D --> W2["anhängen"]
    W2 --> S["andere Hälfte wird aktuell"]
```

### Welche Hälfte ist älter?

Nach einem Neustart muss Storage wissen, welche Hälfte die ältere ist, denn sie
wird zuerst nachgeschrieben und beim nächsten Wechsel gelöscht. Dafür sorgt die
Reihenfolge „erst löschen, dann anhängen“: Es gibt zu keinem Zeitpunkt zwei
volle Hälften, auch nicht nach einem Stromausfall mitten im Wechsel. Beim
ersten Gebrauch nach dem Boot gilt daher:

| Befund | aktuelle Hälfte |
|---|---|
| Genau eine Hälfte ist voll (≥ halbe Grenze) | die andere; die volle ist die ältere |
| Keine ist voll, genau eine hat Zeilen | diese, es wird dort weiter angehängt |
| Beide leer | `buf_a` |
| Beide voll oder beide teilweise gefüllt | die kleinere. Das entsteht nur nach einer Änderung von `LOG_FLASH_BUFFER_BYTES`. |

Ein Stromausfall mitten in einem Anhängen kann eine Hälfte ohne
abschließenden Zeilenumbruch hinterlassen. Wie bei der Logdatei auf der Karte
schließt Storage die Zeile beim ersten Lesen ab und meldet `repaired unfinished
flash line`. Das Bruchstück landet beim Nachschreiben als eigene Zeile auf der
Karte, die Leser überspringen.

### Nachschreiben

Beim nächsten erfolgreichen `mount()` schreibt `_drain_buffers()` in dieser
Reihenfolge:

1. gegebenenfalls die Meldung `buffer_overflow: N lines dropped`,
2. die ältere Flash-Hälfte,
3. die neuere Flash-Hälfte,
4. den RAM-Puffer.

Erst nach dem Flush der Logdatei werden beide Hälften gelöscht. Scheitert die
Karte unterwegs, bleiben Flash und RAM vollständig erhalten und werden beim
nächsten Mount erneut geschrieben; doppelte Zeilen löst die Pipeline über
`(dev, boot, k, seq)` auf. Hälften, die von vor einem Neustart übrig sind,
werden genauso beim ersten erfolgreichen Mount nachgeschrieben.

Verworfene Zeilen zählt `dropped` für RAM und Flash gemeinsam, gemeldet wird
wie beim RAM-Puffer einmal pro Nachschreiben. Der Zähler beginnt bei jedem Boot
neu: Zeilen, die vor einem Neustart aus dem Flash fielen, erscheinen in keiner
Meldung, nur als Lücke in `seq`.

### Wenn der Flash versagt

Kein Flash-Fehler verlässt eine öffentliche Methode als Exception. Jeder Fehler
wird über `on_error` gemeldet, und die Zeile geht in den RAM-Puffer. **Ab dann
gehen alle weiteren Zeilen in den RAM, bis zum nächsten erfolgreichen
Nachschreiben**, auch wenn der Flash wieder funktionieren würde. Nur so bleibt
die Reihenfolge erhalten: Das Nachschreiben schreibt erst den Flash, dann den
RAM, also darf der RAM nur Zeilen enthalten, die neuer sind als alles im
Flash. Der wahrscheinlichste Fehler ist ein voller Flash (`ENOSPC`), und der
bleibt meist bestehen; der Preis ist, dass für den Rest des Ausfalls nur die
48 kB des RAM-Puffers bleiben.

| Fehler | Folge |
|---|---|
| Lesen beim ersten Gebrauch (`flash_load`) | Zeile in den RAM |
| Anhängen (`flash_write`) | Zeile in den RAM |
| Löschen beim Wechsel (`flash_switch`) | Zeile in den RAM, beide Hälften bleiben, nichts verworfen |
| Lesen beim Nachschreiben (`flash_read`) | Der RAM wird geschrieben, die Hälften bleiben für den nächsten Mount |
| Löschen nach dem Nachschreiben (`flash_clear`) | Die Hälften werden beim nächsten Mount erneut geschrieben |

### tele.buf bleibt beim RAM

Die Datenspec v0.3.0 beschreibt `tele.buf` als RAM-Puffer, und die Spec wird
für den Flash-Puffer nicht geändert. `tele_buf()` meldet deshalb weiter nur den
RAM: Solange der Flash funktioniert, steht dort `fill = 0`, auch wenn die Karte
fehlt. Wie viel im Flash wartet, zeigt `flash_buffer_bytes`, nur für Konsole
und Tests. Dass die Karte fehlt, steht ohnehin in `tele.sd.state`.

## RAM-Puffer

Der RAM-Puffer ist nur noch der letzte Ausweg, wenn das Schreiben in den Flash
scheitert (oder der Flash-Puffer mit `flash_bytes=0` abgeschaltet ist). Er
nimmt dann jede Zeile auf, die die Karte nicht erreicht: Daten, Telemetrie
und Fehler gemeinsam, **in Eingangsreihenfolge**. Beim nächsten erfolgreichen
`mount()` wird er nach dem Flash in genau dieser Reihenfolge nachgeschrieben. Er enthält
serialisierte Zeilen (`str`), keine dicts; ein verschachteltes dict belegt in
MicroPython deutlich mehr RAM als seine JSON-Zeile.

### Zwei Grenzen

| Grenze | Standard | Zweck |
|---|---|---|
| `buffer_cap` | `LOG_BUFFER_RECORDS` = 180 (15 min bei 5 s) | Was `tele.buf.cap` meldet |
| `buffer_bytes` | `LOG_BUFFER_BYTES` = 48 000 B | Was den Heap schützt |

Ein vollständiger `data`-Record mit allen TCS3448-Captures ist etwa 1,2 kB
groß. 180 davon wären über 200 kB und passen nicht neben die WLAN- und
MQTT-Puffer. Deshalb greift bei großen Records die Byte-Grenze zuerst; die
Garantie „15 Minuten“ gilt dann nur für kleine Records. `fill <= cap` gilt
trotzdem immer.

### Überlauf

- Ist eine Grenze überschritten, fällt die **älteste** Zeile heraus.
- Die neueste Zeile bleibt immer, auch wenn sie allein größer als die
  Byte-Grenze ist.
- Verworfene Zeilen werden nur gezählt, nicht sofort als Fehlerzeile gepuffert:
  In einem langen Ausfall wäre diese Meldung selbst die älteste Zeile und würde
  ebenfalls verworfen.
- Stattdessen meldet das nächste Nachschreiben **vor** dem Puffer einmal
  `buffer_overflow: N lines dropped`. Die Meldung steht damit direkt vor der
  ältesten erhaltenen Zeile, also genau an der Lücke.
- Der Zähler beginnt neu, sobald die Meldung übergeben ist, auch wenn sie die
  Karte nicht erreicht hat. So zählt jede Meldung nur ihre eigenen Verluste, und
  die Summe aller Meldungen auf der Karte ergibt `dropped`.

In der Pipeline erscheinen verworfene Records als Lücke in `seq`. Das erlaubt
die Spec, und die Überlaufmeldung macht die Lücke erklärbar.

### Doppelte Zeilen

Scheitert das Nachschreiben mittendrin, bleibt der ganze Puffer erhalten und
wird beim nächsten Mount erneut geschrieben. Die Zeilen, die schon auf der Karte
waren, stehen dann doppelt dort. Die Pipeline dedupliziert nach
`(dev, boot, k, seq)`.

## Dateiebene

### Ablage und Dateinamen

Die Logdateien liegen unter `LOG_DIR` (`/sd/log`) und heißen fortlaufend
`00000.jsonl`, `00001.jsonl` usw. Es gibt bewusst keine Datei pro Boot: Dafür
müsste Storage die Boot-Nummer kennen, und `boot` steht ohnehin in jedem
Record.

Beim Mount öffnet Storage die neueste Datei, wenn sie kleiner als
`LOG_ROTATE_BYTES` ist, sonst die nächste Nummer.

### Rotation

Erreicht die aktuelle Datei `LOG_ROTATE_BYTES` (1 MB), wird sie geflusht und
geschlossen, danach wird die nächste Datei geöffnet. Die Größe zählt Storage
im RAM mit (Startwert ist die Dateigröße beim Mount), statt nach jedem Schreiben
`os.stat` aufzurufen.

- Records werden nie über zwei Dateien geteilt. Eine Datei kann um höchstens
  eine Zeile über der Grenze liegen.
- Weil die alte Datei vor dem Öffnen der neuen geflusht ist, verliert eine
  gescheiterte Rotation keinen geschriebenen Record.
- Auch das Nachschreiben des Puffers rotiert, denn ein voller Puffer kann größer
  als eine Datei sein.

Bei 1,2 kB pro `data`-Record alle 5 s entsteht etwa alle 70 Minuten eine neue
Datei, rund 20 am Tag. Kleinere Werte füllen das Verzeichnis: Jeder Mount listet
es, FAT-Zugriffe werden mit Tausenden Einträgen langsam, und die fünfstelligen
Namen reichen nur bis 100 000 Dateien.

### Abgeschnittene letzte Zeile

Ein Stromausfall während eines Schreibvorgangs kann die letzte Zeile ohne
Zeilenumbruch zurücklassen. Würde Storage einfach anhängen, klebte der nächste
Record an der kaputten Zeile, und beide wären unlesbar.

Deshalb liest `mount()` vor dem Öffnen das letzte Byte der Datei. Ist es kein
`\n`, schreibt Storage zuerst einen Zeilenumbruch und meldet
`repaired unfinished last line`. Die kaputte Zeile bleibt als Beleg für den
Stromausfall stehen; ein Leser überspringt sie, und verloren ist nur dieser
eine Record.

## Flush-Policy und Zeitbasis

`file.flush()` entspricht in FatFs `f_sync()` und kostet ein bis drei
Blockschreibvorgänge. Storage flusht deshalb nicht nach jedem Record, sondern
sobald eine von zwei Grenzen erreicht ist:

| Uplink | Records | Sekunden | Begründung |
|---|---|---|---|
| verbunden (`uplink_status = True`) | 10 | 60 | Ein ungeflushter Record geht nur verloren, wenn Strom **und** Uplink ausfallen. |
| getrennt | 4 | 30 | Die Karte hält die einzige Kopie. Vier Records sind etwa ein 512-Byte-Sektor. |

Mit `MQTT_ENABLED = False` gilt immer die strengere Offline-Policy.
`flush=True` in `write_record` umgeht die Policy und setzt beide Zähler zurück.

### Monotone Uhr statt Wanduhr

Die Zeitgrenze läuft auf `time.ticks_ms()`, nie auf `time.time()`. Die Wanduhr
springt beim ersten NTP-Sync von der Pico-Epoche 2000 auf das echte Datum und
bei jeder Korrektur erneut; die Zeitgrenze würde dann sofort oder nie auslösen.

`ticks_ms` läuft nach 2³⁰ ms (etwa 12,4 Tage) über und wird deshalb nur über
`ticks_diff` verglichen. Das ist für Abstände bis zur halben Periode (etwa 6,2
Tage) korrekt. Kommt nach mehr als 6,2 Tagen ohne einen einzigen Schreibvorgang
wieder ein Record, kann das Vorzeichen falsch sein. Dann greift die Zeitgrenze
einmal nicht, und die Record-Grenze flusht stattdessen. Verloren geht nichts.

## Kartenlog lesen: position und read_lines

Für ein späteres Modul, das verpasste Records aus dem Kartenlog nachsendet
(Phase C), kann Storage das Log vorwärts lesen. Das Nachsenden selbst gehört
nicht zu Storage.

### Position

`position` ist das Paar `(file_no, offset)`: die Nummer im Dateinamen
(`00042.jsonl` → 42) und ein **Byte**-Offset in dieser Datei, an dem die nächste
Zeile beginnen wird. Mitgezählt sind auch Zeilen, die noch nicht geflusht
sind. Ohne Karte (`DISCONNECTED`, `DEGRADED`) ist `position` `None`, denn eine
Zeile, die die Karte nicht erreicht, hat noch keinen Platz im Log.

Gezählt wird in Bytes, nicht in Zeichen: MicroPythons `json` schreibt
Nicht-ASCII-Zeichen wie `°` unverändert als UTF-8, und dann ist ein Zeichen
mehr als ein Byte. Ein Offset in Zeichen würde mit jeder solchen Zeile weiter
vor der echten Zeilengrenze landen. Der Zähler, der auch die Rotation steuert,
läuft deshalb über `len(line.encode())`.

### read_lines

```python
lines, next_pos = storage.read_lines(pos, max_lines=20)
```

- Liest ab `pos` bis zu `max_lines` Zeilen, ohne Zeilenumbruch, und gibt die
  Position direkt hinter der letzten gelesenen Zeile zurück. Mit dieser
  Position setzt der nächste Aufruf fort.
- Am Ende einer Datei geht es in der nächsten vorhandenen Logdatei bei Offset 0
  weiter. Fehlt eine Datei, wird sie übersprungen.
- Zeilen, die kein gültiges JSON sind, werden übersprungen: reparierte
  Bruchstücke nach einem Stromausfall und der Rest einer Zeile, wenn `pos`
  mitten in sie zeigt. Ein echtes Suffix einer kompakten JSON-Zeile ist nie
  selbst gültiges JSON, weil die schließende Klammer übrig bleibt.
- Endet die **neueste** Datei mitten in einer Zeile, wird diese gerade
  geschrieben oder ist erst teilweise geflusht. Das Lesen hält davor an, der
  nächste Aufruf bekommt die Zeile vollständig. Endet eine **ältere** Datei so,
  wurde sie nie wieder geöffnet und repariert; das Bruchstück wird übersprungen.
- Gelesen wird über einen zweiten Datei-Handle, also nur, was geflusht ist.
- Ohne Karte kommt `([], pos)` zurück.
- **Fehler beim Lesen** werden nach ihrer errno unterschieden, auf Grundlage
  der Tabelle, mit der MicroPythons FAT-Treiber FatFs-Ergebnisse übersetzt:

  | errno | FatFs-Ursache | Folge |
  |---|---|---|
  | `EBUSY` | `FR_NOT_READY` | Karte fehlt: `DEGRADED`, Meldung `read_lines` |
  | `ENODEV` | kein Laufwerk, kein Dateisystem | Karte fehlt: `DEGRADED`, Meldung `read_lines` |
  | jede andere, auch `EIO` | u. a. `FR_DISK_ERR`, `FR_LOCKED`, `EACCES`, `EMFILE` | „Gerade nicht“: Storage bleibt `CONNECTED` |

  „Gerade nicht“ heißt: Die bis dahin gelesenen Zeilen kommen zurück, mit der
  Position nach der letzten von ihnen. Der nächste Aufruf setzt dort fort,
  ohne Lücke und ohne Wiederholung. Gemeldet wird einmal pro Serie als
  `read_lines_skipped`.

  `EIO` gehört nicht zu „Karte fehlt“, weil FatFs einen Plattenfehler und
  einen verweigerten Handle (`FR_LOCKED`) beide auf `EIO` abbildet. Eine
  wirklich ausfallende Karte bleibt trotzdem nicht unbemerkt: Der Schreibweg
  schreibt jeden Zyklus und wechselt beim nächsten scheiternden Schreiben oder
  Flushen nach `DEGRADED`. `read_lines` ist also nie der einzige Zeuge.

## Statuswerte für tele und info

Storage liefert die Gruppen der Datenspec fertig in der Form, in der der
Record-Builder sie einsetzt. Die Feldnamen stehen damit an genau einer Stelle.

| Methode | Ergebnis | Hinweis |
|---|---|---|
| `tele_sd()` | `{"state": "CONNECTED"}` | Nie `null`, der Zustand ist die Information |
| `tele_buf()` | `{"fill": 0, "cap": 180}` | Nur der RAM-Puffer, siehe [oben](#telebuf-bleibt-beim-ram); `fill <= cap` gilt immer |
| `info_sd()` | `{"total": …, "free": …}` oder `None` | `None`, wenn keine Karte eingehängt ist |

`capacity()` berechnet die Werte aus `os.statvfs()`: `total = f_frsize ×
f_blocks`, `free = f_frsize × f_bfree`, wobei `free` auf `total` begrenzt ist.
Die Abfrage kostet einen FAT-Lesezugriff und ist für `info` einmal pro Boot
gedacht, nicht für jeden Zyklus.

Antwortet die Karte bei `statvfs` nicht, wechselt Storage nach `DEGRADED`. Eine
Abfrage mit Seiteneffekt wirkt ungewohnt, verhindert aber, dass `tele`
`CONNECTED` meldet, während `info.sd` `null` ist.

Auf echten Karten liegen die Werte weit über MicroPythons Small-Int-Grenze
(2³⁰). MicroPython rechnet dann mit Long-Ints, und `json` schreibt sie wie jede
andere Ganzzahl. Die Pipeline darf diese Felder nicht als 32-Bit-Ganzzahl
lesen.

## Konfiguration

Alle Werte stehen in `pico/config.py`.

| Konstante | Wert | Bedeutung |
|---|---|---|
| `SD_MOUNT_POINT` | `"/sd"` | Einhängepunkt |
| `LOG_DIR` | `"/sd/log"` | Ablage der Logdateien |
| `LOG_ROTATE_BYTES` | `1_000_000` | Dateigröße, ab der rotiert wird |
| `LOG_FLUSH_RECORDS_ONLINE` / `LOG_FLUSH_SECONDS_ONLINE` | 10 / 60 | Flush-Policy mit Uplink |
| `LOG_FLUSH_RECORDS_OFFLINE` / `LOG_FLUSH_SECONDS_OFFLINE` | 4 / 30 | Flush-Policy ohne Uplink |
| `LOG_BUFFER_MINUTES` | 15 | Gewünschte Pufferdauer |
| `LOG_BUFFER_RECORDS` | `LOG_BUFFER_MINUTES * 60 // SAMPLE_INTERVAL` | Daraus abgeleitete Record-Grenze |
| `LOG_BUFFER_BYTES` | `48_000` | Byte-Grenze des RAM-Puffers; Startwert, auf dem Gerät gegen `gc.mem_free()` einzustellen |
| `LOG_FLASH_BUFFER_BYTES` | `128_000` | Byte-Grenze des Flash-Puffers, beide Hälften zusammen; Startwert, auf dem Gerät gegen `os.statvfs('/')` einzustellen |
| `LOG_FLASH_BUFFER_PATHS` | `("/buf_a.jsonl", "/buf_b.jsonl")` | Die zwei Hälften im LittleFS des Pico |

**Flash-Verschleiß:** Eine 1,2-kB-Zeile alle 5 s sind etwa 20 MB pro Tag
Kartenausfall, durch das Copy-on-Write von LittleFS für den angefangenen Block
ein Mehrfaches davon. LittleFS verteilt das über die freien Blöcke; bei etwa
1 MB freiem Flash und 100 000 Löschzyklen reicht das für Jahre an Ausfällen.
Bei vorhandener Karte schreibt der Flash-Puffer nichts.

### Abhängigkeiten auf dem Pico

`storage.py` braucht neben `sd_driver.py` und `config.py` die Datei
`datenspec_const.py` im Root des Pico. Sie ist eine Kopie von
`Thesis-Datenspec/pico/datenspec_const.py` und darf nicht von Hand geändert
werden; ein Test schlägt fehl, sobald Kopie und Original voneinander abweichen.

Das Modul importiert zur Laufzeit kein `typing`, das es in MicroPython nicht
gibt. Die Typannotationen stehen hinter `TYPE_CHECKING = False` und sind nur für
mypy sichtbar.

## Tests

Die Host-Tests liegen in `tests/` und laufen mit

```bash
uv run pytest
```

Das Gerüst in `tests/conftest.py` ersetzt die Hardware-Module (`machine`, `rp2`,
`micropython`, `ubinascii`, `vfs`, `sdcard`) durch Platzhalter und stellt eine
falsche Uhr `FakeTicks` bereit, die wie auf dem rp2-Port nach 2³⁰ ms überläuft.
`tests/fake_sd.py` legt die „Karte“ in ein temporäres Verzeichnis, verhält sich
beim doppelten Mount wie das echte VFS (`EPERM`) und kann Schreib- und
Flush-Fehler auslösen. `FakeFlash` legt die beiden Flash-Hälften ebenfalls in
ein temporäres Verzeichnis und leitet `open` und `os.remove` von Storage für
genau diese Pfade um; Fehler beim Öffnen, Schreiben, Lesen und Löschen und ein
abgerissenes Anhängen lassen sich pro Test einschalten. Eine autouse-Fixture
installiert es in jedem Test, damit kein Test je in das echte `/buf_a.jsonl`
des Rechners schreibt. Die meisten älteren Tests prüfen den RAM-Puffer und
erzeugen Storage deshalb mit `flash_bytes=0`.

Jeder wichtige Test wurde gegen eine absichtlich kaputte Fassung von
`storage.py` geprüft (Mutationsprüfung): Er muss dann fehlschlagen. Für den
Flash-Puffer und `read_lines` waren das 20 Mutationen. Die eine, die keinen
Test bricht (`position` ohne Zustandsprüfung), ändert kein Verhalten, weil der
Logpfad außerhalb von `CONNECTED` ohnehin `None` ist.

Die Tests decken ab:

| Bereich | Beispiele |
|---|---|
| Vokabular | Kopie von `datenspec_const.py` stimmt mit dem Submodul überein, Zustandsnamen sind Wire-Werte |
| Lebenszyklus | Mount, Unmount, Kontextmanager, Mount-Fehler |
| Schreibweg | Rückgabe gleich Karteninhalt, kompakte Ausgabe, Datenspec-Beispiele unverändert, verworfener Record |
| Flushen | Policy, `flush=True`, Zeitgrenze, Überlauf von `ticks_ms`, Sprung der Wanduhr |
| Puffer | `fill <= cap`, Byte-Grenze, Reihenfolge, Überlaufmeldung, gescheitertes Nachschreiben |
| on_error | Datenspec-Felder, eine Meldung pro Serie, keine Rekursion, fehlerhafter Empfänger, Unmount-Reihenfolge |
| Dateiebene | Leck beim Mount aus `DEGRADED`, Rotation, Rotation beim Nachschreiben, abgeschnittene letzte Zeile |
| Statuswerte | Form der Gruppen, Byte-Arithmetik, `null` ohne Karte, `statvfs`-Fehler |
| Flash-Puffer | Standard ist Flash, kein Flash bei Karte, `tele.buf` nur RAM, Reihenfolge beim Nachschreiben, Wechsel der Hälften, nie zwei volle Hälften, Überlaufmeldung aus Flash und RAM, Neustart, abgerissene Zeile, jeder Flash-Fehler mit RAM-Rückfall |
| Kartenlog lesen | `position` ohne Karte und nach Rotation, Bytes statt Zeichen, Lesen über Rotationen, `max_lines`, Bruchstücke, unfertige letzte Zeile, fehlende Datei, Lesefehler |
| Datenspec | Jede von Storage erzeugte Zeile besteht `parse_record(line, forbid_extra=True)`, auch für jeden Flash-Fehlerpfad |
| MicroPython | Import ohne `typing` |

Für die Datenspec-Prüfung ist das Paket `datenspec` als editierbare
Pfad-Abhängigkeit aus dem Submodul eingebunden. In einem frischen Klon muss das
Submodul vorher geholt werden:

```bash
git submodule update --init
```

## Offene Punkte

Folgendes lässt sich nur auf dem Gerät prüfen und ist noch offen:

- **Abnahme:** Records schreiben, Karte ziehen und am Laptop mit `parse_record`
  prüfen; Strom während des Schreibens trennen; Karte im Betrieb ziehen und
  wieder einstecken (`DEGRADED`, Puffer füllt sich, Nachschreiben nach dem
  Mount).
- **`json.dumps` auf MicroPython:** ob `separators` unterstützt wird, und ob
  nicht serialisierbare Objekte einen Fehler werfen oder als `repr` in die
  Ausgabe geraten. Im zweiten Fall griffe der Schutz in `write_record` nicht.
- **`LOG_BUFFER_BYTES`** gegen `gc.mem_free()` bei gezogener Karte einstellen.
- **`LOG_FLASH_BUFFER_BYTES`** gegen `os.statvfs('/')` einstellen und
  erhöhen, so weit der Platz neben den Firmware-Dateien reicht.
- **Flash-Puffer auf dem Gerät:** Karte ziehen, Records in den Flash laufen
  lassen, Reset, Karte stecken, prüfen, dass alles in Reihenfolge auf der
  Karte steht; Strom während eines Anhängens trennen; Dauer eines
  `open`/`write`/`close` auf LittleFS bei 64-kB-Dateien messen.
- **`read_lines` neben der offenen Logdatei:** In MicroPythons FatFs ist
  `FF_FS_LOCK = 0`, das gleichzeitige Öffnen ist also erlaubt; zu prüfen
  bleibt, dass der zweite Handle auf dem Gerät den geflushten Stand sieht.
- **Gleitkommagenauigkeit:** Der rp2-Port rechnet vermutlich mit
  Single-Precision. Dann verliert `up` nach etwa 4,6 Stunden die
  Millisekundenauflösung. Das betrifft den Record-Builder, nicht Storage.

Außerhalb von Storage, aber damit verbunden:

- `mqtt_helper.publish_record` serialisiert noch selbst. Erst wenn es die von
  `write_record` zurückgegebene Zeile annimmt, tragen Karte und Stream dieselben
  Bytes.
- Ein Record-Builder als `on_error`-Empfänger fehlt noch. Bis dahin landen
  Storage-Fehler nur auf der Konsole.

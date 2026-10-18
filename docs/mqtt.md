# net/mqtt.py – Anbindung an den MQTT-Broker

`pico/net/mqtt.py` verbindet den Pico 2 W mit dem MQTT-Broker. Es sendet die
Zeilen, die `Storage.write_record` zurückgibt, auf die Topics der Datenspec und
nimmt Kommandos vom Laptop entgegen. Es baut keine Records und entscheidet
nichts über Runs.

Stand: Datenspec v0.4.0 (Schema v2). Dieses Dokument beschreibt Phase A, den
Kern der MQTT-Schicht. Die geplanten Phasen B (Flash-Puffer in Storage) und C
(Nachsenden verpasster Records) stehen am [Ende](#geplant-phasen-b-und-c).

## Inhalt

- [Aufgabe und Abgrenzung](#aufgabe-und-abgrenzung)
- [Bibliothek: umqtt.simple und ihre Korrekturen](#bibliothek-umqttsimple-und-ihre-korrekturen)
- [Hauptschleife](#hauptschleife)
- [Zustandsmodell](#zustandsmodell)
- [Öffentliche Schnittstelle](#öffentliche-schnittstelle)
- [Topics](#topics)
- [Verbindungsaufbau](#verbindungsaufbau)
- [Senden und Zähler](#senden-und-zähler)
- [Retained-Cache](#retained-cache)
- [Empfangene Kommandos](#empfangene-kommandos)
- [Lebendigkeitsprüfung](#lebendigkeitsprüfung)
- [Backoff](#backoff)
- [Fehlerberichte](#fehlerberichte)
- [Konfiguration](#konfiguration)
- [Tests](#tests)
- [Geplant: Phasen B und C](#geplant-phasen-b-und-c)
- [Offene Punkte](#offene-punkte)

## Aufgabe und Abgrenzung

| Gehört zu net/mqtt.py | Gehört nicht dazu |
|---|---|
| Verbindung, Wiederverbindung, Backoff | WLAN (das macht `net.wifi`; die MQTT-Schicht fragt nur `link_up`) |
| Zeilen auf das passende Topic senden | Records bauen oder serialisieren |
| `status` und Last Will | Runs, Kommandos auswerten, `ack` bauen |
| Kommandos empfangen und puffern | Dauerhafte Ablage (das ist die SD-Karte) |
| Werte für `tele.mqtt` | Zusammensetzen des `tele`-Records |

Die Schicht ist das Gegenstück zu Storage: Storage enthält keinen
Netzwerkcode, die MQTT-Schicht keinen Dateizugriff. Beide melden Fehler über
denselben `on_error`-Vertrag.

## Bibliothek: umqtt.simple und ihre Korrekturen

Verwendet wird `umqtt.simple` aus micropython-lib, Version 1.8.1, unverändert
unter `pico/lib/umqtt/simple.py` (Herkunft in `pico/lib/LICENSE-micropython-lib`).

Gründe gegen die Alternativen:

- **umqtt.robust:** `reconnect()` ist eine Endlosschleife. Ein Logger darf
  nirgends unbegrenzt warten.
- **mqtt_as:** setzt asyncio in der ganzen Firmware voraus und verwaltet das
  WLAN selbst, mit nur einer SSID. Das widerspricht `net.wifi` mit mehreren
  Netzen und einem Broker pro Netz. Der Hauptvorteil, QoS-1-Wiederholungen,
  zählt hier wenig, weil die SD-Karte die dauerhafte Kopie hält.

`umqtt.simple` hat Mängel, die ein Logger nicht verträgt. Sie sind in der
Unterklasse `_Client` korrigiert, nach demselben Muster wie `drivers.sd.SDCard`.
Die vendorte Datei bleibt so ein direkter Austausch, wenn upstream sich ändert.

| Mangel in umqtt.simple 1.8.1 | Korrektur |
|---|---|
| `wait_msg()` ruft nach dem ersten Byte `setblocking(True)` auf. Das ist auf MicroPython `settimeout(None)`: Ab dem ersten QoS-1-Publish kann jede Socket-Operation ewig warten. | `_Client.wait_msg` setzt stattdessen den Timeout erneut. |
| Kein Empfangszeitpunkt; eine halboffene Verbindung bleibt unbemerkt | Jedes empfangene Paket setzt `last_rx_ms`. |
| `self.sock.read(sz)` reserviert so viel Speicher, wie der Broker angibt | Nachrichten über `max_msg` oder mit Topic über 128 B werden stückweise verworfen, trotzdem quittiert, und der Callback bekommt `None`. |
| `connect()` ohne `timeout=` lässt TCP-Verbindung und CONNACK unbegrenzt | Der Handler ruft `connect(timeout=MQTT_SOCKET_TIMEOUT)` auf. |

Außerdem gibt `_Client.wait_msg` bei PINGRESP `0xD0` statt `None` zurück, damit
sich „nichts da“ von „Ping-Antwort“ unterscheiden lässt. Die eigenen Schleifen
von umqtt vergleichen nur mit PUBACK und SUBACK und sind davon nicht berührt.

**Welche Ausnahmen umqtt.simple werfen kann:** neben `OSError` und
`MQTTException` auch `AssertionError` (fehlerhafte Pakete), `IndexError` und
`TypeError` (eine nach dem Schließen zu kurz zurückgekommene Leseoperation). Die
Schicht fasst alle als `_LINK_ERRORS` zusammen und behandelt sie als verlorene
Verbindung.

## Hauptschleife

```python
mqtt = MQTT_Handler(on_error=on_error, link_up=wlan.isconnected)
mqtt.connect()                          # einmal nach dem WLAN-Aufbau

# pro Zyklus
mqtt.reconnect()
mqtt.service()                          # empfangen, Lebendigkeit, Ping
storage.uplink_status = mqtt.connected
cmd = mqtt.take_cmd()
while cmd is not None:
    runs.handle(cmd)                    # baut run/ack, write_record, publish
    cmd = mqtt.take_cmd()
if runs.active:
    line = storage.write_record(records.build("data", measure()))
    if line is not None:
        mqtt.publish("data", line)
```

`records.build` und `runs` gibt es noch nicht (Firmware-Projekt, Phasen 1
und 4); sie stehen hier zur Veranschaulichung.

## Zustandsmodell

Intern gibt es vier Zustände. Die Datenspec kennt für `tele.mqtt.state` und
`err.state` nur drei Werte; eine vierte würde strikte Leser brechen. Deshalb
erscheinen beide Fehlerzustände auf dem Draht als `DEGRADED`, und der
`reason` im `err`-Record unterscheidet sie.

| Zustand | Bedeutung | Auf dem Draht |
|---|---|---|
| `DISCONNECTED` | Absichtlich nicht verbunden: vor dem ersten `connect()`, nach `disconnect()`, oder `MQTT_ENABLED = False` | `DISCONNECTED` |
| `CONNECTED` | Sitzung steht, beide Kommando-Topics abonniert | `CONNECTED` |
| `TRYING_RECONNECT` | Verloren oder noch nicht aufgebaut; `reconnect()` versucht es mit Backoff erneut | `DEGRADED` |
| `DEGRADED` | Wiederholen hilft nicht; keine automatischen Versuche | `DEGRADED` |

```mermaid
stateDiagram-v2
    [*] --> DISCONNECTED
    DISCONNECTED --> CONNECTED: connect() erfolgreich
    DISCONNECTED --> TRYING_RECONNECT: vorübergehender Fehler oder WLAN fehlt
    TRYING_RECONNECT --> CONNECTED: reconnect() nach Ablauf des Backoffs
    TRYING_RECONNECT --> TRYING_RECONNECT: erneuter vorübergehender Fehler
    CONNECTED --> TRYING_RECONNECT: publish, ping, recv oder liveness scheitert
    DISCONNECTED --> DEGRADED: CONNACK 1, 2, 4, 5 oder SUBACK 0x80
    TRYING_RECONNECT --> DEGRADED: CONNACK 1, 2, 4, 5 oder SUBACK 0x80
    DEGRADED --> TRYING_RECONNECT: retry() oder set_broker()
    CONNECTED --> DISCONNECTED: disconnect()
```

**Vorübergehend oder dauerhaft:** CONNACK 3 („server unavailable“) ist die
einzige Ablehnung, die sich von selbst erledigen kann; der Broker läuft, ist
aber überlastet oder startet noch. Alle anderen Ablehnungen (1 Protokoll,
2 Client-ID, 4 Zugangsdaten, 5 nicht berechtigt) und ein abgelehntes
Abonnement sind Konfiguration. Ein Gerät mit falschen Zugangsdaten fragt den
Broker deshalb nicht alle fünf Minuten vergeblich an.

**Wie `DEGRADED` verlassen wird:** durch einen Neustart, durch `retry()` (etwa
nach geänderten Zugangsdaten) oder durch `set_broker()`. Letzteres ist wichtig,
weil `net.wifi` pro Netz einen eigenen Broker kennt: Eine Ablehnung durch
den einen sagt nichts über den nächsten.

**Ein fehlendes WLAN ist kein Brokerfehler.** Meldet `link_up()` `False`,
macht `connect()` keinen Versuch, meldet keinen Fehler und lässt den Zustand
auf `TRYING_RECONNECT`. Ein WLAN-Ausfall kostet so keine Socket-Timeouts.

## Öffentliche Schnittstelle

### Konstruktor

```python
MQTT_Handler(
    device_id=config.DEVICE_ID,
    broker=None,
    on_error=print_error,
    link_up=None,
    client_factory=_Client,
)
```

| Parameter | Bedeutung |
|---|---|
| `device_id` | Das 16-stellige Hex-`dev`; füllt `{device_id}` in allen Topics und ist die MQTT-Client-ID |
| `broker` | Broker-Adresse, `None` für `MQTT_BROKER_DEFAULT` |
| `on_error` | Empfänger für Fehler, Vertrag wie bei Storage |
| `link_up` | Funktion, die sagt, ob das WLAN verbunden ist, z. B. `wlan.isconnected`; `None` heißt „immer versuchen“ |
| `client_factory` | Baut den Client; die Tests übergeben eine Attrappe |

Der Konstruktor berührt das Netz nicht.

### Methoden

| Methode | Rückgabe | Zweck |
|---|---|---|
| `connect()` | `bool` | Sitzung aufbauen, abonnieren, „online“ melden, Cache nachsenden |
| `reconnect()` | `bool` | Einmal pro Zyklus; wirkt nur in `TRYING_RECONNECT` und nach Ablauf des Backoffs |
| `service()` | – | Einmal pro Zyklus: empfangen, Lebendigkeit prüfen, bei Leerlauf pingen, aufgeschobene Fehler melden |
| `publish(k, line, alarm_id=None)` | `bool` | Eine Zeile senden; Topic, QoS und Retain nach `k` |
| `take_cmd()` | `bytes` oder `None` | Ältestes empfangenes Kommando, roh |
| `disconnect()` | `bool` | „offline“ melden und Sitzung schließen; danach bleibt die Schicht in `DISCONNECTED` |
| `retry()` | – | `DEGRADED` verlassen oder den laufenden Backoff überspringen |
| `set_broker(addr)` | – | Auf einen anderen Broker wechseln, verlässt auch `DEGRADED` |
| `tele_mqtt()` | `dict` | Gruppe `tele.mqtt` |

### Eigenschaften

| Eigenschaft | Bedeutung |
|---|---|
| `state` | Interner Zustand (eine der vier Konstanten) |
| `state_name` | Zustand als Datenspec-Wert |
| `state_detail` | Name des internen Zustands, für Konsole und Tests |
| `connected` | Erreichen Zeilen den Broker? Gehört nach `Storage.uplink_status`. |
| `errors_suppressed` | Fehler, die innerhalb von `on_error` auftraten und nicht gemeldet wurden |
| `cmd_dropped` | Seit dem Boot wegen voller Warteschlange verworfene Kommandos |

## Topics

Alle Topics, QoS-Stufen und Retain-Flags kommen aus `datenspec_const.py`, gefüllt
mit `DEVICE_ID`. Sie werden einmal im Konstruktor als `bytes` gebaut, sodass
`publish()` keinen neuen String erzeugt.

| `k` | Topic | QoS | Retain |
|---|---|---|---|
| `data` | `thesis/{dev}/data` | 1 | nein |
| `tele` | `thesis/{dev}/tele` | 1 | nein |
| `err` | `thesis/{dev}/err` | 1 | nein |
| `log` | `thesis/{dev}/log` | 1 | nein |
| `run` | `thesis/{dev}/run` | 1 | nein |
| `ack` | `thesis/{dev}/cmd/ack` | 1 | nein |
| `info` | `thesis/{dev}/info` | 1 | **ja** |
| `alert` | `thesis/{dev}/alert/{alarm_id}` | 1 | **ja** |
| (Status) | `thesis/{dev}/status`, „online“/„offline“ | 1 | ja, auch Last Will |
| (Empfang) | `thesis/{dev}/cmd` und `thesis/all/cmd` | 1 | – |

`DEVICE_NAME` ist nur noch Anzeigename und adressiert das Gerät nie.

## Verbindungsaufbau

`connect()` arbeitet in dieser Reihenfolge:

| Schritt | Aktion | Fehler-`reason` |
|---|---|---|
| 1 | `MQTT_ENABLED` aus: `DISCONNECTED`, `False` | – |
| 2 | `DEGRADED`: `False`, kein Versuch | – |
| 3 | `link_up()` falsch: `TRYING_RECONNECT`, kein Versuch | – |
| 4 | Client bauen, Callback setzen, Last Will „offline“ (retained, QoS 1) setzen | – |
| 5 | `connect(clean_session=True, timeout=MQTT_SOCKET_TIMEOUT)` | `connect` oder `connect_refused` |
| 6 | Beide Kommando-Topics abonnieren, QoS 1 | `subscribe` |
| 7 | `CONNECTED`, Backoff zurücksetzen, `reconnects` zählen (ab dem zweiten Aufbau) | – |
| 8 | „online“ retained senden | `announce` |
| 9 | Retained-Cache nachsenden, erst `info`, dann die Alerts | `publish` |

Die Reihenfolge hat Gründe:

- Der Callback steht vor dem Abonnieren, weil schon während des Wartens auf
  SUBACK Nachrichten ankommen können.
- Der Last Will reist im CONNECT-Paket und muss vorher gesetzt sein.
- „online“ geht vor dem Cache hinaus, damit ein Abonnent erst erfährt, dass das
  Gerät lebt, und dann den gemeldeten Zustand liest.
- `clean_session=True`: Der Broker hebt für ein Gerät ohne Verbindung keine
  Kommandos auf. Das ist gewollt, ein `start` von vor zehn Minuten soll jetzt
  keinen Run starten. Deshalb wird nach jedem Aufbau neu abonniert.

## Senden und Zähler

`publish(k, line, alarm_id=None)` codiert die Zeile einmal und sendet genau
diese Bytes. Wer die Zeile von `Storage.write_record` weitergibt, schickt also
dieselben Bytes, die auf der Karte stehen.

| Zähler | Zählt | Zählt nicht |
|---|---|---|
| `pub_ok` | `publish()`-Aufrufe, die den Broker erreicht haben | Statusmeldungen, Cache-Nachsendungen |
| `pub_fail` | `publish()`-Aufrufe, die ihn nicht erreicht haben, **auch ohne Verbindung** | dasselbe |
| `reconnects` | Erfolgreiche Verbindungen nach der ersten in diesem Boot | Gescheiterte Versuche |

Damit gilt `pub_ok + pub_fail` = Anzahl der an `publish()` übergebenen Zeilen,
und `pub_fail` sagt, wie viele Records die Pipeline von der Karte holen muss.

## Retained-Cache

Die Schicht merkt sich die letzte Zeile jedes retained Topics: `info` und je
eine pro `alert/{id}`. Bei jedem erfolgreichen Verbindungsaufbau werden sie
erneut gesendet.

- **Der Cache wird auch ohne Verbindung gefüllt.** Ändert sich ein Alarm,
  während der Broker weg ist, steht nach dem Wiederaufbau trotzdem der aktuelle
  Zustand retained auf dem Broker.
- Ohne Cache würde ein Broker, der ohne Persistenz neu startet, `info`
  vergessen, und ein Alarm, der offline zurückging, bliebe dort als ausgelöst
  stehen.
- Die erneut gesendeten Zeilen sind byte-identisch; die Deduplizierung der
  Pipeline entfernt sie.

## Empfangene Kommandos

- **Der Callback reiht nur ein und notiert nur.** Er kann innerhalb jedes
  Publish und Subscribe laufen, weil umqtt auf deren Bestätigung über denselben
  Empfangsweg wartet. Würde er handeln oder Fehler melden, entstünde ein
  QoS-1-Publish innerhalb eines Publish, die Rekursion, vor der upstream warnt.
  Notierte Fehler meldet erst das Ende von `service()`.
- **Grenze: 512 B insgesamt** (`MQTT_CMD_QUEUE_BYTES`), etwa zwei Kommandos
  zu je rund 200 B. Ist kein Platz, wird das neueste verworfen
  (`cmd_queue_full`). Eine einzelne Nachricht über 512 B wird gar nicht erst
  in den Speicher gelesen (`cmd_too_large`).
- **Nur die beiden Kommando-Topics** werden angenommen; alles andere wird
  stillschweigend ignoriert.
- **`take_cmd()` liefert die rohen Bytes.** Parsen, Deduplizieren nach
  `cmd.id` und Ausführen sind Sache der Run-Logik.
- **Pro Zyklus werden höchstens `MQTT_RX_PER_CYCLE` (4) Nachrichten
  abgeholt**, damit eine Flut den Zyklus nicht aufhält.

**Anforderung an die Laptop-CLI:** Auch ein verworfenes Kommando wird
quittiert, damit der Broker es nicht erneut zustellt. Der Laptop sieht dann
kein `ack` und muss das Kommando mit derselben `id` wiederholen. Dasselbe gilt
für Kommandos, die gesendet wurden, während das Gerät offline war.

## Lebendigkeitsprüfung

**Das Problem: eine halboffene Verbindung.** Startet der Access Point neu,
vergisst der Router seine NAT-Tabelle oder verliert der Broker den Strom,
bekommt der Socket des Pico keine Nachricht darüber. Schreiben gelingt weiter,
denn es füllt nur den lokalen Sendepuffer, aber es kommt nie mehr etwas zurück.
Der Broker veröffentlicht den Last Will erst, wenn er selbst die Stille nach
1,5 × Keepalive (90 s) bemerkt.

**Ohne Prüfung** fiele das erst beim nächsten QoS-1-Publish auf, nach 5 s
Timeout. Während eines Runs ist das spätestens im nächsten Zyklus, kostet aber
einen blockierenden Publish. Außerhalb eines Runs sendet nur `tele`, alle 60 s:
Das Gerät wäre bis zu 65 s taub für Kommandos, ohne es zu wissen.

**Die Prüfung:** Nach 30 s ohne Senden pingt `service()`. Danach muss innerhalb
von `MQTT_PING_RESPONSE_MS` (10 s) irgendetwas ankommen: PINGRESP, PUBACK oder
ein Kommando. `service()` prüft das ohne jeden blockierenden Aufruf, mit einem
Vergleich per `ticks_diff`. Läuft die Frist ab, wird die Verbindung mit
`liveness` (Code 110, `ETIMEDOUT`) aufgegeben.

MQTT 3.1.1 (Abschnitt 3.1.2.10) verlangt das: Bekommt ein Client nach einem
PINGREQ in angemessener Zeit kein PINGRESP, soll er die Verbindung schließen.
umqtt.simple sendet Pings, prüft die Antwort aber nie.

**Reihenfolge in `service()`:** erst empfangen, dann prüfen, dann pingen. So
wird ein PINGRESP, der schon im Socket wartet, gelesen, bevor die Prüfung ihn
als fehlend zählen könnte.

## Backoff

Nach einem vorübergehenden Fehler wartet `reconnect()` 5 s, danach jeweils
doppelt so lange bis höchstens 300 s. Ein erfolgreicher Verbindungsaufbau setzt
auf 5 s zurück. Die Frist läuft auf `ticks_ms` und wird nur über `ticks_diff`
verglichen; 300 s liegen weit unter der Grenze von etwa 6,2 Tagen.

## Fehlerberichte

Wie bei Storage: `on_error("mqtt", reason, code, state)`, gleiche Fehler nur
einmal pro Serie (ein erfolgreicher Aufbau oder `retry()` beginnt eine neue),
kein Fehler über einen Fehler, und eine Exception des Empfängers wird
ausgegeben und verschluckt. Der Empfänger darf aus dem Aufruf heraus
`publish()` nutzen; ist die Verbindung gerade verloren, gibt das einfach
`False` zurück.

| `reason` | `code` | Zustand danach |
|---|---|---|
| `connect` | errno, oder -1 bei einem Protokollfehler | `TRYING_RECONNECT` |
| `connect_refused` | CONNACK-Code; -1 bei fehlerhaftem CONNACK | 3 und -1: `TRYING_RECONNECT`; 1, 2, 4, 5: `DEGRADED` |
| `subscribe` | errno, oder 128 (SUBACK `0x80`) | errno: `TRYING_RECONNECT`; 128: `DEGRADED` |
| `announce` | errno | `TRYING_RECONNECT` |
| `publish` | errno oder -1 | `TRYING_RECONNECT` |
| `ping` | errno | `TRYING_RECONNECT` |
| `recv` | errno oder -1 | `TRYING_RECONNECT` |
| `liveness` | 110 | `TRYING_RECONNECT` |
| `cmd_too_large` | 0 | unverändert |
| `cmd_queue_full` | Anzahl der bisher verworfenen Kommandos | unverändert |
| `unknown_kind` | 0 | unverändert (Programmierfehler) |
| `alert_without_id` | 0 | unverändert (Programmierfehler) |

`connect` und `connect_refused` sind getrennt, damit errno und CONNACK-Code im
Feld `code` nie dieselbe Bedeutung teilen.

## Konfiguration

Alle Werte stehen in `pico/config.py`.

| Konstante | Wert | Bedeutung |
|---|---|---|
| `DEVICE_ID` | aus `machine.unique_id()` | 16-stelliges Hex-`dev`, Client-ID, Topic-Teil |
| `MQTT_ENABLED` | `True` | Hauptschalter |
| `MQTT_BROKER_DEFAULT` | aus `secrets.json` | Fallback-Broker; **als IP-Adresse angeben**, `getaddrinfo` hat keinen Timeout |
| `MQTT_PORT` | 1883 | |
| `MQTT_KEEPALIVE` | 60 s | |
| `MQTT_SOCKET_TIMEOUT` | 5 s | TCP-Verbindung, CONNACK und jede Empfangsoperation |
| `MQTT_RECONNECT_MIN_SECONDS` / `_MAX_SECONDS` | 5 / 300 | Backoff |
| `MQTT_PING_MARGIN` | 0,5 | Ping nach diesem Anteil des Keepalive ohne Senden |
| `MQTT_PING_RESPONSE_MS` | 10 000 | Frist für eine Antwort nach dem Ping |
| `MQTT_CMD_QUEUE_BYTES` | 512 | Kommando-Warteschlange insgesamt |
| `MQTT_RX_PER_CYCLE` | 4 | Höchstens abgeholte Nachrichten pro `service()` |

### Zeitbudget pro Zyklus von 5 s

| Fall | Längste Blockade | Wie oft |
|---|---|---|
| Normal, QoS-1-Publish im LAN | einige ms pro Nachricht | jeden Zyklus |
| Broker hängt | 5 s, dann `TRYING_RECONNECT` | einmal pro Ausfall |
| Wiederverbindungsversuch, Broker weg | bis zu 5 s pro Versuch | alle 5 bis 300 s |
| WLAN weg | 0, `link_up()` verhindert den Versuch | – |
| Broker als Hostname | `getaddrinfo` ohne Zeitgrenze | pro Versuch; daher IP verwenden |

## Tests

```bash
uv run pytest
```

| Datei | Prüft |
|---|---|
| `tests/test_mqtt_client.py` | Die `_Client`-Korrekturen gegen das **echte** umqtt.simple, über einen `FakeSocket`, der rohe MQTT-Pakete einspeist. Mehrere Tests laufen zum Vergleich gegen upstream und zeigen dessen Fehler (ein Publish ohne PUBACK hängt dort für immer). |
| `tests/test_mqtt.py` | Den Handler mit `FakeClient`: Topics nach Spec, Reihenfolge beim Aufbau, alle Zustandsübergänge, Backoff inklusive Überlauf von `ticks_ms`, Zähler, Retained-Cache, Warteschlange, aufgeschobene Fehler, Lebendigkeit, `on_error`-Vertrag, `tele.mqtt` gegen `parse_record` |
| `tests/fake_mqtt.py` | `FakeSocket`, Paket-Helfer und `FakeClient` |

Jede zentrale Eigenschaft wurde mit einer gezielten Verfälschung des Codes
geprüft: Ohne Lebendigkeitsprüfung, mit Cache nur bei Verbindung, mit
Fehlermeldung direkt im Callback, mit allen Ablehnungen als vorübergehend und
mit vertauschter Reihenfolge in `service()` schlägt jeweils der zugehörige Test
fehl.

## Geplant: Phasen B und C

Ziel ist **mindestens einmal** statt „so gut es geht“: Records, die den Stream
verpasst haben, werden später nachgesendet. Grundsatz: Im Zweifel erneut
senden, die Deduplizierung der Pipeline entfernt Doppelte.

### Phase B: Flash-Puffer in Storage

| Stufe | Wann | Kapazität | Übersteht Neustart |
|---|---|---|---|
| SD-Karte | `CONNECTED` | GB | ja |
| Flash-Puffer (neu) | Karte fehlt | 128 kB (`LOG_FLASH_BUFFER_BYTES`, Startwert) | ja |
| RAM-Puffer | Karte und Flash scheitern | 48 kB | nein |

- Ringpuffer aus zwei Hälften (`/buf_a.jsonl`, `/buf_b.jsonl`): Ist die aktuelle
  voll, wird die andere gelöscht und gewechselt. Nur Anhängen und ganze Dateien
  löschen, das schont den Flash.
- Beim Mount: erst die Flash-Hälften, dann der RAM-Puffer auf die Karte.
- `tele.buf` meldet weiterhin nur den RAM-Puffer, wie die Datenspec ihn
  beschreibt. Der Füllstand des Flash-Puffers erscheint dort also nicht.

### Phase C: Nachsenden

- **Mit Karte ist der Rückstand ein Bereich im vorhandenen Log**, kein zweiter
  Speicher: `[start, end)` als Position (Dateinummer, Byte-Offset). `start` ist
  die Position der ersten verpassten Zeile, `end` die Position beim
  Wiederaufbau. Ein neuer Ausfall vor dem Aufholen verschiebt `end`.
- **20 Zeilen pro Zyklus**, nur bei Verbindung und nach den aktuellen Records.
  Ein Tag Ausfall (etwa 17 000 Zeilen) ist nach rund 70 Minuten aufgeholt.
- **Retained Topics werden mit `retain=False` nachgesendet**, sonst
  überschriebe ein alter `alert` den aktuellen retained Zustand.
- Der Bereich steht atomar in `/replay.json` im Flash und wird nur selten
  geschrieben (Beginn, Dateigrenzen, Ende).
- Aus dem Flash-Puffer nachgeschriebene Zeilen werden ganz zum Nachsenden
  markiert, wenn sich Karten- und MQTT-Ausfall überschnitten haben.
- Zuständigkeit: ein eigenes Modul `replay.py`. Storage liefert Position und
  Lesezugriff, die MQTT-Schicht bleibt reiner Transport.

Mit Phase C gilt der Satz „ein Record, der den Broker nicht erreicht, wird
nicht wiederholt“ nicht mehr; Moduldokumentation und `docs/storage.md` werden
dann angepasst.

## Offene Punkte

- **Auf dem Gerät prüfen:** dass `_Client` mit dem echten MicroPython-Socket
  dieselben Rückgabewerte sieht wie der `FakeSocket` (`read` liefert `None`
  ohne Daten im nicht blockierenden Modus, wirft `ETIMEDOUT` mit Timeout);
  Broker abschalten, WLAN abschalten, Access Point neu starten.
- **`net/wifi.py` (außerhalb dieser Schicht):** Die Broker-Suche hat jetzt
  ihren `socket`-Import und die Konstanten `MQTT_BROKER_DISCOVERY`,
  `MQTT_BROKER_PROBE_HOSTS` (13, das /28 des iPhone-Hotspots) und
  `MQTT_BROKER_PROBE_TIMEOUT` (0,3 s) in `config.py`. Auf dem Gerät noch nicht
  geprüft: dass der Hotspot den Laptop im Bereich .2 bis .14 vergibt und 0,3 s
  für einen Connect im lokalen Netz reichen.
- **`pico/lib` und Lizenz:** `.gitignore` nimmt `pico/lib` jetzt von der Regel
  `lib/` aus. `rtrobot_tcs3448.py` (GPL) und `LICENSE-rtrobot-tcs3448` sind
  trotzdem noch nicht versioniert, obwohl `pyproject.toml` auf die Lizenzdatei
  verweist: Ob GPL-Code in diesem MIT-Repo liegen soll, ist noch zu entscheiden.

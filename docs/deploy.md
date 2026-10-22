# Build und Flashen

Die Firmware kommt auf zwei Wegen auf den Pico 2 W: in der Entwicklung als
Dateien über das PyCharm-Plugin, im Messbetrieb als eigenes Image ohne IDE.
Beide teilen sich `tools/prepare.py`, damit `fw` in den Records auf beiden
Wegen gleich entsteht.

Die Schritte für ein Release, vom Tag bis zum Gerät, stehen in
[release.md](release.md); dieses Dokument erklärt, warum sie so sind.

## Inhalt

- [Version](#version)
- [Entwicklung](#entwicklung)
- [Produktion](#produktion)
- [Safe-Mode und Watchdog](#safe-mode-und-watchdog)
- [Was wo liegt](#was-wo-liegt)
- [Offene Punkte](#offene-punkte)

## Version

`tools/prepare.py` schreibt `pico/version.py` mit `FW_VERSION` aus
`git describe` und prüft, dass `pico/datenspec_const.py` noch der Datei im
Submodul entspricht. Die Datei steht in `.gitignore`.

| Stand | `FW_VERSION` |
|---|---|
| noch kein Tag | `0.0.0+f33c1c4` |
| auf Tag `v1.0.0` | `1.0.0+f33c1c4` |
| 3 Commits danach | `1.0.0+3.f33c1c4` |
| uncommittete Änderungen | `….dirty` angehängt |

Ein Record behauptet so nie einen Commit, der den laufenden Code nicht
enthielt. Ein Release ist ein Tag: `git tag v1.0.0`.

## Entwicklung

Offizielles MicroPython-Image, die Firmware als Dateien auf dem LittleFS.

Upload-Run-Configuration des Plugins:

- **Before launch:** `uv run python tools/prepare.py`, dann
  `uv run python tools/check_devices.py`
- **Quelle:** `pico/` als MicroPython Sources Root
- **Sync:** an, damit Dateien verschwinden, die es in `pico/` nicht mehr gibt
- **Excluded Paths:** `secrets.json`, `devices.py`, `buf_a.jsonl`,
  `buf_b.jsonl` und die Zähler. Sonst löscht der Sync sie, und Run-IDs würden
  doppelt vergeben.

Eine lokale `pico/devices.py` und `pico/secrets.json` lädt der Upload mit
hoch; beide stehen in `.gitignore`.

## Produktion

Ein Image pro Commit, in das alles eingefroren ist, was das Verhalten
bestimmt. Auf dem Dateisystem bleiben nur `main.py` (`supervisor.main()`),
`devices.py` (nur Literale) und `secrets.json`.

### Einmal einrichten

```bash
git submodule add https://github.com/micropython/micropython vendor/micropython
git -C vendor/micropython checkout v1.29.0
brew install picotool
```

Dazu `cmake` und die ARM GNU Toolchain (`arm-none-eabi-gcc` mit newlib). Ohne
`picotool` kopiert `flash.py` das Image auf das Laufwerk `RP2350`, kann es
dann aber nicht zurücklesen und `--fresh` nicht ausführen.

### Board

Gebaut wird `boards/THESIS_PICO2_W` aus diesem Repo, nicht das Upstream-Board.
Es bindet `RPI_PICO2_W` per include ein und ändert nur zwei Dinge:

- **Double-Floats** (`MICROPY_FLOAT_IMPL_DOUBLE`). Mit einfacher Genauigkeit
  hat `up` nur bis 16 384 s (etwa 4,5 h) Millisekunden-Auflösung, danach
  etwa 2 ms, nach einem Tag steht `86400.12` statt `86400.123` im Record.
  Gemessen auf einem Pico 2 W gegen das Single-Image: 10,4 KiB mehr Flash,
  derselbe 16-Byte-Heap-Block pro float, Rechnen 12 bis 30 % langsamer,
  `json.dumps` eines data-Records 36 % schneller. Braucht MicroPython ab
  v1.29.0; davor setzt `mpconfigport.h` die Float-Implementierung fest, was
  `build_fw.py` prüft.
- **GCC 15 und mbedtls:** GCC 15 meldet in mbedtls 3.6 eine falsche
  `-Warray-bounds` (in `aes.c` und `gcm.c`), die `-Werror` zum Abbruch macht.
  Für diese zwei Dateien ist sie zur Warnung herabgestuft, alles andere baut
  weiter mit `-Werror`. Die Begründung steht in `mpconfigboard.cmake`.

Das Board-Manifest von `RPI_PICO2_W` muss `manifest.py` selbst einbinden,
weil `FROZEN_MANIFEST` es ersetzt. Welches Manifest das Board nennt, liest
`build_fw.py` vor jedem Build aus dessen `mpconfigboard.cmake`.

### Bauen

```bash
uv run python tools/build_fw.py
```

Das Skript bricht ab bei uncommitteten Änderungen und bei unversionierten
Dateien unter `pico/`, weil diese eingefroren würden, ohne in git zu stehen.
`--allow-dirty` baut trotzdem, die Version endet dann auf `.dirty`.
MicroPython muss auf einem Release-Tag stehen. `SOURCE_DATE_EPOCH` ist die
Commit-Zeit, das Build-Datum im Banner kommt also aus git.

Ergebnis in `build/`: `firmware-<version>.uf2` und daneben
`firmware-<version>.uf2.json` mit SHA256, MicroPython-Tag, Commit und
Compiler-Version sowie `firmware-<version>.NOTICES.txt` mit allen
Lizenzhinweisen. Eingefrorener Bytecode enthält keine Dateiköpfe, deshalb muss
die NOTICES-Datei jedes weitergegebene Image begleiten, zusammen mit dem
Angebot des Quellcodes (das Repo zum Commit aus der `.json`).

### Flashen

```bash
uv run python tools/flash.py --device <name> --secrets <pfad>
```

| Schritt | Prüfung |
|---|---|
| Image | SHA256 gegen die `.json` aus dem Build |
| `configs/devices/<name>.py` | `check_devices`: nur Literale mit passendem Typ |
| Schreiben | `mpremote bootloader`, `picotool load -v -x` (schreiben und zurücklesen) |
| Watchdog halten | ein Timer auf dem Gerät füttert den Watchdog bis zum Ende, höchstens 2 min |
| Aufräumen | alle `*.py`/`*.mpy` vom Dateisystem außer `/devices.py`; `/sd` wird nicht betreten |
| Aufspielen | `main.py`, `devices.py`, `secrets.json` |
| Zurücklesen | `FW_VERSION` gleich dem Build, außer `main.py` und `devices.py` kein Code |
| Protokoll | eine Zeile in `configs/flash-log.csv`: Zeit, Gerät, `dev`, `fw`, SHA256 |

Das Aufräumen ist nötig, weil auf rp2 `sys.path` mit `''` vor `.frozen`
beginnt: Eine alte `storage.py` aus einem Dev-Upload würde die eingefrorene
ohne Warnung ersetzen. Zähler, Puffer und `secrets.json` sind keine Codedateien
und bleiben erhalten.

**Watchdog:** Das Image startet `app`, und `app` startet den Watchdog
(`WATCHDOG_MS`, Standard 8 s), der sich nicht mehr anhalten lässt. Unterbricht
`flash.py` die App, füttert ihn niemand, und das Gerät setzte sich mitten im
Kopieren zurück. Deshalb übernimmt `flash.py` ihn als Erstes: Ein `machine.WDT`
mit 8,388 s (das Maximum auf rp2) und ein `machine.Timer`, der ihn jede Sekunde
füttert. Dazu kommt ein Soft-Reset für einen leeren Heap, der im Raw-REPL
`main.py` nicht startet. Danach läuft jeder `mpremote`-Aufruf mit `resume`,
weil `mpremote` bis 1.28 sonst bei jedem Aufruf einen Soft-Reset macht, der
den Timer beendet. Am Ende, auch nach einem Fehler, setzt ein Hard-Reset das
Gerät zurück, was Timer und Watchdog beendet. Bricht der Laptop mittendrin
weg, endet das Füttern nach 2 min von selbst, und der Watchdog startet das
Gerät neu.

`--fresh` löscht den ganzen Flash vorher, Dateisystem eingeschlossen. Das ist
nur für ein neues Gerät richtig, denn es setzt auch die Boot- und Run-Zähler
zurück, und Paare aus `(dev, boot)` bzw. `(dev, run)` könnten sich wiederholen.

`--no-firmware` spielt nur `devices.py` und `secrets.json` neu auf. Ein Gerät
mit weiterem Code auf dem Dateisystem lehnt es ab, statt aufzuräumen: Auf
einem Dev-Gerät sind diese Dateien die Firmware.

## Safe-Mode und Watchdog

`main.py` übergibt an `supervisor.main()`. Der Supervisor schaltet zuerst
die LED-Pins auf low und wartet dann 1 s auf BOOTSEL:

- **BOOTSEL in dieser Sekunde gedrückt:** `app` startet nicht, kein
  Watchdog, REPL und `mpremote` haben ein Board, auf dem nichts läuft.
  BOOTSEL schon beim Einstecken gedrückt startet stattdessen den
  ROM-Bootloader; der Knopf zählt erst, wenn MicroPython läuft.
- **Fehler beim Boot oder in der Schleife:** `app` meldet einen Fehler in
  der Schleife als err-Record, beendet den Run mit `reason` `error` und
  schließt die Karte. Danach gibt der Supervisor den Traceback aus und setzt
  das Board nach 30 s zurück. Die Pause verhindert eine Reset-Schleife, die
  den Boot-Zähler im Flash alle paar Sekunden erhöht.
- **Watchdog:** startet mit der Schleife, Timeout `WATCHDOG_MS` (8000 ms).
  Einmal gestartet lässt er sich nicht mehr stoppen, auch nicht mit Ctrl-C.
  Auf einem Entwicklungsboard deshalb `WATCHDOG_MS = 0` in `devices.py`
  setzen, sonst setzt er das Board während eines Uploads zurück.

## Was wo liegt

| Datei | Im Image | Auf dem Dateisystem | In git |
|---|---|---|---|
| `pico/app.py`, `config.py`, `storage.py`, `drivers/`, `net/` | ja | nein | ja |
| `pico/lib/` (sdcard, umqtt, rtrobot_tcs3448) | ja | nein | ja |
| `pico/version.py` | ja | nein | nein, erzeugt |
| `pico/main.py` (`import supervisor`, `supervisor.main()`) | nein | ja | ja |
| `configs/devices/<name>.py` | nein | als `/devices.py` | ja |
| `secrets.json` | nein | ja | nein |

## Offene Punkte

- **Lizenz von `rtrobot_tcs3448.py`:** Wheel und Dateikopf widersprechen
  sich, siehe [THIRD_PARTY_NOTICES.md](../THIRD_PARTY_NOTICES.md). Bis RTrobot
  das klärt, gelten beide, also auch: keine kommerzielle Nutzung.
- **Submodul noch nicht eingerichtet:** `vendor/micropython` fehlt im Repo.
  Ein Build mit v1.29.0 und GCC 15.3 lief mit einem temporären Checkout
  durch; ein Image aus `build_fw.py` ist noch nicht geflasht.
- **Auf dem Gerät noch nicht geprüft:** Ablauf von `flash.py` mit und ohne
  `picotool`, dass `mpremote exec` eine laufende `app` zuverlässig
  unterbricht, und dass das Halten des Watchdogs mit `machine.WDT` und
  `machine.Timer` auf dem RP2350 wie beschrieben wirkt. Ebenso der Safe-Mode über BOOTSEL auf dem Pico 2 W und der
  Watchdog-Reset (`reset_cause` `WDT_RESET` im nächsten info).

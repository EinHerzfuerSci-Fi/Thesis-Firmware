# Build und Flashen

Die Firmware kommt auf zwei Wegen auf den Pico 2 W: in der Entwicklung als
Dateien über das PyCharm-Plugin, im Messbetrieb als eigenes Image ohne IDE.
Beide teilen sich `tools/prepare.py`, damit `fw` in den Records auf beiden
Wegen gleich entsteht.

## Inhalt

- [Version](#version)
- [Entwicklung](#entwicklung)
- [Produktion](#produktion)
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
bestimmt. Auf dem Dateisystem bleiben nur `main.py` (`import app`),
`devices.py` (nur Literale) und `secrets.json`.

### Einmal einrichten

```bash
git submodule add https://github.com/micropython/micropython vendor/micropython
git -C vendor/micropython checkout v1.28.0
brew install picotool
```

Dazu `cmake` und die ARM GNU Toolchain (`arm-none-eabi-gcc` mit newlib). Ohne
`picotool` kopiert `flash.py` das Image auf das Laufwerk `RP2350`, kann es
dann aber nicht zurücklesen und `--fresh` nicht ausführen.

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
| Aufräumen | alle `*.py`/`*.mpy` vom Dateisystem außer `/devices.py`; `/sd` wird nicht betreten |
| Aufspielen | `main.py`, `devices.py`, `secrets.json` |
| Zurücklesen | `FW_VERSION` gleich dem Build, außer `main.py` und `devices.py` kein Code |
| Protokoll | eine Zeile in `configs/flash-log.csv`: Zeit, Gerät, `dev`, `fw`, SHA256 |

Das Aufräumen ist nötig, weil auf rp2 `sys.path` mit `''` vor `.frozen`
beginnt: Eine alte `storage.py` aus einem Dev-Upload würde die eingefrorene
ohne Warnung ersetzen. Zähler, Puffer und `secrets.json` sind keine Codedateien
und bleiben erhalten.

`--fresh` löscht den ganzen Flash vorher, Dateisystem eingeschlossen. Das ist
nur für ein neues Gerät richtig, denn es setzt auch die Boot- und Run-Zähler
zurück, und Paare aus `(dev, boot)` bzw. `(dev, run)` könnten sich wiederholen.

`--no-firmware` spielt nur `devices.py` und `secrets.json` neu auf. Ein Gerät
mit weiterem Code auf dem Dateisystem lehnt es ab, statt aufzuräumen: Auf
einem Dev-Gerät sind diese Dateien die Firmware.

## Was wo liegt

| Datei | Im Image | Auf dem Dateisystem | In git |
|---|---|---|---|
| `pico/app.py`, `config.py`, `storage.py`, `drivers/`, `net/` | ja | nein | ja |
| `pico/lib/` (sdcard, umqtt, rtrobot_tcs3448) | ja | nein | ja |
| `pico/version.py` | ja | nein | nein, erzeugt |
| `pico/main.py` | nein | ja | ja |
| `configs/devices/<name>.py` | nein | als `/devices.py` | ja |
| `secrets.json` | nein | ja | nein |

## Offene Punkte

- **Lizenz von `rtrobot_tcs3448.py`:** Wheel und Dateikopf widersprechen
  sich, siehe [THIRD_PARTY_NOTICES.md](../THIRD_PARTY_NOTICES.md). Bis RTrobot
  das klärt, gelten beide, also auch: keine kommerzielle Nutzung.
- **Noch kein Build ausgeführt:** Das MicroPython-Submodul fehlt noch. Ob
  `boards/RPI_PICO2_W` weiter das Manifest von `RPI_PICO_W` nutzt, prüft
  `build_fw.py` vor jedem Build.
- **Auf dem Gerät noch nicht geprüft:** Ablauf von `flash.py` mit und ohne
  `picotool`, und dass `mpremote exec` eine laufende `app` zuverlässig
  unterbricht.
- **`version.py` wird noch nicht gelesen:** Erst `records.py` (Phase 1)
  schreibt `FW_VERSION` als `fw` in den Header.

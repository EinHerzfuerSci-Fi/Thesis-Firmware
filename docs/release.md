# Eine Version bauen

Schritt für Schritt von einem fertigen Stand auf `main` zu einem Image, das
auf einem Pico läuft und in jedem Record als `fw` steht. Die Hintergründe
(warum eingefroren wird, was `flash.py` prüft, Watchdog) stehen in
[deploy.md](deploy.md).

## Inhalt

- [Überblick](#überblick)
- [Einmal einrichten](#einmal-einrichten)
- [1. Stand vorbereiten](#1-stand-vorbereiten)
- [2. Version festlegen](#2-version-festlegen)
- [3. Bauen](#3-bauen)
- [4. Flashen](#4-flashen)
- [5. Prüfen](#5-prüfen)
- [Testbuild ohne Release](#testbuild-ohne-release)
- [MicroPython aktualisieren](#micropython-aktualisieren)
- [Fehlermeldungen](#fehlermeldungen)

## Überblick

Eine Version ist ein git-Tag `v<major>.<minor>.<patch>` und sonst nichts. Es
gibt keine Versionsdatei im Repo: `tools/prepare.py` leitet `FW_VERSION` beim
Build aus `git describe` ab, Commitizen liest denselben Tag.

```
main sauber ──► cz bump ──► build_fw.py ──► flash.py ──► info.fw prüfen
                (Tag +       (UF2, JSON,     (pro Gerät)
                Changelog)   NOTICES)
```

| Stand beim Build | `FW_VERSION` |
|---|---|
| genau auf Tag `v1.0.0` | `1.0.0+f33c1c4` |
| 3 Commits nach dem Tag | `1.0.0+3.f33c1c4` |
| noch kein Tag | `0.0.0+f33c1c4` |
| uncommittete Änderungen (nur Testbuild) | `….dirty` angehängt |

Ein Release-Image wird immer genau auf dem Tag gebaut, die Version hat dann
keinen Commit-Zähler.

## Einmal einrichten

Auf einem neuen Rechner oder in einem frischen Klon:

```bash
git submodule update --init
```

```bash
uv sync
```

```bash
brew install cmake picotool
```

Dazu die **ARM GNU Toolchain** (`arm-none-eabi-gcc` mit newlib) von Arm, nicht
die gleichnamige Homebrew-Formel, der die C-Bibliothek fehlt. Prüfen:

```bash
arm-none-eabi-gcc -print-file-name=libc.a
```

Gibt das nur `libc.a` ohne Pfad aus, fehlt newlib.

`git submodule update --init` holt `Thesis-Datenspec` und `vendor/micropython`
(fest auf v1.29.0). Die Untermodule von MicroPython selbst (pico-sdk, TinyUSB,
cyw43 usw.) holt `build_fw.py` beim ersten Build.

## 1. Stand vorbereiten

Alles, was in die Version soll, ist auf `main` gemergt.

```bash
git switch main
```

```bash
git status
```

Es darf nichts Uncommittetes und keine unversionierte Datei unter `pico/`
geben, sonst lehnt `build_fw.py` den Build ab. Ignorierte Dateien
(`secrets.json`, `devices.py`, `version.py`) stören nicht, sie werden nicht
eingefroren.

```bash
uv run pytest
```

```bash
uv run ruff check pico tools tests
```

## 2. Version festlegen

Erst ansehen, was Commitizen vorhat:

```bash
uv run cz bump --dry-run
```

Die nächste Version ergibt sich aus den Commit-Typen seit dem letzten Tag:

| Commits seit dem letzten Tag | Sprung | Beispiel |
|---|---|---|
| nur `fix:`, `perf:`, `refactor:` | Patch | 1.0.0 → 1.0.1 |
| mindestens ein `feat:` | Minor | 1.0.1 → 1.1.0 |
| `BREAKING CHANGE:` im Text oder `feat!:` | Major | 1.1.0 → 2.0.0 |
| nur `docs:`, `test:`, `chore:`, `build:` … | keiner | `cz bump` bricht ab |

Dann wirklich:

```bash
uv run cz bump
```

Beim **ersten Release** gibt es noch keinen Tag, Commitizen startet bei 0.0.0.
Dafür einmalig:

```bash
uv run cz bump --increment MAJOR
```

`cz bump` schreibt `CHANGELOG.md`, committet sie als `bump: version … → …`
und setzt auf diesen Commit einen annotierten Tag. Eine Version im Code ändert
es nicht. Danach Commit und Tag hochladen:

```bash
git push origin main --follow-tags
```

Commit-Messages, die nicht dem Schema `typ: beschreibung` folgen (etwa
`update`), fehlen im Changelog. Prüfen lässt sich ein Bereich mit
`uv run cz check --rev-range v1.0.0..HEAD`.

## 3. Bauen

```bash
uv run python tools/build_fw.py
```

Vor dem eigentlichen Build prüft das Skript:

- Arbeitsverzeichnis sauber, keine unversionierten Dateien unter `pico/`
- `vendor/micropython` steht auf einem Release-Tag
- `boards/RPI_PICO2_W` nutzt noch das Manifest, das `manifest.py` einbindet
- `ports/rp2/mpconfigport.h` lässt das Board die Fließkomma-Implementierung
  wählen (double, ab v1.29.0)

Dann schreibt es `pico/version.py`, setzt `SOURCE_DATE_EPOCH` auf die
Commit-Zeit und baut mpy-cross und den rp2-Port mit dem Board
`boards/THESIS_PICO2_W`. Der erste Build dauert einige Minuten, spätere sind
schneller. Ergebnis in `build/` (nicht versioniert):

| Datei | Inhalt |
|---|---|
| `firmware-1.0.0+f33c1c4.uf2` | das Image |
| `firmware-1.0.0+f33c1c4.uf2.json` | SHA256, Board, MicroPython-Tag, Commit, `SOURCE_DATE_EPOCH`, Compiler |
| `firmware-1.0.0+f33c1c4.NOTICES.txt` | alle Lizenzhinweise, die mit dem Image weitergegeben werden müssen |

Die drei Dateien gehören zusammen. Wer ein Image weitergibt, gibt die
NOTICES-Datei mit und bietet den Quellcode an: das Repo zum Commit aus der
JSON-Datei, siehe [THIRD_PARTY_NOTICES.md](../THIRD_PARTY_NOTICES.md).

## 4. Flashen

Pro Gerät eine Datei in `configs/devices/`, z. B. `device_1.py`. Neue Geräte
von `configs/devices/example.py` kopieren.

```bash
uv run python tools/flash.py --device device_1 --secrets pico/secrets.json
```

Ohne `--uf2` nimmt das Skript das neueste Image aus `build/`. Es prüft den
Hash, schreibt das Image, hält den Watchdog, räumt alten Code vom Dateisystem,
spielt `main.py`, `devices.py` und `secrets.json` auf, liest `FW_VERSION` und
die Chip-ID zurück und setzt das Gerät zurück.

| Option | Wann |
|---|---|
| `--port /dev/cu.usbmodem…` | mehrere Picos angeschlossen |
| `--fresh` | **nur bei einem neuen Gerät:** löscht den ganzen Flash, auch Boot- und Run-Zähler |
| `--no-firmware` | nur `devices.py`/`secrets.json` neu aufspielen, Image bleibt |

Jedes Flashen hängt eine Zeile an `configs/flash-log.csv` an (Zeit, Gerät,
`dev`, `fw`, SHA256). Die Datei danach committen, dann steht im Repo, welches
Gerät wann welche Version bekam:

```bash
git add configs/flash-log.csv
```

```bash
git commit -m "chore: device_1 flashed with 1.0.0"
```

## 5. Prüfen

Nach dem Reset meldet das Gerät sich mit einem `info`-Record auf
`thesis/<dev>/info` (retained).

- `fw` ist die gebaute Version, z. B. `1.0.0+f33c1c4`, ohne `.dirty`
- `dev` ist die Chip-ID aus der Ausgabe von `flash.py`
- danach kommen `tele`-Records alle 60 s

Bei einer neuen Version oder einem neuen Gerät zusätzlich einmal von Hand, wie
in den offenen Punkten von [deploy.md](deploy.md) beschrieben:

- Safe-Mode: BOOTSEL in der ersten Sekunde nach dem Start drücken, die App
  startet nicht
- Watchdog: im nächsten `info` nach einem Watchdog-Reset steht `reset_cause`
  `WDT_RESET`

## Testbuild ohne Release

Für einen Versuch, ohne Tag und mit uncommitteten Änderungen:

```bash
uv run python tools/build_fw.py --allow-dirty
```

Die Version endet dann auf `.dirty`, jeder Record zeigt also, dass er nicht
von einem Release stammt. Ein solches Image nicht für Messungen verwenden, die
in die Arbeit eingehen.

## MicroPython aktualisieren

```bash
git -C vendor/micropython fetch --tags
```

```bash
git -C vendor/micropython checkout v1.30.0
```

```bash
git add vendor/micropython
```

Dann einen Testbuild machen. `build_fw.py` bricht ab, wenn das Upstream-Board
ein anderes Manifest nutzt oder die Float-Einstellung nicht mehr greift. Auch
den Abschnitt zu mbedtls in `boards/THESIS_PICO2_W/mpconfigboard.cmake`
prüfen: Baut die neue Version ohne die Ausnahme, kann sie raus. Die
Lizenzen der neuen MicroPython-Bibliotheken in
[THIRD_PARTY_NOTICES.md](../THIRD_PARTY_NOTICES.md) nachziehen. Erst danach
committen und eine neue Version taggen.

## Fehlermeldungen

| Meldung | Ursache | Abhilfe |
|---|---|---|
| `uncommitted changes:` | geänderte versionierte Dateien | committen oder für einen Versuch `--allow-dirty` |
| `untracked files under pico/, not in git:` | neue Datei unter `pico/`, die eingefroren würde | `git add` oder in `.gitignore`, falls sie nicht ins Image gehört |
| `vendor/micropython is missing` | Submodul nicht initialisiert | `git submodule update --init` |
| `vendor/micropython is not on a release tag` | Submodul auf einem Branch-Stand | `git -C vendor/micropython checkout v1.29.0` |
| `boards/RPI_PICO2_W uses …; manifest.py has to include that one` | Upstream-Board nutzt ein anderes Manifest | `include` in `manifest.py` anpassen |
| `… does not let the board set MICROPY_FLOAT_IMPL` | MicroPython älter als v1.29.0 | Submodul auf v1.29.0 oder neuer |
| `cz bump`: `NO_COMMITS_TO_BUMP` | seit dem Tag nur `docs:`, `test:` usw. | kein Release nötig, oder `--increment PATCH` |
| `no image in build/` | noch nicht gebaut | Schritt 3 |
| `…: SHA256 … != …` | Image nach dem Build verändert | neu bauen |
| `--fresh needs picotool` | `picotool` fehlt | `brew install picotool` |
| `timed out waiting for the device in BOOTSEL` | Gerät reagiert nicht auf `mpremote bootloader` | BOOTSEL halten, USB neu einstecken, erneut starten |
| `code on the filesystem, not a production device` | `--no-firmware` auf einem Dev-Gerät | ohne `--no-firmware` flashen |
| `device runs …, expected …` | falsches Image auf dem Gerät | Image-Pfad prüfen, erneut flashen |
| `unexpected code on the filesystem` | Aufräumen unvollständig | erneut flashen, sonst `--fresh` (nur neues Gerät) |

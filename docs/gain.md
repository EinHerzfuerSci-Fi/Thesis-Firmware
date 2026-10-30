# Gain-Regelung des TCS3448: `gain.py`

Drei Strategien legen fest, mit welchem Gain eine Capture misst. Ein Profil
wählt eine davon über `gain_control`, und der Start-Record des Runs meldet sie
in `cfg.capture.gain_control`. So lassen sich Runs in der Auswertung nach
Strategie trennen und vergleichen.

| Variante | `mode` | Profil | Herkunft |
|---|---|---|---|
| 1 | `ams` | `agc_ams` | Algorithmus des Herstellers, ams AN001051 [1] |
| 2 | `dark` | `agc_dark` | eigener Entwurf, Fallback auf Variante 1 |
| 3 | `fixed` | `standard` | Referenz ohne Regelung |

## Inhalt

- [Gemeinsame Grundlagen](#gemeinsame-grundlagen)
- [Warum keine Sensor-AGC](#warum-keine-sensor-agc)
- [Warum drei Stufen: 16x, 64x, 128x](#warum-drei-stufen-16x-64x-128x)
- [Variante 1: ams AN001051](#variante-1-ams-an001051)
- [Variante 2: Vorhersage aus der dark-Capture](#variante-2-vorhersage-aus-der-dark-capture)
- [Variante 3: fester Gain](#variante-3-fester-gain)
- [Gain-Korrektur](#gain-korrektur)
- [Erwogen, nicht umgesetzt](#erwogen-nicht-umgesetzt)
- [Vergleich in der Thesis](#vergleich-in-der-thesis)
- [Quellen](#quellen)

## Gemeinsame Grundlagen

- **Der Gain wechselt nur zwischen Captures, nie während einer.** Jede Capture
  meldet in `m.tcs3448[].gain` den Gain, mit dem sie tatsächlich gemessen hat.
  Eine geregelte Messreihe bleibt dadurch auswertbar, ohne dass man den
  Algorithmus nachbilden muss.
- **Der Zustand wird pro Beleuchtung geführt** (dark, nir, blue, vis). Die
  Intensitäten der LEDs unterscheiden sich stark, und ein gemeinsamer Gain
  würde sich nach der hellsten richten.
- **Der Zustand gilt pro Run.** `Cycle` legt die Gain-Regelung bei jedem
  Run-Start neu an, und jede Beleuchtung beginnt auf dem Gain, den ihre Capture
  im Profil nennt. Dieser Gain muss eine der Stufen sein.
- **Vollausschlag** `FS = min(65535, (atime+1)·(astep+1))`, bei 29/599 also
  18 000 Counts. Maßgeblich ist der höchste Rohwert über alle Kanäle einer
  Capture, denn ein Gain gilt immer für alle Kanäle [1, Abschnitt 2].
- **Gerechnet wird mit den Nennfaktoren** `0,5 · 2^Index`. Die echten Faktoren
  weichen pro Stufe und Kanal ab (siehe [Gain-Korrektur](#gain-korrektur)).
  Für die Regelung reicht das, denn sie braucht nur Abstand zur Sättigung,
  keine genauen Werte.

## Warum keine Sensor-AGC

Ursprünglich war als Variante 3 die AGC im Sensor selbst geplant. Bei den
Schwesterchips gibt es dafür das Bit `SP_AGC` in `CFG8`, das die automatische
Gain-Regelung der Spektralkanäle einschaltet [4]. Der **TCS3448 hat diese
Funktion nicht** (Datenblatt DS001121 v1-01 [2]):

- `CFG8` (0xC9), Abschnitt 10.2.3.5: Nur die Bits 7:6 sind belegt
  (`FIFO_TH`), die Bits 5:0 sind reserviert.
- `AGC_GAIN_MAX` (0xD7), Abschnitt 10.2.3.4: Die Bits 7:4 sind
  `AGC_FD_GAIN_MAX`, also nur für die **Flimmererkennung**. Die Bits 3:0 sind
  reserviert.
- `CFG10` (0x65), Abschnitt 10.2.3.2: enthält nur `FD_PERS`.
- `ASTATUS` (0x94), Abschnitt 10.2.7.1: meldet Sättigung und den angewandten
  Gain (`AGAIN_STATUS`). Das reicht zum Zurücklesen, regelt aber nichts.

An die Stelle der Sensor-AGC tritt deshalb der feste Gain als Referenz.

## Warum drei Stufen: 16x, 64x, 128x

Die Regelung wählt nur aus `TCS3448_GAIN_STAGES = (5, 7, 8)` in
[config.py](../pico/config.py). Ein Profil darf keine anderen Stufen nennen
(`run_profile._gain_control`).

**Wenige Stufen, weil jede Stufe kalibriert werden muss.** ams beschreibt, dass
jede Gain-Stufe auf eigenen Halbleiterstrukturen beruht und dadurch eine eigene,
pro Kanal unterschiedliche Abweichung vom Faktor 2 hat. Wechselt der Gain, sieht
die Auswertung das als scheinbare spektrale Verschiebung. Für geregelte Gains
empfiehlt ams daher eine Korrektur pro Kanal und Stufe [1, Abschnitt 2.4]. Jede
zusätzliche Stufe bedeutet also eine weitere Kalibriermessung. Auch eine
Design-Notiz von TAOS (heute ams) zu Umgebungslichtsensoren empfiehlt, nur
zwischen zwei Gains umzuschalten [5].

**Diese drei Stufen, weil sie laut Datenblatt eng streuen.** Tabelle 7 in [2]
nennt die Gain-Verhältnisse relativ zu 128x, jeweils als schlechtesten Wert
über die Kanäle:

| Gain | Nennwert | min … max laut [2] | Abweichung vom Nennwert |
|---|---|---|---|
| 4x | 1/32 | 0,0235 … 0,0388 | −25 % … +24 % |
| **16x** | 1/8 | 0,1156 … 0,1307 | −7,5 % … +4,6 % |
| 32x | 1/4 | 1/4,16 … 1/3,89 | −3,8 % … +2,8 % |
| **64x** | 1/2 | 1/2,06 … 1/1,91 | −2,9 % … +4,7 % |
| **128x** | 1 | Bezug | 0 |
| 256x | 2 | 1,91 … 2,19 | −4,5 % … +9,5 % |
| 2048x | 16 | 12,1 … 22,9 | −24 % … +43 % |

- 128x ist im Datenblatt die Bezugsstufe der Verhältnisse.
- 16x ist der Gain, mit dem das Profil `standard` bisher misst. Die geregelten
  Profile beginnen dort, und der Vergleich mit der Referenz bleibt direkt.
- Die Stufen 4x und darunter sowie 1024x und darüber streuen um ±25 % und
  mehr. Für sie wäre eine Korrektur unumgänglich und auch mit Korrektur
  unsicher.
- Zusammen decken die drei Stufen den Faktor 8 ab. Der Abstand ist ×4 und ×2.

## Variante 1: ams AN001051

**Quelle:** ams OSRAM, Application Note AN001051 „Auto Gain, Optimization and
Correction“, v1-00, 2022-08-24 [1], Abschnitte 2.1 und 2.2. Der Algorithmus
stammt aus der Software des AS7343-Evaluationskits. Der TCS3448 hat dieselbe
Registerbelegung für Gain und Status (`CFG1`/`AGAIN`, `ASTATUS`) [2].

**Der Algorithmus in der Schrift** läuft in zwei Stufen:

1. **Suche** (Abschnitt 2.1): Start in der Mitte des erlaubten Bereichs. Bei
   Sättigung wird der Gain-Index halbiert und der sättigende Gain gemerkt. Im
   Rauschbereich springt der Gain in die Mitte zwischen aktuellem Wert und
   Maximum, aber nicht bis zum gemerkten sättigenden Gain. Ist der Wert dann
   noch gesättigt, gilt die Optimierung als nicht möglich.
2. **Rechnung** (Abschnitt 2.2): `diffGain = floor(log2(maxRawVal / currentRawVal))`
   mit `maxRawVal = 0,90 · FS` und `minRawVal = 0,50 · FS`, begrenzt auf den
   erlaubten Bereich.

**Umsetzung in `AmsGain`:**

| Fall | Regel | Bezug in [1] |
|---|---|---|
| `sat` | Stufenposition halbieren, Stufe als sättigend merken | 2.1, Schritt 3 |
| Peak < 0,50 · FS | Halbe Strecke zur höchsten Stufe, nie auf eine gemerkte sättigende Stufe | 2.1, Schritt 4 |
| Peak im Fenster oder darüber, ohne `sat` | höchste Stufe, bei der der umgerechnete Peak ≤ 0,90 · FS bleibt | 2.2 |
| Peak im Fenster | sättigende Stufe wird vergessen, die Suche gilt als abgeschlossen | eigene Ergänzung |

Die Grenzen stehen in `TCS3448_GAIN_WINDOW = (0.50, 0.90)`.

**Abweichungen von der Schrift und ihre Gründe:**

- **Ein Schritt pro Zyklus statt einer Schleife aus Messungen.** Die
  Evaluationssoftware misst so lange, bis der Gain passt. Im Gerät würde jede
  zusätzliche Messung die LED noch einmal 220 ms einschalten. Das zählt gegen
  die thermischen Grenzen (vis: höchstens 20 % mittlere Einschaltdauer,
  `LED_MAX_MEAN_DUTY`) und verlängert den Zyklus. Die Suche verteilt sich
  deshalb auf aufeinanderfolgende Zyklen.
- **Positionen statt Indizes.** Halbieren und „halbe Strecke“ beziehen sich auf
  die Position in der Stufenliste, nicht auf den Gain-Index 0 bis 12. Bei drei
  Stufen mit ungleichem Abstand ist das die sinngemäße Übertragung.
- **Wann die gemerkte Sättigung verfällt.** In der Schrift läuft die Suche
  einmal ab. Über viele Zyklen ändert sich aber das Licht. Deshalb wird die
  Sättigungsgrenze vergessen, sobald ein Wert im Fenster liegt.
- **Keine Auto-TINT-Erweiterung** (Abschnitt 2.3). Eine längere Integration
  bräuchte ein größeres `on_ms`, und das ist pro Profil fest und durch den
  thermischen Schutz begrenzt.

**Die Lücke zwischen 0,50 und 0,90 wirkt als Hysterese.** Ein Wert im Fenster
würde auf der nächsthöheren Stufe mindestens auf das Doppelte steigen, also
über 0,90 · FS. Der Gain bleibt deshalb stehen und springt nicht hin und her.

**Schwäche:** Variante 1 reagiert erst nach einer Sättigung. Eine Capture, die
eine plötzliche Aufhellung trifft, geht als gesättigt in den Record.

## Variante 2: Vorhersage aus der dark-Capture

**Quelle:** Für dieses Verfahren habe ich keine Literatur gefunden, es ist ein
eigener Entwurf für diesen Aufbau. Für die dark-Capture selbst und als
Rückfallebene nutzt es die Regeln aus Variante 1.

**Idee:** Eine beleuchtete Capture misst Umgebungslicht plus den Anteil der
LED:

- **Der LED-Anteil ist von Zyklus zu Zyklus stabil.** Er hängt nur von Duty,
  Strom und LED-Temperatur ab.
- **Das Umgebungslicht kann sich schnell ändern**, zum Beispiel durch Wolken
  oder Raumlicht.
- **Die dark-Capture misst genau dieses Umgebungslicht**, und zwar im selben
  Zyklus kurz vor den beleuchteten Captures. Die Spec verlangt pro Zyklus
  mindestens eine dark-Capture; die Vorhersage nimmt für jede beleuchtete
  Capture die jüngste dark-Capture davor, und das Profil `agc_dark` muss mit
  einer beginnen (`run_profile`).

**Vorhersage** für jede Stufe `s` einer beleuchteten Capture, pro Kanal:

```
vorhergesagt(s) = ( dark_raw / Skala(dark) + LED_Anteil ) · Skala(s)
Skala(g)        = Gainfaktor(g) · Integrationszeit(atime, astep)
LED_Anteil      = lit_raw / Skala(lit) − dark_raw / Skala(dark)    aus dem letzten Zyklus, ≥ 0
```

Gewählt wird die höchste Stufe, deren größter vorhergesagter Kanal unter
`TCS3448_GAIN_PREDICT_TARGET = 0,80 · FS` bleibt. Die Normierung durch
`Gain · Integrationszeit` entspricht den „Basic Counts“ aus dem User Guide
des Herstellers [3].

**Begründungen für die Parameter und Sonderfälle:**

- **0,80 statt 0,90:** Eine Vorhersage enthält die Änderung des Lichts seit dem
  letzten Zyklus und die Ungenauigkeit der Nennfaktoren. Der zusätzliche
  Abstand fängt beides auf.
- **Gesättigte dark-Capture → niedrigste Stufe:** Dann füllt das
  Umgebungslicht allein schon den Messbereich, wie hell es genau ist, bleibt
  unbekannt. Für eine beleuchtete Capture darüber ist nur die niedrigste Stufe
  sicher. Bei schwachem Licht regelt Variante 1 die dark-Capture selbst nach
  oben, daher sättigt sie bei einer Aufhellung oft als Erstes. Das wirkt als
  Frühwarnung.
- **Gesättigte beleuchtete Capture → Anteil verwerfen:** Ein gesättigter Wert
  sagt nichts über den LED-Anteil aus. Bis ein neuer gültiger Anteil gemessen
  ist, gilt Variante 1.
- **Erster Zyklus eines Runs:** Es gibt noch keinen Anteil, also gilt Variante 1.

**Erwarteter Vorteil gegenüber Variante 1:** Wird es zwischen zwei Zyklen
heller, wählt Variante 2 den Gain schon im betroffenen Zyklus richtig. Der Test
`test_saturated_dark_puts_the_lit_capture_on_the_lowest_stage` in
[test_gain.py](../tests/test_gain.py) zeigt genau so einen Fall: Variante 1
hätte nir auf 64x gelassen und gesättigt, Variante 2 wählt 16x.

**Annahmen und Grenzen**, die in der Thesis genannt werden sollten:

- Die Counts müssen linear mit Gain und Integrationszeit wachsen. Für die
  Integrationszeit gilt das laut [1, Abschnitt 2.4]. Beim Gain gelten die
  Abweichungen aus der Tabelle oben.
- Der LED-Anteil hängt von der LED-Temperatur ab. Die Spec weist bei `led.*`
  darauf hin, dass die Lichtleistung nicht unabhängig von der Temperatur ist.
  Weil der Anteil jeden Zyklus neu gelernt wird, gleicht sich eine langsame
  Drift aus.
- Der Abstand zwischen dark und der letzten beleuchteten Capture beträgt im
  Profil etwa 0,7 s. Schnellere Änderungen des Lichts erfasst auch Variante 2
  nicht.

## Variante 3: fester Gain

Jede Capture misst mit dem Gain, den das Profil nennt. Im Profil `standard`
ist das 16x für alle vier Captures; vis ist dafür per PWM auf 1/8 gedimmt,
was derselben Belichtung entspricht wie zuvor 2x bei vollem Duty. So zieht
jede dark-Capture ohne Gain-Verhältnis ab. Die erste
dark-Capture misst mit der Integrationszeit der nir-Capture (30 × 4000
Schritte, rund 334 ms je SMUX-Zyklus), dem schwächsten Signal; vor blue und
vis (30 × 600 Schritte) steht eine zweite dark-Capture mit deren
Integrationszeit, so dass keine Capture ihre Referenz skalieren muss.

**Warum der feste Gain als Referenz dient:**

- **Ohne Gain-Wechsel kein Gain-Fehler:** Laut ams wirken sich die
  Abweichungen der Stufen nicht aus, solange eine Messreihe durchgehend mit
  einem Gain misst und Kalibrierung und Messung denselben verwenden
  [1, Abschnitt 2.4]. Variante 3 misst also unabhängig von einer
  Gain-Korrektur richtig.
- **Vergleichsbasis:** Gemessen an Variante 3 lässt sich bewerten, was die
  Regelung bringt (weniger Sättigung, mehr genutzte Auflösung) und was sie
  kostet (Unsicherheit durch die Korrektur, Gain-Wechsel).
- **Kein neues Verfahren:** Es ist das Verhalten aus der Zeit vor der
  Gain-Regelung. Bisherige Runs bleiben damit vergleichbar.

**Schwäche:** Der Messbereich passt nur zu der Lichtsituation, für die das
Profil gemacht ist. Wird es heller, sättigt die Messung, wird es dunkler,
bleibt Auflösung ungenutzt.

## Gain-Korrektur

Für die Varianten 1 und 2 gilt: **Die Auswertung braucht eine Korrektur pro
Kanal für 16x, 64x und 128x.** Das Vorgehen nach [1, Abschnitt 2.4] und
[3]:

1. Stabile Lichtquelle, laut [1] besser mehrere und dann mitteln. Die LEDs
   des Aufbaus mit festem Duty kommen dafür in Frage.
2. Jede Stufe mit gleicher Integrationszeit messen und in Basic Counts
   umrechnen: `Basic = Raw / (Gain · TINT)` [3].
3. Auf eine Bezugsstufe normieren (128x, wie im Datenblatt). Das ergibt einen
   Korrekturfaktor pro Kanal und Stufe, also eine Tabelle mit 3 × 13 Werten.

Die `GAIN_CORRECTION_MATRIX` der RTrobot-Bibliothek ist eine allgemeine Tabelle
und nicht an diesem Exemplar gemessen. Die eigene Messung gehört mit Datum,
Firmware-Version und Sensor-Exemplar in die Thesis.

## Erwogen, nicht umgesetzt

| Ansatz | Quelle | Warum nicht |
|---|---|---|
| Einfache Stufenregel (eine Stufe pro Zyklus mit Hysterese) | – | Ist in Variante 1 enthalten; die direkte Rechnung aus 2.2 erreicht die Zielstufe schneller. |
| Belichtung vor Gain: erst die Integrationszeit, dann der Gain | Patent zur Belichtungsautomatik von Kameras [6]; ams Auto-TINT [1, 2.3] | `on_ms` ist fest und thermisch begrenzt; wechselnde `atime`/`astep` erschweren den Vergleich. |
| Zielwert nahe der Sättigung (85 bis 90 %) | Spektrometer-Software und -Handbücher [7, 8] | Mit dem ams-Fenster (90 %) bereits abgedeckt. |
| HDR: dieselbe Beleuchtung bei zwei Gains, pro Kanal zusammengeführt | Übersicht zu HDR aus mehreren Belichtungen [9] | Doppelte LED-Zeit; die Spec kennt nur einen Gain pro Capture. |
| Kalman-Filter auf log(Intensität) | – | Die dark-Capture misst die Störgröße schon direkt, der Mehrwert wäre gering und schwer zu begründen. |

## Vergleich in der Thesis

Ein Vorschlag, wie sich die drei Varianten vergleichen lassen:

- **Versuchsaufbau:** Die drei Profile wechseln sich in kurzen Runs
  hintereinander ab, unter denselben Lichtbedingungen. Mindestens ein Szenario
  sollte stark wechselndes Umgebungslicht enthalten.
- **Kennzahlen pro Run und Beleuchtung**, alle aus den Records berechenbar:
  - Anteil gesättigter Captures (`sat`)
  - genutzte Auflösung: Median von `max(raw) / FS`
  - Anzahl der Gain-Wechsel pro Stunde
  - Abweichung der korrigierten Basic Counts zwischen den Varianten bei
    gleichem Licht
- **Zuordnung:** `run.cfg.capture.gain_control.mode` und `profile` im
  Start-Record. Jede Capture trägt ihren eigenen `gain`.

## Quellen

1. ams OSRAM: *Auto Gain, Optimization and Correction – AS7343 Evaluation Kit*,
   Application Note AN001051, v1-00, 2022-08-24.
   <https://look.ams-osram.com/m/73a8a546747ad542/original/Auto-Gain-Optimization-and-Correction-AS7343-Evaluation-Kit.pdf>
   (auch <https://www.mouser.com/pdfDocs/AutoGainOptimization.pdf>)
2. ams OSRAM: *TCS3448 14-Channel Multi-Spectral Sensor*, Datasheet DS001121,
   v1-01, 2025-02-06. Tabelle 7 (Gain-Verhältnisse), Abschnitte 10.2.3.2 bis
   10.2.3.5 und 10.2.7.1 (Register).
   <https://look.ams-osram.com/m/1c24b057e65ee61e/original/TCS3448-14-Channel-multi-spectral-sensor.pdf>
   (abgerufen über <https://download.mikroe.com/documents/datasheets/TCS3448_datasheet.pdf>)
3. ams OSRAM: *AS7343 User Guide* UG001009 (Basic Counts, Gain-Korrektur).
   <https://www.mouser.com/datasheet/2/588/AS7343_UG001009_1_02-2932187.pdf>
4. ams OSRAM: AS7341 Datasheet, Register `CFG8` mit `SP_AGC`.
   <https://htmlapp.alldatasheet.com/html-pdf/1830782/OSRAM/AS7341/7373/41/AS7341.html>
5. TAOS/ams: *Ambient Light Sensor Auto-gain Algorithm* (TSL2571).
   <https://www.mouser.lt/pdfDocs/AmbientLightSensorAuto-gainAlgorithm.pdf>
6. US 7015956: *Method of fast automatic exposure or gain control in a MOS
   image sensor*.
   <https://image-ppubs.uspto.gov/dirsearch-public/print/downloadPdf/7015956>
7. CID Bio-Science: *CI-710s Auto Integration Time*.
   <https://knowledgebase.cid-inc.com/ci-710s-auto-integration-time>
8. StellarNet: *BlackComet Quick Start*.
   <https://mmrc.caltech.edu/StellarNet/StellarNet%20Documents/BlackComet%20quick%20start.pdf>
9. *Multi-exposure HDR Imaging: A Review of Pixel-level and Feature-level
   Reconstruction Methods*, arXiv:2608.28674.
   <https://arxiv.org/pdf/2608.28674>

Code: [pico/gain.py](../pico/gain.py), [pico/config.py](../pico/config.py)
(`TCS3448_GAIN_*`), [pico/profiles.py](../pico/profiles.py) (`standard`,
`agc_ams`, `agc_dark`), [tests/test_gain.py](../tests/test_gain.py).

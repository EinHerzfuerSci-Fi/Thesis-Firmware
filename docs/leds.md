# Beleuchtungs-LEDs: `drivers/leds.py`, `run_profile.py`, `capture.py`

## Aufgabe

Jede Spektralmessung braucht eine LED, die eine bekannte Zeit vor dem Start der
Integration an ist und eine bekannte Zeit danach wieder aus. Aus Python heraus
verschieben sich beide Flanken um die Zeit, die der WLAN-Treiber oder der
Garbage Collector den Interpreter festhalten, auf dem Pico 2 W Millisekunden.
Deshalb erzeugt pro LED eine PIO-State-Machine die PWM und zählt Einschwing-
und Haltephase in Hardware. Die Flanken liegen dann dort, wo das Profil es
sagt, und der Duty im Record ist der, den der Pin tatsächlich gefahren hat.

## Hardware

| LED  | GPIO | State Machine | Stufe hinter dem Pin |
|------|------|---------------|----------------------|
| nir  | 16   | PIO0 SM0      | Low-Side-MOSFET mit Vorwiderstand (vorerst direkt am Pin, 150 Ω) |
| blue | 15   | PIO0 SM1      | Low-Side-MOSFET mit Vorwiderstand an 5 V |
| vis  | 18   | PIO0 SM2      | Konstantstromtreiber mit PWM-Eingang, eigene Versorgung |

Die Pins führen nur einen Logikpegel. Das Pad wird auf 12 mA Treiberstufe
gestellt, das Maximum eines RP2350-GPIO; der rp2-Port von MicroPython hat kein
`drive`-Argument, deshalb schreibt `set_drive_12ma()` das Register PADS_BANK0
direkt. PIO0 ist auf dem Pico 2 W frei: Der Wireless-Treiber belegt eine State
Machine auf PIO2, weil das SDK vom höchsten PIO-Block abwärts vergibt.

## PIO-Programm `led_pwm_gate/3`

Pro Capture nimmt ein beleuchteter Kanal fünf Wörter aus seiner FIFO, die
Phasen in zeitlicher Reihenfolge:

1. die PWM-Periode: High-Zyklen in Bit 0 bis 14, in Bit 15 der Pegel der
   Low-Phase (0, oder 1 für einen Duty von 1,0), Low-Zyklen in Bit 16 bis 31,
2. die Lücke (`gap_ms`): State-Machine-Zyklen mit Pin Low vor dem Puls,
   minus eins,
3. die Zahl der PWM-Perioden der Einschwingphase (`settle_ms`), der Puls vor
   der Integration,
4. die Verzögerung (`delay_ms`): Zyklen mit Pin Low nach der Einschwingphase,
   minus eins,
5. die Zahl der PWM-Perioden der Haltephase (`on_ms`), der Puls nach dem
   Start der Integration.

Nach der Verzögerung löst die State Machine ihren IRQ aus, das Signal an die
CPU, die Integration zu starten. Eine Verzögerung von 0 ms legt den IRQ direkt
hinter die Einschwingphase, der Puls läuft in die Integration hinein; eine
längere macht das Capture zu einem *gated* Capture: seine Haltephase hat 0
Perioden, der Pin bleibt Low, und der Sensor integriert nur, was nach dem Puls
nachleuchtet. Nach der Haltephase ist der Pin Low und die State Machine
blockiert auf dem nächsten Wort. Aus ist damit der Ruhezustand in Hardware:
Ein Absturz von Python mitten im Puls lässt keine LED an. Ein `dark`-Capture
sendet nichts; seine Lücke wartet `Leds.wait_settled()` in Python ab, denn
dort darf ein Verzug die Dunkelzeit nur verlängern.

Die dunklen Phasen zählen Zyklen statt Perioden (0,1 µs Auflösung, bis 429 s),
die hellen Perioden, damit ein Puls ganze PWM-Perioden hat; 0 ist überall
erlaubt. Der Pin ist zugleich `set`-, `out`- und `side-set`-Pin: Side-Set
zieht ihn zu Beginn einer dunklen Phase in derselben Instruktion auf Low, die
den Zähler lädt, so passt das Programm mit genau 32 Instruktionen in den
Programmspeicher. Die TX-FIFO ist auf 8 Wörter zusammengelegt (`JOIN_TX`),
damit die fünf Wörter eines Pulses und ein dahinter eingereihter Dauerpuls
den Aufrufer nie blockieren.

Eine Periode ist `pio_hz / pwm_hz` Zyklen lang, bei 10 MHz und 10 kHz also
1000, der Duty hat damit 1000 Stufen. Die Schleife um die beiden Zählschleifen
kostet feste 2 Zyklen High und 6 Zyklen Low, die `pwm_word()` von den Zählern
abzieht. Ein Duty von 1,0 setzt deshalb das Pegelbit, das den Pin auch in der
Low-Phase High hält; weniger als 2 Zyklen High gibt es nicht. Die PWM läuft
frei gegen das Integrationsfenster (`pwm.sync: false` im Info-Record): bei
50 ms Integration liegen 500 Perioden im Fenster, der Fehler durch die
angeschnittenen Randperioden bleibt unter 0,2 %.

`Leds.off()` ist der Notaus: `StateMachine.restart()` lässt die FIFO stehen und
die State Machine würde das nächste Wort sofort abarbeiten, `init()` leert sie.

## Profile `profiles.py`

Der Lauf sagt wann, das Profil wie: Der Start-Befehl der Datenspezifikation
nennt ein Profil per Namen, `null` steht für das Standardprofil. Die Profile
sind Teil des Images, in `profiles.py` eingefroren wie der übrige Code. Damit
deckt der Hash des Images auch die Messparameter ab, und die `cfg` eines Runs
lässt sich auf eine Firmware-Version zurückführen. Ein neues oder geändertes
Profil ist ein neuer Firmware-Build.

`PROFILES` bildet Namen (`^[a-z0-9_]+$`) auf Einstellungen ab, `DEFAULT` nennt
das Standardprofil:

```python
DEFAULT = "standard"

PROFILES = {
    "standard": {
        "sample_interval_s": 5,
        "pwm_hz": 10000,
        "gap_ms": 20,
        "settle_ms": 20,
        "on_ms": 200,
        "captures": [
            {"ill": "dark", "led": {"nir": 0.0, "blue": 0.0, "vis": 0.0},
             "gain": 5, "atime": 29, "astep": 599},
            {"ill": "nir", "led": {"nir": 1.0, "blue": 0.0, "vis": 0.0},
             "gain": 5, "atime": 29, "astep": 599},
            {"ill": "blue", "led": {"nir": 0.0, "blue": 1.0, "vis": 0.0},
             "gain": 11, "atime": 29, "astep": 599,
             "gap_ms": 500, "settle_ms": 200, "delay_ms": 5, "on_ms": 0},
        ],
    },
}
```

Pro Capture: die Beleuchtung `ill`, der Duty-Setpoint je LED, Gain-Index und
die Integrationsregister des Sensors, dazu vier Zeiten in zeitlicher
Reihenfolge der Phasen:

| Feld        | Phase |
|-------------|-------|
| `gap_ms`    | alle LEDs aus, bevor das Capture beginnt; beim `dark`-Capture seine Dunkelzeit |
| `settle_ms` | LED an, vor dem Start der Integration |
| `delay_ms`  | LED wieder aus, vor dem Start der Integration; über 0 ist das Capture *gated* |
| `on_ms`     | LED an, nach dem Start der Integration |

Ein Capture darf jede der vier Zeiten setzen; sonst gelten die Werte des
Profils, und ohne diese die aus `config.py` (`LED_GAP_MS`, `LED_SETTLE_MS`,
`LED_DELAY_MS`, `LED_ON_MS`). Ein `dark`-Capture hat keine LED-Phase: `settle`,
`delay` und `on` sind 0, nur `gap` zählt. Die `cfg` des Run-Start-Records
meldet die Zeiten je Capture (`cfg.capture.captures`, Datenspezifikation
1.0.0, Schema v3), jeder Data-Record je Capture `gated`.

Die Lücke ist die Antwort auf nachleuchtendes Licht: verzögerte
Chlorophyllfluoreszenz, Nachleuchten des Phosphors der weißen LED, Ausläufer
des Konstantstromtreibers. Vor Schema v3 folgte die nächste LED unmittelbar auf
die vorige, und in Dauerlicht-Profilen sah das dark-Capture 20 ms nach dem
Abschalten noch den Rest. Ein *gated* Capture misst dieses Nachleuchten selbst:
Puls (`settle_ms`), LED aus, `delay_ms` warten, dann integrieren. Das Profil
`fluor_blue` nimmt so nach einem gewöhnlichen blauen Capture ein zweites,
gated, mit 1024-fachem Gain.

Beim Laden wird geprüft, sonst gibt es einen `ProfileError` und keinen Run:

- der Name steht in `PROFILES` und passt auf `^[a-z0-9_]+$`,
- mindestens ein `dark`-Capture, und dort alle LEDs auf 0; jede andere
  Beleuchtung mit ihrer LED über 0. Gated Captures zählen nicht als dark. Ein
  Zyklus darf mehrere dark-Captures haben, eines je Gain und Integrationszeit,
  jeweils vor den Captures, die es korrigiert (`standard`: eines für nir,
  eines für blue und vis),
- alle Zeiten ganzzahlig und nicht negativ; ein `dark`-Capture ohne `settle`,
  `delay` und `on`,
- ein beleuchtetes Capture mit `settle_ms` über 0; ohne Verzögerung `on_ms`
  mindestens die Belichtung des Sensors plus 10 ms Marge. Die Belichtung ist
  die Integrationszeit mal der SMUX-Zyklen, im 18-Kanal-Modus also dreimal
  50 ms,
- ein gated Capture mit `on_ms` 0: die LED schaltet nie während einer
  Integration,
- Pulslänge (Einschwingen plus Halten) je LED unter `LED_MAX_ON_MS`,
- mittlerer Duty je LED über das Abtastintervall unter `LED_MAX_MEAN_DUTY`,
  für die 3 W LED 20 %, was ein nackter Star ohne Kühlkörper verträgt,
- alle Captures zusammen (Lücke, Puls, Verzögerung und Belichtung) kürzer als
  das Abtastintervall,
- mit `"steady": true` ein beleuchtetes, nicht gated letztes Capture, dessen
  LEDs für Dauerbetrieb zugelassen sind (`LED_MAX_MEAN_DUTY` 1.0); die Zeit
  bis zum nächsten Zyklus zählt in den mittleren Duty.

### Dauerlicht `steady`

Mit `"steady": true` bleiben die LEDs des letzten Captures nach dem Zyklus an,
bis das erste Capture des nächsten Zyklus sie abschaltet, dessen Lücke dann
zwischen Dauerlicht und Capture liegt. `test_blue` und
`test_nir` (dark, dann die LED) leuchten so durchgehend und sind nur für das
dark-Capture aus. `Leds.sustain()` hängt dafür einen Puls von einem
Abtastintervall Länge hinter den des Captures; die State Machine beendet ihn
selbst, falls die Schleife hängt. `illuminate()`, `off()` und das Ende des
Runs in `app.py` schalten ihn vorher ab. Der `cfg` des Run-Start-Records hat
kein Feld dafür; nur der Profilname zeigt es.

## Zyklus `capture.py`

`Cycle.run()` nimmt jedes Capture des Profils einmal: auf das Ende des vorigen
Pulses warten, die Phasen einreihen, auf den IRQ am Ende der Verzögerung
warten, `TCS3448.start()` mit Gain und Integrationsregistern, auf die Daten
warten (`TCS3448.wait_ready()`: die Belichtung abschlafen, oder mit verdrahtetem
`TCS3448_PIN_INT` die Data-Ready-Flanke des Chips), lesen. Gelesen wird per
ASTATUS-Latch (Datenblatt 10.2.7), danach hält `measure()` die ALS-Engine an,
damit der Chip die Register nicht gruppenweise mit einem vierten SMUX-Zyklus
überschreibt, bevor das nächste `start()` kommt. Bei einem gated Capture ist die LED beim IRQ schon aus. Das
Ergebnis ist die `tcs3448`-Liste eines Data-Records mit `ill`, `gated`,
`led`, `dt`, `gain`,
`atime`, `astep`, `raw`, `sat` und den abgeleiteten Farbwerten. Scheitert ein
Schritt, schneidet `Leds.off()` die LEDs ab und der Zyklus liefert `None`, was
der Record als nicht antwortenden Sensor führt; ein halber Zyklus ginge in der
Auswertung als Messung durch.

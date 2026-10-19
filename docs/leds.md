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

## PIO-Programm `led_pwm_gate/1`

Pro Capture nimmt ein beleuchteter Kanal drei Wörter aus seiner FIFO:

1. die PWM-Periode: High-Zyklen in Bit 0 bis 15, Low-Zyklen in Bit 16 bis 31,
2. die Zahl der PWM-Perioden der Einschwingphase, minus eins,
3. die Zahl der PWM-Perioden der Haltephase, minus eins.

Nach der Einschwingphase löst die State Machine ihren IRQ aus, das Signal an
die CPU, die Integration zu starten. Nach der Haltephase ist der Pin Low und
die State Machine blockiert auf dem nächsten Wort. Aus ist damit der Ruhezustand
in Hardware: Ein Absturz von Python mitten im Puls lässt keine LED an. Ein
`dark`-Capture sendet nichts.

Eine Periode ist `pio_hz / pwm_hz` Zyklen lang, bei 10 MHz und 10 kHz also
1000, der Duty hat damit 1000 Stufen. Die Schleife um die beiden Zählschleifen
kostet feste 3 Zyklen High und 5 Zyklen Low, die `pwm_word()` von den Zählern
abzieht. Ein Duty von 1,0 lässt deshalb eine Lücke von 0,5 µs, die kein
LED-Treiber auflöst; weniger als 3 Zyklen High gibt es nicht. Die PWM läuft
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
        "settle_ms": 20,
        "on_ms": 200,
        "captures": [
            {"ill": "dark", "led": {"nir": 0.0, "blue": 0.0, "vis": 0.0},
             "gain": 5, "atime": 29, "astep": 599},
            {"ill": "nir", "led": {"nir": 1.0, "blue": 0.0, "vis": 0.0},
             "gain": 5, "atime": 29, "astep": 599},
        ],
    },
}
```

Pro Capture: die Beleuchtung `ill`, der Duty-Setpoint je LED, Gain-Index und
die Integrationsregister des Sensors. `settle_ms` und `on_ms` gelten für alle
Captures des Profils und fallen auf `config.py` zurück. Der Info-Record der
Datenspezifikation kennt je einen Wert davon; eine Überschreibung pro Capture
wäre darin nicht sichtbar, deshalb lehnt der Loader sie ab.

Beim Laden wird geprüft, sonst gibt es einen `ProfileError` und keinen Run:

- der Name steht in `PROFILES` und passt auf `^[a-z0-9_]+$`,
- genau ein `dark`-Capture, und dort alle LEDs auf 0; jede andere Beleuchtung
  mit ihrer LED über 0,
- `on_ms` mindestens die Belichtung des Sensors plus 10 ms Marge. Die
  Belichtung ist die Integrationszeit mal der SMUX-Zyklen, im 18-Kanal-Modus
  also dreimal 50 ms,
- Pulslänge (Einschwingen plus Halten) je LED unter `LED_MAX_ON_MS`,
- mittlerer Duty je LED über das Abtastintervall unter `LED_MAX_MEAN_DUTY`,
  für die 3 W LED 20 %, was ein nackter Star ohne Kühlkörper verträgt,
- alle Captures zusammen kürzer als das Abtastintervall,
- kein `settle_ms` oder `on_ms` in einem einzelnen Capture,
- mit `"steady": true` ein beleuchtetes letztes Capture, dessen LEDs für
  Dauerbetrieb zugelassen sind (`LED_MAX_MEAN_DUTY` 1.0); die Zeit bis zum
  nächsten Zyklus zählt in den mittleren Duty.

### Dauerlicht `steady`

Mit `"steady": true` bleiben die LEDs des letzten Captures nach dem Zyklus an,
bis das erste Capture des nächsten Zyklus sie abschaltet. `test_blue` und
`test_nir` (dark, dann die LED) leuchten so durchgehend und sind nur für das
dark-Capture aus. `Leds.sustain()` hängt dafür einen Puls von einem
Abtastintervall Länge hinter den des Captures; die State Machine beendet ihn
selbst, falls die Schleife hängt. `illuminate()`, `off()` und das Ende des
Runs in `app.py` schalten ihn vorher ab. Der `cfg` des Run-Start-Records hat
kein Feld dafür; nur der Profilname zeigt es.

## Zyklus `capture.py`

`Cycle.run()` nimmt jedes Capture des Profils einmal: auf das Ende des vorigen
Pulses warten, beleuchten, auf den Settle-IRQ warten, `TCS3448.start()` mit
Gain und Integrationsregistern, die Belichtung abwarten, lesen. Das Ergebnis
ist die `tcs3448`-Liste eines Data-Records mit `ill`, `led`, `dt`, `gain`,
`atime`, `astep`, `raw`, `sat` und den abgeleiteten Farbwerten. Scheitert ein
Schritt, schneidet `Leds.off()` die LEDs ab und der Zyklus liefert `None`, was
der Record als nicht antwortenden Sensor führt; ein halber Zyklus ginge in der
Auswertung als Messung durch.

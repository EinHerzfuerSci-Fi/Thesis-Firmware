import dht
import machine
import time
import gc
from config import DHT22_PIN_ID


security_sensor = dht.DHT22(machine.Pin(DHT22_PIN_ID))

while True:
    try:
        gc.collect()  # fixed it
        security_sensor.measure()
        temperature = security_sensor.temperature()
        humidity = security_sensor.humidity()
        print(f"Temperatur: {temperature:.1f} °C\n Luftfeuchtigkeit: {humidity:.1f} %")
    except OSError as e:
        print("Security Sensor read error: ", e)
    time.sleep(5)

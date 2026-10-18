import ubinascii
from machine import unique_id

def get_device_id():
    return ubinascii.hexlify(unique_id()).decode("utf-8")

if __name__ == "__main__":
    print("Device id is:", get_device_id())
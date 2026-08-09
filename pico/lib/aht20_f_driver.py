"""
AHT20, AHT21 (humidity and temperature sensors)
MicroPython driver for micro:bit

CREDIT for CRC calculation:
    SOURCE: AHT30 Datasheet, 3.CRCcheck, page 11.
    Function: unsigned char Calc_CRC8()
    Translated from C++
    to MicroPython for the micro:bit.

AUTHOR: fredscave.com
DATE  : 2024/11
VERSION : 1.00
"""

from microbit import i2c, sleep
from micropython import const

ADDR = const(0x38)
CMD_INIT = [0xBE, 0x08, 0x00]
CMD_MEASURE = [0xAC, 0x33, 0x00]
CMD_RESET = const(0xBA)
CRC_INIT = const(0xFF)
CRC_POLY = const(0x31)


class AHT20:
    """
    Represents a driver for interfacing with the AHT20 humidity and temperature sensor.

    The AHT20 class provides methods to initialize the sensor, read its status, retrieve
    humidity and temperature measurements, and perform other operations such as reset.
    The class handles I2C communication with the sensor and includes checksum validation
    to ensure data integrity during communication.

    :ivar addr: The I2C address of the sensor.
    :type addr: int
    :ivar IsCalibrated: Indicates whether the sensor is calibrated.
    :type IsCalibrated: bool
    :ivar IsChecksum: Indicates whether checksum validation is enabled and successful.
    :type IsChecksum: bool
    """

    def __init__(self, addr=ADDR):
        sleep(100)
        self.addr = addr
        self.IsChecksum = False
        self.Initialise()
        sleep(10)
        self.IsCalibrated = self.Read_Status() & 0b00001000

    def Initialise(self):
        """
        Initializes the device using the I2C communication interface.

        This method sends an initialization command to the device at the
        specified I2C address using the I2C protocol to prepare the device
        for operation.

        :return: None
        """
        i2c.write(self.addr, bytearray(CMD_INIT))

    def Read_Status(self):
        """
        Reads the status from an I2C address.

        This method communicates with an I2C device to read a single byte of
        status data from the specified address.

        :return: The first byte of the buffer read from the I2C device.
        :rtype: int
        """
        buf = i2c.read(self.addr, 1)
        return buf[0]

    def Is_Calibrated(self):
        """
        Check if the system is calibrated.

        This method evaluates whether the system is in a calibrated state.

        :return: True if the system is calibrated, False otherwise.
        :rtype: bool
        """
        return bool(self.IsCalibrated)

    def Is_Checksum(self):
        """
        Determines whether checksum validation is enabled.

        This method checks the value of the `IsChecksum` attribute and returns its
        current status.

        :return: The current status of checksum validation.
        :rtype: bool
        """
        return self.IsChecksum

    def Read(self):
        """
        Reads sensor data by initiating a measurement, waiting for the measurement
        cycle to complete, and then retrieving and converting the measurement data.

        This method writes a command to start the sensor measurement process, waits
        for the sensor to complete the measurement cycle, reads the raw data, and
        processes it to return meaningful measurements.

        :return: The processed measurement data
        :rtype: Any
        """
        i2c.write(self.addr, bytearray(CMD_MEASURE))
        sleep(80)
        busy = True
        while busy:
            # buf = i2c.read(self.addr, 1)
            sleep(10)
            busy = self.Read_Status() & 0b10000000
        buf = i2c.read(self.addr, 7)
        measurements = self._Convert(buf)
        return measurements

    def T(self):
        """
        Retrieves temperature data from the measurement readings and returns it rounded
        to one decimal place.

        :return: The rounded temperature value as a float.
        :rtype: float
        """
        measurements = self.Read()
        return round(measurements[1], 1)

    def RH(self):
        """
        Calculates and returns the relative humidity (RH) value from
        sensor measurements. The humidity value is rounded to the
        nearest integer before being returned.

        :return: The calculated relative humidity value as an integer.
        :rtype: int
        """
        measurements = self.Read()
        return int(measurements[0] + 0.5)

    def Reset(self):
        """
        Resets the device by sending the reset command and waiting for it to complete.

        This method writes the reset command to the device's I2C address and waits for
        20 milliseconds to ensure the reset is processed.

        :return: None
        """
        i2c.write(self.addr, bytes([CMD_RESET]))
        sleep(20)

    def _Convert(self, buf):
        RawRH = ((buf[1] << 16) | (buf[2] << 8) | buf[3]) >> 4
        RH = RawRH * 100 / 0x100000
        RawT = ((buf[3] & 0x0F) << 16) | (buf[4] << 8) | buf[5]
        T = ((RawT * 200) / 0x100000) - 50
        self.IsChecksum = self._Compare_Checksum(buf)
        return (RH, T, self.IsChecksum)

    def _Compare_Checksum(self, buf):
        check = bytearray(1)
        check[0] = CRC_INIT
        for byte in buf[:6]:
            check[0] ^= byte
            for x in range(8):
                if check[0] & 0b10000000:
                    check[0] = (check[0] << 1) ^ CRC_POLY
                else:
                    check[0] = check[0] << 1
        return check[0] == buf[6]

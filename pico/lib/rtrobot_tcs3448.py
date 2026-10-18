#!/usr/bin/env python3
"""
# rtrobot_tcs3448.py
# Copyright (c) 2012 - 2025 RTrobot Inc.
#
# Unless otherwise stated, the use of this software is subject to the following conditions:
# 1. Any form of redistribution must include the original copyright notice and the following disclaimer.
# 2. Not for commercial use without explicit written permission, including but not limited to sales, licensing, or commercial support.
# 3. Any modifications to this software must be clearly marked with attribution and documented in the modified files.
# 4. If modifications are made, they must be clearly indicated in the modified files.
# 5. Without explicit written permission, the names of the authors or original contributors may not be used to endorse or promote derived products.
#
# This software is provided "as is," without any warranties of any kind, express or implied, including but not limited to the warranties of merchantability or fitness for a particular purpose.
# The authors are not liable for any direct, indirect, incidental, special, exemplary, or consequential damages arising in any way out of the use of this software.
"""

import time
import array
import math

# MODIFIED 2026-08-10, Julius Tim Welscheit: fcntl is a CPython/Linux module and
# does not exist on MicroPython, where importing it would fail before any class
# in this file is reachable. The import is guarded so the register logic below
# stays usable; the /dev/i2c transport in __init__ and the two _rtrobot_i2c_*
# methods are overridden by tcs3448_driver._TCS3448Device, which never touches
# fcntl. This guard is the only change to the file as shipped by RTrobot.
try:
    import fcntl
except ImportError:
    fcntl = None

I2C_SLAVE = 0x0703

# Helper data classes to represent C structs
class TCS3448Status:
    def __init__(self):
        # From STATUS Register (0x93)
        self.als_or_flicker_saturation = False
        self.als_interrupt_triggered = False
        self.fifo_interrupt_triggered = False
        self.system_interrupt_triggered = False
        # From STATUS2 Register (0x90)
        self.als_measurement_valid = False
        self.digital_saturation = False
        self.analog_saturation = False
        self.flicker_analog_saturation = False
        self.flicker_digital_saturation = False
        # From STATUS3 Register (0x91)
        self.als_interrupt_high = False
        self.als_interrupt_low = False
        # From STATUS4 Register (0xBC)
        self.fifo_overflow = False
        self.over_temperature = False
        self.flicker_trigger_error = False
        self.als_trigger_error = False
        self.is_in_sleep_after_interrupt = False
        self.is_initializing = False
        # From STATUS5 Register (0xBB)
        self.flicker_status_changed = False
        self.smux_command_finished = False
        # From FD_STATUS Register (0xE3)
        self.flicker_measurement_valid = False
        self.flicker_saturation_detected = False
        self.flicker_120hz_valid = False
        self.flicker_100hz_valid = False
        self.is_flickering_at_120hz = False
        self.is_flickering_at_100hz = False
        # Raw register values
        self.raw_status = 0
        self.raw_status2 = 0
        self.raw_status3 = 0
        self.raw_status4 = 0
        self.raw_status5 = 0
        self.raw_fd_status = 0

class TCS3448FifoConfig:
    def __init__(self, store_astatus=False, store_flicker=False, store_ch0=False,
                 store_ch1=False, store_ch2=False, store_ch3=False,
                 store_ch4=False, store_ch5=False):
        self.store_astatus = store_astatus
        self.store_flicker = store_flicker
        self.store_ch0 = store_ch0
        self.store_ch1 = store_ch1
        self.store_ch2 = store_ch2
        self.store_ch3 = store_ch3
        self.store_ch4 = store_ch4
        self.store_ch5 = store_ch5

class TCS3448Data:
    def __init__(self):
        # Raw 16-bit ADC counts
        self.f1, self.f2, self.f3, self.f4, self.f5, self.f6, self.f7, self.f8 = (0,) * 8
        self.fz, self.fy, self.fxl, self.nir = (0,) * 4
        self.vis_1, self.vis_2, self.vis_3 = (0,) * 3
        self.flicker_data = 0
        # Calculated values
        self.cct = 0.0
        self.lux = 0.0
        self.x, self.y, self.z = 0.0, 0.0, 0.0
        self.cie_x = 0.0
        self.cie_y = 0.0

class TCS3448:
    # I2C address of the TCS3448 sensor.
    TCS3448_I2C_ADDRESS = 0x59

    # --- Register Map ---
    # Register Bank 1 (REG_BANK = 1)
    REG_AUXID = 0x58
    REG_REVID = 0x59
    REG_ID = 0x5A
    REG_CFG_10 = 0x65
    REG_CFG_12 = 0x66
    REG_GPIO = 0x6B
    # Register Bank 0 (REG_BANK = 0)
    REG_ENABLE = 0x80
    REG_ATIME = 0x81
    REG_WTIME = 0x83
    REG_ALS_TH_L_LSB = 0x84
    REG_ALS_TH_L_MSB = 0x85
    REG_ALS_TH_H_LSB = 0x86
    REG_ALS_TH_H_MSB = 0x87
    REG_STATUS = 0x93
    REG_ASTATUS = 0x94
    REG_ADATA0_L = 0x95
    REG_ADATA17_H = 0xB8
    REG_STATUS_2 = 0x90
    REG_STATUS_3 = 0x91
    REG_STATUS_5 = 0xBB
    REG_STATUS_4 = 0xBC
    REG_CFG_0 = 0xBF
    REG_CFG_1 = 0xC6
    REG_CFG_3 = 0xC7
    REG_CFG_6 = 0xF5
    REG_CFG_8 = 0xC9
    REG_CFG_9 = 0xCA
    REG_PERS = 0xCF
    REG_ASTEP = 0xD4
    REG_CFG_20 = 0xD6
    REG_LED = 0xCD
    REG_AGC_GAIN_MAX = 0xD7
    REG_AZ_CONFIG = 0xDE
    REG_FD_TIME_1 = 0xE0
    REG_FD_TIME_2 = 0xE2
    REG_FD_CFG_0 = 0xDF
    REG_FD_STATUS = 0xE3
    REG_INTENAB = 0xF9
    REG_CONTROL = 0xFA
    REG_FIFO_MAP = 0xFC
    REG_FIFO_LVL = 0xFD
    REG_FDATA = 0xFE

    # --- Public Macros and Definitions ---
    RTROBOT_ENABLE = 1
    RTROBOT_DISABLE = 0

    # Defines for enabling/disabling specific interrupt sources.
    INTENAB_MODE_ASIEN = 7
    INTENAB_MODE_ALS_IEN = 3
    INTENAB_MODE_FIEN = 2
    INTENAB_MODE_SIEN = 0

    # Defines for setting the main operating modes of the sensor.
    OPERAT_MODE_FDEN = (1 << 6)
    OPERAT_MODE_SMUXEN = (1 << 4)
    OPERAT_MODE_WEN = (1 << 3)
    OPERAT_MODE_ALS_EN = (1 << 1)
    OPERAT_MODE_PON = (1 << 0)

    # Defines for available ALS gain settings.
    GAIN_X0_5 = 0
    GAIN_X1 = 1
    GAIN_X2 = 2
    GAIN_X4 = 3
    GAIN_X8 = 4
    GAIN_X16 = 5
    GAIN_X32 = 6
    GAIN_X64 = 7
    GAIN_X128 = 8
    GAIN_X256 = 9
    GAIN_X512 = 10
    GAIN_X1024 = 11
    GAIN_X2048 = 12

    # Defines for automatic channel sequencing (SMUX) modes.
    AUTO_SMUX_MODE_6_CHAN = 0
    AUTO_SMUX_MODE_12_CHAN = 2
    AUTO_SMUX_MODE_18_CHAN = 3

    # --- Calibration Data ---
    GAIN_CORRECTION_MATRIX = (
        (1.149, 1.100, 1.060, 1.070, 1.063, 1.051, 1.062, 1.056, 1.049, 1.040, 1.080, 1.038, 1.065),
        (1.090, 1.128, 1.064, 1.071, 1.063, 1.050, 1.068, 1.055, 1.047, 1.039, 1.075, 1.038, 1.085),
        (1.083, 1.086, 1.062, 1.070, 1.062, 1.049, 1.057, 1.053, 1.045, 1.038, 1.063, 1.037, 1.069),
        (1.059, 1.068, 1.056, 1.066, 1.058, 1.046, 1.051, 1.051, 1.044, 1.036, 1.059, 1.035, 1.053),
        (1.100, 1.109, 1.096, 1.108, 1.099, 1.089, 1.091, 1.092, 1.082, 1.078, 1.100, 1.076, 1.088),
        (1.099, 1.109, 1.096, 1.108, 1.099, 1.089, 1.091, 1.092, 1.082, 1.078, 1.100, 1.075, 1.087),
        (1.088, 1.096, 1.085, 1.097, 1.087, 1.078, 1.079, 1.080, 1.071, 1.067, 1.087, 1.064, 1.076),
        (1.083, 1.091, 1.078, 1.090, 1.079, 1.072, 1.072, 1.073, 1.064, 1.062, 1.080, 1.057, 1.069),
        (1.076, 1.084, 1.072, 1.085, 1.074, 1.066, 1.062, 1.067, 1.055, 1.056, 1.074, 1.051, 1.061),
        (1.067, 1.074, 1.063, 1.075, 1.064, 1.059, 1.055, 1.058, 1.049, 1.051, 1.064, 1.044, 1.053),
        (1.000, 1.000, 1.000, 1.000, 1.000, 1.000, 1.000, 1.000, 1.000, 1.000, 1.000, 1.000, 1.000),
        (1.033303799, 1.034763846, 1.029855028, 1.036911191, 0.988150555, 1.029003533, 1.021363211, 0.987620863, 1.021713366, 1.040108258, 0.987417711, 1.019481392, 0.987270087),
        (0.986859134, 0.980877244, 0.946976891, 0.985535329, 0.926243932, 0.959814770, 1.007963878, 0.942685213, 1.007630558, 1.025459975, 0.928696260, 1.001296630, 1.041275210)
    )
    CORRECTION_FACTOR = (1.0, 1.0, 1.0, 1.0, 1.0, 1.0, 1.0, 1.0, 1.0, 1.0, 1.0, 1.0, 1.0)
    OFFSET = (0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0)
    XYZ_CONVERSION_MATRIX = (
        (0.51008469, 0.25188446, 1.48497308),
        (1.70279700, 0.44736992, 6.76657847),
        (2.99695431, 1.34363309, 14.79729231),
        (2.13918056, 1.56570601, 11.85907489),
        (1.57801880, 8.20791291, 2.89969381),
        (10.66038855, 14.27985823, 1.86158334),
        (0.00000000, 0.00000000, -0.00000000),
        (13.66798389, 11.69684981, 0.33849176),
        (11.13950275, 5.31733250, 0.17942431),
        (2.43641207, 1.22424397, 0.10951509),
        (0.15333458, 0.12389889, 0.13886752),
        (-0.07564432, -0.31910390, 7.14649460),
        (0.00000000, 0.00000000, 0.00000000),
    )
    LUX_CORRECTION_FACTOR = 683.0

    def __init__(self, i2c_no=1, i2c_addr=TCS3448_I2C_ADDRESS):
        self.RTrobot_i2c_rb = open(f"/dev/i2c-{i2c_no}", "rb", buffering=0)
        self.RTrobot_i2c_wb = open(f"/dev/i2c-{i2c_no}", "wb", buffering=0)
        fcntl.ioctl(self.RTrobot_i2c_rb, I2C_SLAVE, i2c_addr)
        fcntl.ioctl(self.RTrobot_i2c_wb, I2C_SLAVE, i2c_addr)

        # Mirroring rtrobot_tcs3448_dev_t members
        self.operate_mode = 0
        self.wen_mode = False
        self.wait_time = 0
        self.adc_time = 0
        self.adc_step = 0
        self.flicker_time = 0
        self.flicker_gain = 0
        self.als_gain = 0
        self.smux_mode = self.AUTO_SMUX_MODE_6_CHAN
        self.adc_fullscale = 0
        self.integration_time_ms = 0.0
        self.als_gain_multiplier = 0.0

    def _modify_bit(self, current_value, bit_position, state):
        mask = (1 << bit_position)
        if state == 1:
            return current_value | mask
        return current_value & (~mask)

    def init(self, dev_config):
        """
        Initializes the TCS3448 sensor.
        This function checks for the sensor's presence, performs a software
        reset, and applies the initial configuration provided.
        """
        if not self.get_id():
            return False
        
        # Store config internally
        self.operate_mode = dev_config.get('operate_mode', 0)
        self.wen_mode = dev_config.get('wen_mode', False)
        self.wait_time = dev_config.get('wait_time', 0)
        self.adc_time = dev_config.get('adc_time', 0)
        self.adc_step = dev_config.get('adc_step', 0)
        self.flicker_time = dev_config.get('flicker_time', 0)
        self.flicker_gain = dev_config.get('flicker_gain', 0)
        self.als_gain = dev_config.get('als_gain', 0)
        self.smux_mode = dev_config.get('smux_mode', self.AUTO_SMUX_MODE_6_CHAN)

        self.software_reset()
        
        self.config_flicker_engine()
        self.set_als_integration()
        self.set_als_gain()
        self.set_smux_mode()
        self.set_operate_mode()

        return True

    def get_id(self):
        """
        Checks if the TCS3448 sensor is connected and responsive.
        """
        self.set_config_mode(self.RTROBOT_ENABLE)
        rev_data = self._rtrobot_i2c_read(self.REG_AUXID, 3)
        self.set_config_mode(self.RTROBOT_DISABLE)
        return rev_data[2] == 0x81

    def software_reset(self):
        """
        Performs a software reset on the sensor.
        """
        send_data = 0x08
        self._rtrobot_i2c_write([self.REG_CONTROL, send_data])
        time.sleep(0.002)

    def set_config_mode(self, value):
        """
        Switches between register banks.
        """
        send_data = self._rtrobot_i2c_read(self.REG_CFG_0, 1)[0]
        send_data = self._modify_bit(send_data, 4, value)
        self._rtrobot_i2c_write([self.REG_CFG_0, send_data])

    def set_als_integration(self):
        """
        Sets the ALS (Ambient Light Sensing) integration time based on instance variables.
        """
        fullscale = (self.adc_time + 1) * (self.adc_step + 1)
        self.adc_fullscale = min(fullscale, 65535)
        self.integration_time_ms = fullscale * 2.78 / 1000.0

        astep_bytes = [(self.adc_step & 0xFF), (self.adc_step >> 8) & 0xFF]

        self._rtrobot_i2c_write([self.REG_ATIME, self.adc_time])
        self._rtrobot_i2c_write([self.REG_ASTEP, astep_bytes[0], astep_bytes[1]])

    def set_als_gain(self):
        """
        Sets the analog gain for the ALS channels based on instance variable `als_gain`.
        """
        gain_map = {
            self.GAIN_X0_5: 0.5, self.GAIN_X1: 1.0, self.GAIN_X2: 2.0, self.GAIN_X4: 4.0,
            self.GAIN_X8: 8.0, self.GAIN_X16: 16.0, self.GAIN_X32: 32.0, self.GAIN_X64: 64.0,
            self.GAIN_X128: 128.0, self.GAIN_X256: 256.0, self.GAIN_X512: 512.0,
            self.GAIN_X1024: 1024.0, self.GAIN_X2048: 2048.0
        }
        self.als_gain_multiplier = gain_map.get(self.als_gain, 1.0)
        self._rtrobot_i2c_write([self.REG_CFG_1, self.als_gain])

    def config_flicker_engine(self):
        """
        Configures the flicker detection engine based on instance variables.
        """
        if self.flicker_time > 0x07FF or self.flicker_gain > self.GAIN_X2048:
            return -1

        fd_time1_data = self.flicker_time & 0xFF
        time_high_3bits = (self.flicker_time >> 8) & 0x07
        gain_shifted = self.flicker_gain << 3
        fd_time2_data = gain_shifted | time_high_3bits

        self._rtrobot_i2c_write([self.REG_FD_TIME_1, fd_time1_data])
        self._rtrobot_i2c_write([self.REG_FD_TIME_2, fd_time2_data])
        return 0

    def set_operate_mode(self):
        """
        Sets the main operating mode of the sensor from instance variables.
        """
        if self.wen_mode:
            self._rtrobot_i2c_write([self.REG_WTIME, self.wait_time])
        self._rtrobot_i2c_write([self.REG_ENABLE, self.operate_mode])

    def set_low_power_mode(self, state):
        """
        Enables or disables the low power idle mode.
        """
        if state:
            send_data = self.OPERAT_MODE_PON
            self._rtrobot_i2c_write([self.REG_ENABLE, send_data])
            send_data = 1 << 5
            self._rtrobot_i2c_write([self.REG_CFG_0, send_data])
        else:
            send_data = 0x00
            self._rtrobot_i2c_write([self.REG_CFG_0, send_data])
            self._rtrobot_i2c_write([self.REG_ENABLE, self.operate_mode])
            
    def set_interrupt_channels(self, channels, max_val, min_val, count):
        """
        Configures the ALS threshold interrupt.
        """
        if count > 15 or max_val <= min_val or channels > 5:
            return -1
        
        send_data = [min_val & 0xFF, (min_val >> 8) & 0xFF, max_val & 0xFF, (max_val >> 8) & 0xFF]
        self._rtrobot_i2c_write([self.REG_ALS_TH_L_LSB] + send_data)
        
        self._rtrobot_i2c_write([self.REG_PERS, count])
        
        self.set_config_mode(self.RTROBOT_ENABLE)
        self._rtrobot_i2c_write([self.REG_CFG_12, channels])
        self.set_config_mode(self.RTROBOT_DISABLE)

        self.set_interrupt_mode(self.INTENAB_MODE_ALS_IEN, self.RTROBOT_ENABLE)
        return 0
        
    def set_interrupt_flicker(self, state):
        """
        Enables or disables the system interrupt for flicker status changes.
        """
        self.set_config_mode(self.RTROBOT_DISABLE)
        if state:
            self._rtrobot_i2c_write([self.REG_CFG_9, 0x40])
            self.set_interrupt_mode(self.INTENAB_MODE_SIEN, self.RTROBOT_ENABLE)
        else:
            self._rtrobot_i2c_write([self.REG_CFG_9, 0x00])

    def set_interrupt_mode(self, mode, status):
        """
        Enables or disables a specific interrupt source in the INTENAB register.
        """
        self.set_config_mode(self.RTROBOT_DISABLE)
        send_data = self._rtrobot_i2c_read(self.REG_INTENAB, 1)[0]
        send_data = self._modify_bit(send_data, mode, status)
        self._rtrobot_i2c_write([self.REG_INTENAB, send_data])
        
    def set_led(self, enable, value):
        """
        Controls the external LED driver.
        """
        send_data = value & 0x7F
        send_data = self._modify_bit(send_data, 7, enable)
        self._rtrobot_i2c_write([self.REG_LED, send_data])

    def set_gpio_as_input(self, inverted):
        gpio_config = (1 << 2) | ((1 << 3) if inverted else 0)
        self.set_config_mode(self.RTROBOT_ENABLE)
        self._rtrobot_i2c_write([self.REG_GPIO, gpio_config])
        self.set_config_mode(self.RTROBOT_DISABLE)

    def set_gpio_as_output(self, inverted):
        gpio_config = (1 << 1) | ((1 << 3) if inverted else 0)
        self.set_config_mode(self.RTROBOT_ENABLE)
        self._rtrobot_i2c_write([self.REG_GPIO, gpio_config])
        self.set_config_mode(self.RTROBOT_DISABLE)
        
    def set_gpio_output_level(self, level):
        self.set_config_mode(self.RTROBOT_ENABLE)
        send_data = self._rtrobot_i2c_read(self.REG_GPIO, 1)[0]
        send_data = self._modify_bit(send_data, 1, level)
        self._rtrobot_i2c_write([self.REG_GPIO, send_data])
        self.set_config_mode(self.RTROBOT_DISABLE)
        
    def get_gpio_input(self):
        self.set_config_mode(self.RTROBOT_ENABLE)
        rev_data = self._rtrobot_i2c_read(self.REG_GPIO, 1)[0]
        self.set_config_mode(self.RTROBOT_DISABLE)
        return rev_data & 0x01

    def set_smux_mode(self):
        """
        Sets the automatic channel measurement mode (SMUX) from instance variable.
        """
        value = self._rtrobot_i2c_read(self.REG_CFG_20, 1)[0]
        value &= 0x9F
        value |= (self.smux_mode << 5)
        self._rtrobot_i2c_write([self.REG_CFG_20, value])

    def set_autozero_freq(self, freq_val):
        self._rtrobot_i2c_write([self.REG_AZ_CONFIG, freq_val])

    def set_autozero(self):
        original_enable_state = self._rtrobot_i2c_read(self.REG_ENABLE, 1)[0]
        temp_enable = original_enable_state & ~(1 << 1)
        self._rtrobot_i2c_write([self.REG_ENABLE, temp_enable])

        control_reg = self._rtrobot_i2c_read(self.REG_CONTROL, 1)[0]
        control_reg = self._modify_bit(control_reg, 2, 1)
        self._rtrobot_i2c_write([self.REG_CONTROL, control_reg])
        
        time.sleep(0.015)
        
        self._rtrobot_i2c_write([self.REG_ENABLE, original_enable_state])

    def get_status(self):
        """
        Reads and decodes all status registers from the sensor.
        """
        status_data = TCS3448Status()
        self.set_config_mode(self.RTROBOT_DISABLE)
        
        status_data.raw_status = self._rtrobot_i2c_read(self.REG_STATUS, 1)[0]
        status_data.raw_status2 = self._rtrobot_i2c_read(self.REG_STATUS_2, 1)[0]
        status_data.raw_status3 = self._rtrobot_i2c_read(self.REG_STATUS_3, 1)[0]
        status_data.raw_status5 = self._rtrobot_i2c_read(self.REG_STATUS_5, 1)[0]
        status_data.raw_status4 = self._rtrobot_i2c_read(self.REG_STATUS_4, 1)[0]
        status_data.raw_fd_status = self._rtrobot_i2c_read(self.REG_FD_STATUS, 1)[0]

        status_data.als_or_flicker_saturation = (status_data.raw_status >> 7) & 1
        status_data.als_interrupt_triggered = (status_data.raw_status >> 3) & 1
        status_data.fifo_interrupt_triggered = (status_data.raw_status >> 2) & 1
        status_data.system_interrupt_triggered = (status_data.raw_status >> 0) & 1
        status_data.als_measurement_valid = (status_data.raw_status2 >> 6) & 1
        status_data.digital_saturation = (status_data.raw_status2 >> 4) & 1
        status_data.analog_saturation = (status_data.raw_status2 >> 3) & 1
        status_data.flicker_analog_saturation = (status_data.raw_status2 >> 1) & 1
        status_data.flicker_digital_saturation = (status_data.raw_status2 >> 0) & 1
        status_data.als_interrupt_high = (status_data.raw_status3 >> 5) & 1
        status_data.als_interrupt_low = (status_data.raw_status3 >> 4) & 1
        status_data.fifo_overflow = (status_data.raw_status4 >> 7) & 1
        status_data.over_temperature = (status_data.raw_status4 >> 5) & 1
        status_data.flicker_trigger_error = (status_data.raw_status4 >> 4) & 1
        status_data.als_trigger_error = (status_data.raw_status4 >> 2) & 1
        status_data.is_in_sleep_after_interrupt = (status_data.raw_status4 >> 1) & 1
        status_data.is_initializing = (status_data.raw_status4 >> 0) & 1
        status_data.flicker_status_changed = (status_data.raw_status5 >> 3) & 1
        status_data.smux_command_finished = (status_data.raw_status5 >> 2) & 1
        status_data.flicker_measurement_valid = (status_data.raw_fd_status >> 5) & 1
        status_data.flicker_saturation_detected = (status_data.raw_fd_status >> 4) & 1
        status_data.flicker_120hz_valid = (status_data.raw_fd_status >> 3) & 1
        status_data.flicker_100hz_valid = (status_data.raw_fd_status >> 2) & 1
        status_data.is_flickering_at_120hz = (status_data.raw_fd_status >> 1) & 1
        status_data.is_flickering_at_100hz = (status_data.raw_fd_status >> 0) & 1
        
        return status_data

    def read_all_channels(self):
        """
        Reads all available spectral channel data based on the current SMUX mode.
        """
        status2_val = self._rtrobot_i2c_read(self.REG_STATUS_2, 1)[0]
        if not ((status2_val >> 6) & 1):
            return None # Data not valid/ready

        raw_data_buffer = self._rtrobot_i2c_read(self.REG_ADATA0_L, 36)
        data = TCS3448Data()

        def get_16bit(buf, i):
            return (buf[i*2+1] << 8) | buf[i*2]

        if self.smux_mode in [self.AUTO_SMUX_MODE_6_CHAN, self.AUTO_SMUX_MODE_12_CHAN, self.AUTO_SMUX_MODE_18_CHAN]:
            data.fz = get_16bit(raw_data_buffer, 0)
            data.fy = get_16bit(raw_data_buffer, 1)
            data.fxl = get_16bit(raw_data_buffer, 2)
            data.nir = get_16bit(raw_data_buffer, 3)
            data.vis_1 = get_16bit(raw_data_buffer, 4)
        
        if self.smux_mode in [self.AUTO_SMUX_MODE_12_CHAN, self.AUTO_SMUX_MODE_18_CHAN]:
            data.f2 = get_16bit(raw_data_buffer, 6)
            data.f3 = get_16bit(raw_data_buffer, 7)
            data.f4 = get_16bit(raw_data_buffer, 8)
            data.f6 = get_16bit(raw_data_buffer, 9)
            data.vis_2 = get_16bit(raw_data_buffer, 10)
            
        if self.smux_mode == self.AUTO_SMUX_MODE_18_CHAN:
            data.f1 = get_16bit(raw_data_buffer, 12)
            data.f7 = get_16bit(raw_data_buffer, 13)
            data.f8 = get_16bit(raw_data_buffer, 14)
            data.f5 = get_16bit(raw_data_buffer, 15)
            data.vis_3 = get_16bit(raw_data_buffer, 16)
        
        return data

    def calculate_cct_lux(self, data):
        """
        Calculates CCT, LUX, and CIE values from a raw sensor data object.
        The results are written back into the provided data object.
        """
        raw_counts = [
            data.f1, data.f2, data.fz, data.f3, data.f4, data.fy, data.f5,
            data.fxl, data.f6, data.f7, data.f8, data.nir, data.vis_1
        ]
        
        corrected_counts = [0.0] * 13
        for i in range(13):
            basic_count = 0.0
            if self.als_gain_multiplier > 0.0 and self.integration_time_ms > 0.0:
                basic_count = raw_counts[i] / (self.als_gain_multiplier * self.integration_time_ms)
            
            gain_correction = self.GAIN_CORRECTION_MATRIX[self.als_gain][i]
            corrected_counts[i] = basic_count * gain_correction * self.CORRECTION_FACTOR[i] - self.OFFSET[i]
            
        data.x = sum(corrected_counts[i] * self.XYZ_CONVERSION_MATRIX[i][0] for i in range(13))
        data.y = sum(corrected_counts[i] * self.XYZ_CONVERSION_MATRIX[i][1] for i in range(13))
        data.z = sum(corrected_counts[i] * self.XYZ_CONVERSION_MATRIX[i][2] for i in range(13))
        
        data.lux = data.y * self.LUX_CORRECTION_FACTOR
        
        n_denominator = (data.y - 0.1858)
        if abs(n_denominator) < 1e-9:
            data.cct = 0.0
        else:
            n = (data.x - 0.3320) / n_denominator
            data.cct = -449.0 * (n**3) + 3525.0 * (n**2) - 6823.3 * n + 5520.33

        if not (1000 <= data.cct <= 20000):
            data.cct = 0.0
        
        sum_xyz = data.x + data.y + data.z
        if sum_xyz > 0:
            data.cie_x = data.x / sum_xyz
            data.cie_y = data.y / sum_xyz
        else:
            data.cie_x, data.cie_y = 0.0, 0.0
        
        return data

    # --- FIFO Functions ---
    def fifo_config(self, config):
        """
        Configures which data channels are stored in the FIFO buffer.
        """
        fifo_map_val = 0
        if config.store_astatus: fifo_map_val |= (1 << 0)
        if config.store_ch0: fifo_map_val |= (1 << 1)
        if config.store_ch1: fifo_map_val |= (1 << 2)
        if config.store_ch2: fifo_map_val |= (1 << 3)
        if config.store_ch3: fifo_map_val |= (1 << 4)
        if config.store_ch4: fifo_map_val |= (1 << 5)
        if config.store_ch5: fifo_map_val |= (1 << 6)
        self._rtrobot_i2c_write([self.REG_FIFO_MAP, fifo_map_val])
        
        fifo_cfg0_val = self._rtrobot_i2c_read(self.REG_FD_CFG_0, 1)[0]
        fifo_cfg0_val = self._modify_bit(fifo_cfg0_val, 7, 1 if config.store_flicker else 0)
        self._rtrobot_i2c_write([self.REG_FD_CFG_0, fifo_cfg0_val])
        
    def fifo_clear(self):
        """
        Clears all data from the FIFO buffer.
        """
        control_val = self._rtrobot_i2c_read(self.REG_CONTROL, 1)[0]
        control_val = self._modify_bit(control_val, 1, 1)
        self._rtrobot_i2c_write([self.REG_CONTROL, control_val])

    def fifo_set_interrupt(self, threshold, enable):
        """
        Configures and enables/disables the FIFO level interrupt.
        """
        threshold_map = {1: 0, 4: 1, 8: 2, 16: 3}
        fifo_th_val = threshold_map.get(threshold, 2) # Default to 8
        
        cfg8_val = self._rtrobot_i2c_read(self.REG_CFG_8, 1)[0]
        cfg8_val &= 0x3F
        cfg8_val |= (fifo_th_val << 6)
        self._rtrobot_i2c_write([self.REG_CFG_8, cfg8_val])
        
        self.set_interrupt_mode(self.INTENAB_MODE_FIEN, self.RTROBOT_ENABLE if enable else self.RTROBOT_DISABLE)

    def fifo_get_level(self):
        """
        Gets the number of unread entries currently in the FIFO buffer.
        """
        return self._rtrobot_i2c_read(self.REG_FIFO_LVL, 1)[0]
        
    def fifo_read_als_entries(self, count):
        """
        Reads a specified number of 16-bit ALS data entries from the FIFO.
        """
        if count == 0:
            return []
        
        buffer = []
        for _ in range(count):
            data_bytes = self._rtrobot_i2c_read(self.REG_FDATA, 2)
            buffer.append((data_bytes[1] << 8) | data_bytes[0])
        return buffer

    def fifo_read_flicker_words(self, count):
        """
        Reads a specified number of 16-bit flicker data words from the FIFO.
        """
        # This is identical to reading ALS data from the FIFO buffer.
        return self.fifo_read_als_entries(count)

    # --------------------------------------------------------------------------
    # I2C Communication Functions (Internal Use)
    # --------------------------------------------------------------------------
    def _rtrobot_i2c_read(self, reg, length=1):
        if reg is not None:
            self._rtrobot_i2c_write([reg])
            time.sleep(0.001)
        tmp = self.RTrobot_i2c_rb.read(length)
        return array.array('B', tmp)

    def _rtrobot_i2c_write(self, send_data):
        buf_binary = bytearray(send_data)
        self.RTrobot_i2c_wb.write(buf_binary)
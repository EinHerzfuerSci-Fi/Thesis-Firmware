"""
Alarms: threshold watch on the DHT22, with alert records on transitions.

The DHT22 measures the air around the device, and its alarms are watched
all the time, not only while a run measures: frost at night matters whether
or not the laptop has started a run. So the main loop checks every reading,
inside a run from the data record's m.dht22, outside one from a read of its
own, and the same Alarms instance carries the state across both.

An alarm is raised when its value crosses the threshold and cleared only
once the value is back past it by the hysteresis, so a reading that hovers
at the threshold does not flood the stream. Each transition is one alert
record, never a repeat while the state lasts. A failed read (null) changes
nothing: a raised alarm stays raised until a valid reading clears it.

ref_seq names the data record that carried the reading: its seq inside a
run, null outside one, as the data spec (0.5.0) requires.

No hardware is touched here, so this module runs under CPython and the tests
cover it.
"""

import records
from config import (
    ALERT_HUMIDITY_HIGH,
    ALERT_HUMIDITY_HYSTERESIS,
    ALERT_SEVERITY,
    ALERT_TEMPERATURE_HIGH,
    ALERT_TEMPERATURE_HYSTERESIS,
    ALERT_TEMPERATURE_LOW,
)
from datenspec_const import (
    ALARM_HUMIDITY_HIGH,
    ALARM_TEMP_HIGH,
    ALARM_TEMP_LOW,
    ALERT_CLEARED,
    ALERT_RAISED,
    F_ID,
    F_REF_SEQ,
    F_SEV,
    F_SRC,
    F_STATE,
    F_THR,
    F_VAL,
    K_ALERT,
)

# The alert's src: the DHT22 has no ID of its own, one sits on each device.
SRC_DHT22 = "dht22"


class Alarm:
    """
    One threshold on one value of the DHT22.

    :ivar alarm_id: The data spec's alarm ID
    :type alarm_id: str
    :ivar key: Key of the value in m.dht22, t or rh
    :type key: str
    :ivar threshold: Value at which the alarm is raised
    :type threshold: float
    :ivar hysteresis: Distance back past the threshold that clears it
    :type hysteresis: float
    :ivar above: True if raised above the threshold, False if below
    :type above: bool
    :ivar raised: Current state
    :type raised: bool
    """

    def __init__(
        self, alarm_id: str, key: str, threshold: float, hysteresis: float, above: bool
    ) -> None:
        """
        Sets up the alarm in the cleared state.

        :param alarm_id: The data spec's alarm ID
        :param key: Key of the value in m.dht22
        :param threshold: Value at which the alarm is raised
        :param hysteresis: Distance back past the threshold that clears it
        :param above: True if raised above the threshold, False if below
        :return: None
        """
        self.alarm_id = alarm_id
        self.key = key
        self.threshold = threshold
        self.hysteresis = hysteresis
        self.above = above
        self.raised = False

    def update(self, value) -> str | None:
        """
        Feeds one reading and tells whether the state changed.

        :param value: The reading, or None if it failed
        :return: ALERT_RAISED or ALERT_CLEARED on a transition, else None
        :rtype: str | None
        """
        if value is None:
            return None
        if self.above:
            crossed = value > self.threshold
            back = value < self.threshold - self.hysteresis
        else:
            crossed = value < self.threshold
            back = value > self.threshold + self.hysteresis

        if not self.raised and crossed:
            self.raised = True
            return ALERT_RAISED
        if self.raised and back:
            self.raised = False
            return ALERT_CLEARED
        return None


def default_alarms() -> list:
    """
    The alarms of the data spec, with the thresholds from config.

    :return: Alarm objects
    :rtype: list
    """
    return [
        Alarm(
            ALARM_TEMP_HIGH,
            "t",
            ALERT_TEMPERATURE_HIGH,
            ALERT_TEMPERATURE_HYSTERESIS,
            above=True,
        ),
        Alarm(
            ALARM_TEMP_LOW,
            "t",
            ALERT_TEMPERATURE_LOW,
            ALERT_TEMPERATURE_HYSTERESIS,
            above=False,
        ),
        Alarm(
            ALARM_HUMIDITY_HIGH,
            "rh",
            ALERT_HUMIDITY_HIGH,
            ALERT_HUMIDITY_HYSTERESIS,
            above=True,
        ),
    ]


class Alarms:
    """Every alarm of the device, checked together against one reading."""

    def __init__(self, alarms: list | None = None, builder=None) -> None:
        """
        Sets up the alarms, all cleared.

        :param alarms: Alarm objects; default_alarms() if None
        :param builder: Has build like RecordBuilder; the records module,
            i.e. the firmware's builder, if None
        :return: None
        """
        self.alarms = default_alarms() if alarms is None else alarms
        self._records = builder or records

    @property
    def raised(self) -> list:
        """
        IDs of the alarms currently raised.

        :return: Alarm IDs
        :rtype: list
        """
        return [alarm.alarm_id for alarm in self.alarms if alarm.raised]

    def check(self, dht22, ref_seq: int | None, up_ms: int | None = None) -> list:
        """
        Checks one m.dht22 and builds an alert record per transition.

        :param dht22: The reading as m.dht22: {"t", "rh"}, or None if failed
        :param ref_seq: seq of the data record holding the reading inside a
            run, None outside one
        :param up_ms: Time of the reading in ms since boot; now if None
        :return: Alert records, in the order of the alarms
        :rtype: list
        """
        if dht22 is None:
            return []

        built = []
        for alarm in self.alarms:
            value = dht22.get(alarm.key)
            state = alarm.update(value)
            if state is None:
                continue
            body = {
                F_ID: alarm.alarm_id,
                F_STATE: state,
                F_SRC: SRC_DHT22,
                F_VAL: value,
                F_THR: alarm.threshold,
                F_SEV: ALERT_SEVERITY[alarm.alarm_id],
                F_REF_SEQ: ref_seq,
            }
            built.append(self._records.build(K_ALERT, body, up_ms))
        return built

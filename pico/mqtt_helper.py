from config import MQTT_CLIENT_ID
from micropython import const

# =====================================================================
# States
# =====================================================================

DISCONNECTED: int = const(0)
CONNECTED: int = const(1)
DEGRADED: int = const(2)

_STATE_NAMES = {
    DISCONNECTED: "DISCONNECTED",
    CONNECTED: "CONNECTED",
    DEGRADED: "DEGRADED",
}




class MQTT_Handler:
    def __init__(self, broker:str, client_id:str = MQTT_CLIENT_ID):
        self._state: int = DISCONNECTED

    # State
    @property
    def state(self) -> int:
        """
        Property that returns the current state of the MQTT connection.
        :return: state
        :rtype: int
        """
        return self._state

    @property
    def state_name(self) -> str:
        """
        Property that returns the current name of the state of the MQTT connection.
        :return: state_name
        :rtype: str
        """
        return _STATE_NAMES[self._state]

    @property
    def connected(self) -> bool:
        pass

    # Lifetimefunctions

    def connect(self):
        pass
    def disconnect(self):
        pass
    def reconnect(self):
        pass


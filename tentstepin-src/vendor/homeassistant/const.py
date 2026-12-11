from enum import Enum
class Platform(str, Enum):  # shim for the vendored const.py
    BINARY_SENSOR = "binary_sensor"; NUMBER = "number"; SELECT = "select"; SENSOR = "sensor"; SWITCH = "switch"; TIME = "time"

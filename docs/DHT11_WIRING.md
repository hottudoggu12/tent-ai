# DHT11 wiring on tentai-pi (2x2 room / ambient)

Owner wires this tomorrow, near the 2x2. The reader and timer are already
installed and will stay quiet until the sensor is connected. No Pi reboot is
needed. Do not change autopilot env flags, and do not unplug the Controller 69
BLE adapter.

## Pinout (Raspberry Pi 40-pin header)

Use **3.3 V only**. The Pi GPIO is not 5 V tolerant.

| DHT11 wire / module pin | tentai-pi physical pin | Function | BCM name |
|---|---|---|---|
| VCC / + / 3.3V | **Pin 1** | 3.3 V power | 3V3 |
| DATA / OUT / S | **Pin 7** | Data | **GPIO4** |
| GND / − | **Pin 6** (or pin 9) | Ground | GND |

GPIO4 is physical pin 7, on the header edge: pin 1 is the 3.3 V square-ish pin
nearest the SD card end, pin 2 is 5 V next to it. Count odd numbers down that
row: 1 (3.3V), 3, 5, **7 (GPIO4)**. Pin 6 is GND on the even row, two pins in
from the same end.

The DHT11 itself draws about 0.5–2.5 mA. That is negligible next to the Pi's
undervoltage issue. Still power it from 3.3 V, not 5 V.

## Pull-up resistor

- **3-pin module** (a small board with the sensor and three pins labeled +,
  out, −): usually already has a 4.7 kΩ or 10 kΩ pull-up. **Do not add another.**
- **Bare 4-pin DHT11** (just the blue/white plastic sensor): add a **4.7 kΩ**
  resistor (10 kΩ is also fine) between DATA and 3.3 V. The fourth pin is unused.

## After it's wired

The timer `dht11-room.timer` already runs every minute. A good read is
appended to `/srv/tentbackups/logs/dht11_room2x2.csv` and published to Home
Assistant as:

- `sensor.tent_2x2_room_temperature` (°F)
- `sensor.tent_2x2_room_humidity` (%)
- `sensor.tent_2x2_room_vpd` (kPa)

Those values also land in the 2x2 full training table as `room2x2_*`.
No Home Assistant restart is required. Status is in
`/srv/tentbackups/logs/dht11_room2x2.status` (`waiting` until it sees the
sensor, then `ok`).

# Configuration

Nothing secret is stored in this repo. Everything below is created by you on your own machines.

| What | Where it lives | Notes |
|---|---|---|
| Home Assistant long-lived token | `~/.config/tent/ha_token.txt` (mode 600) | Create in HA: Profile > Security > Long-lived access tokens. Never commit it. |
| HA base URL | env `TENTAI_HA_URL` (main loops, tools) and `TENTAI_PI_HA_URL` / `TENTAI_PI_HA_URL_TS` (Pi scripts) | Default is the placeholder `http://ha.example.lan`. |
| Alert transport (ntfy) | `ntfy_topic` in `~/.config/tentalert/config.json` and `water_alert_config.json` | Use a long random topic name. Empty means ntfy is disabled. |
| Responder webhook + HMAC secret | `webhook_url` in the tentalert config; secret in `~/.config/tentalert/webhook_secret` (mode 600) | Optional. Leave empty to use ntfy and logs only. |
| Per-device tentalert config | copy `tentalert-src/config.<device>.example.json` to `~/.config/tentalert/config.json` | Replace the `*.example.lan` hosts and `piuser`/`growuser`/`mainuser` with yours. |
| Pi autopilot switches | copy `pi/autopilot.env.example` to `/etc/tentai-pi/autopilot.env` | Ships log-only (dry run). |
| Phone push target | `NOTIFY = "mobile_app_phone"` in `loop.py`, `stage_io.py`, `pi/notify.py` | Set to your HA companion app notify service name. |
| Site location for weather backfill | env `TENTAI_LAT`, `TENTAI_LON` | Used by `tools/weather_openmeteo.py` (Open-Meteo). |
| Entity IDs | `grow_controller_4x4_*`, `sensor.soil_probe_*`, `sensor.tent_2x2_*` | Rename to match your HA entities. |
| AC Infinity cloud login (optional, used by `acloud.py`) | `~/.config/tentai/acinfinity.json` (mode 600) | Only needed for the cloud fallback path. |

Host aliases used in scripts: `tentai-pi` and `tentai-pi-ts` are `ssh` config aliases for the Raspberry Pi (LAN and VPN). `piuser`, `growuser`, `mainuser` are placeholder usernames for the Pi, the grow rig and a second PC.

Tunables live in `tentai_config.json`, `tent2x2_config.json`, `water_alert_config.json` and `STAGE_TARGETS.md`.

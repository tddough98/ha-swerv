# SWERV Air for Home Assistant

Unofficial Home Assistant custom integration for the [SWERV](https://swervair.com/) Window Energy Recovery Ventilator (ERV).

> This integration uses the SWERV-Air mobile app's cloud API and is not officially affiliated with SWERV Inc. Because the cloud API is undocumented, future app or firmware updates may require updates to this integration.

## Features

- **Fan control:**
  - Turn on and off
  - Speed control (`0–100%` in `5%` steps; in **Auto** mode, this sets the maximum speed limit)
  - Preset modes: **Auto**, **ERV**, **Dual ERV**, **In**, and **Out**
  - Extra attributes for live fan speed, speed limit, airflow direction, and fan RPMs
- **Sensors:**
  - CO2 (`indoor_co2`, ppm)
  - CO2 (instantaneous) (`indoor_co2_inst`, ppm)
  - Humidity (`indoor_rh`, `%`)
  - Temperature (`indoor_temp`, `°C`, automatically converted to your HA unit system)
  - Fan speed (`%`)
  - Diagnostic sensors: speed limit (`%`), Fan 1 RPM, Fan 3 RPM, airflow direction, Thermistors 1–4 (`°C`), CO2 peak (`ppm`)
  - Diagnostic sensors (disabled by default): CO2 FRC offset (`ppm`), Humidity (instantaneous) (`%`)
- **Binary sensor:**
  - Connectivity (reports whether the unit is online in SWERV's cloud)

## Requirements

- A SWERV Window ERV paired with the **SWERV-Air** mobile app.
- An **email and password** account in the SWERV-Air app. Accounts that use Sign in with Apple or Google cannot log in headlessly from Home Assistant, because Supabase rotates refresh tokens on every refresh.

## Installation

### Home Assistant Marketplace / HACS

1. Open **Settings → Marketplace** (or **HACS** on older releases).
2. Add `https://github.com/tddough98/ha-swerv` as a custom **Integration** repository.
3. Download **SWERV Air** and restart Home Assistant.

### Manual

Copy `custom_components/swerv` into your Home Assistant `config/custom_components/` directory and restart Home Assistant.

## Configuration

1. Go to **Settings → Devices & Services → Add Integration**.
2. Search for **SWERV Air**.
3. Enter the email address and password for your SWERV-Air app account.

### Options

Open **Configure** on the SWERV Air integration entry to adjust the polling interval (default `30` seconds, range `10–300` seconds).

## How Mode and Speed Work

| Mode | API Value | Behavior |
|------|-----------|----------|
| ERV | `0` | Alternates supply and exhaust for energy recovery |
| In | `1` | Filtered outdoor supply air |
| Out | `2` | Exhaust air |
| Dual ERV | `3` | Balanced simultaneous supply and exhaust |
| Auto | `4` | Adjusts fan speed automatically up to the configured speed limit |

Setting fan speed to `0%` (or calling `fan.turn_off`) stops the unit while preserving its mode. In **Auto** mode, `percentage` represents the speed limit (`speed_ceiling`), so the fan stays reported as **On** even when the unit temporarily idles at `0%` live speed because CO2 is low.

## Development

Run the unit tests locally:

```bash
uv run --with pytest --with pytest-asyncio --with aiohttp pytest tests -v
```

## License

MIT — see [LICENSE](LICENSE).

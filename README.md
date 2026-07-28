# Ambient Weather – ASCOM Alpaca Server for Ambient Weather stations

A FastAPI-based server, implementing the ASCOM **IObservingConditionsV2** interface. The station uploads its
readings to this server using the console's **"Customized"** local upload — the Ambient Weather / Ecowitt format, an
HTTP GET or POST of named sensor fields — so no cloud account or internet connection is required.

Works with any Ambient Weather console that supports the Customized upload — WS-2000, WS-5000, WS-2902, ObserverIP —
and, because it keys off the protocol rather than the brand, with Ecowitt and other Fine Offset consoles too.

---

## Implemented IObservingConditionsV2 capabilities as of this driver version

| Property/Method     | Supported  |
|---------------------|------------|
| AveragePeriod       | ✔          |
| CloudCover          | ✘          |
| DewPoint            | ✔          |
| Humidity            | ✔          |
| Pressure            | ✔          |
| RainRate            | ✔          |
| SkyBrightness       | ✘          |
| SkyQuality          | ✘          |
| SkyTemperature      | ✘          |
| StarFWHM            | ✘          |
| Temperature         | ✔          |
| WindDirection       | ✔          |
| WindGust            | ✔          |
| WindSpeed           | ✔          |
| Refresh             | ✔          |
| SensorDescription   | ✔          |
| TimeSinceLastUpdate | ✔          |

`DewPoint` is derived from temperature and humidity (Magnus formula); the push does not carry it.
Validated with ConformU and synthetic Ambient/Ecowitt pushes; real WS-2000 bring-up in progress.

---

## Architecture

| File                            | Purpose                                           |
|---------------------------------|---------------------------------------------------|
| `main.py`                       | FastAPI app, lifespan, `/data/report/` Ecowitt push endpoint, router wiring |
| `config.py`                     | Pydantic config models, YAML loader               |
| `config.yaml`                   | User-editable configuration                       |
| `observingconditions.py`        | FastAPI router – IObservingConditionsV2 endpoints |
| `observingconditions_device.py` | Low-level driver – Ecowitt push ingest + averaging |
| `management.py`                 | `/management` Alpaca management endpoints         |
| `setup.py`                      | `/setup` HTML stub pages                          |
| `discovery.py`                  | UDP Alpaca discovery responder (port 32227)       |
| `responses.py`                  | Pydantic response models                          |
| `exceptions.py`                 | ASCOM Alpaca error classes                        |
| `shr.py`                        | Shared FastAPI dependencies / helpers             |
| `log.py`                        | Loguru config + stdlib intercept handler          |
| `requirements.txt`              | Python package dependencies                       |
| `Dockerfile`                    | Container build                                   |

---

## How it works

The station sends its readings to `http://<this-server>:<port>/data/report/` on its own upload interval — an HTTP
**GET** (Ambient Weather / Wunderground protocol) or **POST** (Ecowitt protocol); the driver accepts either. Each push
is routed to the matching device, which buffers it, converts the imperial fields to ASCOM units, and serves them
through the Alpaca IObservingConditionsV2 API. Field mapping:

| Ecowitt field | ASCOM property  | Conversion            |
|---------------|-----------------|-----------------------|
| `tempf`       | Temperature     | °F → °C               |
| `humidity`    | Humidity        | %                     |
| `baromabsin`  | Pressure        | inHg → hPa (absolute) |
| `windspeedmph`| WindSpeed       | mph → m/s             |
| `windgustmph` | WindGust        | mph → m/s             |
| `winddir`     | WindDirection   | degrees               |
| `rainratein`  | RainRate        | in/hr → mm/hr         |
| `dailyrainin` | RainRate        | differentiated — see below |
| _(derived)_   | DewPoint        | Magnus(temp, humidity)|

### RainRate

Only the Ecowitt protocol sends an instantaneous rate (`rainratein`); the Ambient protocol carries accumulation
counters alone. Ambient defines its own Rain Rate as *"the rainfall in the last 10 minutes, multiplied by 6"*, so when
no rate field is present the driver reproduces exactly that: it differentiates `dailyrainin` (falling back to
`eventrainin`/`yearlyrainin`) over a 10-minute window, which tracks the rate shown on the console. Counter resets
(midnight rollover, event reset) clear the window rather than producing a negative spike. `hourlyrainin` is used only
as a last resort before enough history accumulates — it is a 60-minute accumulation and lags the onset of rain badly,
which matters if RainRate drives roof-safety logic.

---

## Averaging

`AveragePeriod` (hours) controls the rolling window over which sensor readings
are averaged.  Wind direction uses a circular mean.  Calling `Refresh()` switches
temporarily to instantaneous values for one averaging period, then reverts
automatically.

---

## Configuration

Edit `config.yaml` to set the listen `port` and the device(s). `passkey` is optional: set it to a station's Ecowitt
PASSKEY to bind a device to that specific console, or leave it empty to accept any station (fine for a single console).
Set `timeout` to at least the station's upload interval so the first `Connect` doesn't time out.

Multiple stations can be registered by adding further entries under `devices:` with distinct `device_number` and
`passkey` values.

### Station-side setup (awnet app)

The WS-2000's local "Customized" upload is configured from Ambient's **awnet** app (the console-setup app for the
WS-2000 / WS-2902 / WS-5000) — *not* the similarly named **Ambient Weather Network** app, which only views cloud data.
(WS View Plus, the Fine Offset app, has the same Customized screen if you prefer it.) Keep your phone on the same LAN
as the console.

1. Open the **awnet** app → **Device List** → select your console (listed as `AMBWeather-WIFIXXXX`).
2. Open the **Customized** upload screen (under **Upload**) and set the top toggle to **Enable**.
3. **Protocol Type Same As**: **Ambient Weather** — Ambient's label for its Ecowitt-derived format, which the driver
   handles. (Leave it off **Wunderground**, which omits absolute pressure.)
4. **Server IP / Hostname**: the IP of the machine running this server.
5. **Path**: `/data/report/` (the default is already correct).
6. **Port**: the `port` from `config.yaml` (default `5100`) — change it from the default `80`.
7. **Upload Interval**: e.g. `30` s (keep it ≤ the `timeout` in `config.yaml`, default 60).
8. **Save**. The console begins uploading immediately.

---

## Quick start

```bash
pip install -r requirements.txt
python src/main.py
```

The server starts on `0.0.0.0:5100` by default (configurable in `config.yaml`).

---

## Smoke test

```bash
# Requires the station configured to push to this server
python tests/test.py
```

## Docker

```bash
docker build -t alpaca-ambient-weather .
docker run -d --name alpaca-ambient-weather \
    -v ./config.yaml:/alpyca/config.yaml:ro \
    --network host \
    --restart unless-stopped \
    alpaca-ambient-weather
docker logs -f alpaca-ambient-weather
```

`--network host` lets the station reach `/data/report/` and keeps UDP discovery working. Alternatively publish the
ports explicitly: `-p 5100:5100 -p 32227:32227/udp`.

---

## ASCOM Conformance

<!-- conformu:start -->
Last tested with **ConformU 4.3.0 (Build 49708.0503dc7)** on 2026-07-27
(`python test_conformu.py`):

| Device | Errors | Issues | Info | Status |
|--------|:------:|:------:|:----:|:------:|
| WS2000_1 (Observing Conditions #0) | 0 | 0 | 4 | ✓ PASS |

_Errors may be non-zero when no hardware is attached (NotConnectedException is the expected response). **Issues == 0** indicates Alpaca protocol conformance._
<!-- conformu:end -->

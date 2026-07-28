import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

import time

from alpaca.observingconditions import ObservingConditions
from config import config


ocd = ObservingConditions(f"{config.server.host}:{config.server.port}", 0)

print(f"  Name:   {ocd.Name}")
print(f"  Driver: {ocd.DriverVersion}\n")

# Connect
print("Connecting...")
ocd.Connected = True
print(f"  Connected: {ocd.Connected}")

# Filter names and focus offsets
print("")
print(f"  AveragePeriod [hrs]: {ocd.AveragePeriod}")
print(f"  AveragePeriod [sec]: {ocd.AveragePeriod*3600}")

# The Ambient Weather (Ecowitt) driver always exposes the same sensor set.
ACTIVE_SENSORS = [
    "dewpoint", "humidity", "pressure", "rain_rate",
    "temperature", "wind_direction", "wind_gust", "wind_speed",
]


# Map reporting field names → (alpyca property getter, display label, unit)
SENSOR_MAP = {
    "dewpoint":       (lambda w: w.DewPoint,      "dewpoint",       "°C"),
    "humidity":       (lambda w: w.Humidity,      "humidity",       "%"),
    "pressure":       (lambda w: w.Pressure,      "pressure",       "hPa"),
    "rain_rate":      (lambda w: w.RainRate,      "rain_rate",      "mm/hr"),
    "temperature":    (lambda w: w.Temperature,   "temperature",    "°C"),
    "wind_direction": (lambda w: w.WindDirection, "wind_direction", "°"),
    "wind_gust":      (lambda w: w.WindGust,      "wind_gust",      "m/s"),
    "wind_speed":     (lambda w: w.WindSpeed,     "wind_speed",     "m/s"),
}

# Map reporting field name → alpyca SensorDescription / TimeSinceLastUpdate key
# (ASCOM uses PascalCase for these calls)
ASCOM_SENSOR_NAME = {
    "dewpoint":       "DewPoint",
    "humidity":       "Humidity",
    "pressure":       "Pressure",
    "rain_rate":      "RainRate",
    "temperature":    "Temperature",
    "wind_direction": "WindDirection",
    "wind_gust":      "WindGust",
    "wind_speed":     "WindSpeed",
}


def print_header(title: str):
    width = 60
    print()
    print("─" * width)
    print(f"  {title}")
    print("─" * width)


def try_get(label, getter, unit=""):
    try:
        val = getter()
        suffix = f" {unit}" if unit else ""
        print(f"  {label:<22} = {val}{suffix}")
        return val
    except Exception as e:
        print(f"  {label:<22} = ERROR: {e}")
    return None


# ── Main ──────────────────────────────────────────────────────────────────────

active_sensors = ACTIVE_SENSORS

print_header("Sensor readings")
for field in active_sensors:
    getter, label, unit = SENSOR_MAP[field]
    try_get(label, lambda g=getter: g(ocd), unit)

# ── SensorDescription for each active sensor ──────────────────────────────────

print_header("Sensor descriptions")
for field in active_sensors:
    ascom_name = ASCOM_SENSOR_NAME[field]
    try_get(ascom_name, lambda n=ascom_name: ocd.SensorDescription(n))

# ── TimeSinceLastUpdate for each active sensor ────────────────────────────────

print_header("Time since last update")
for field in active_sensors:
    ascom_name = ASCOM_SENSOR_NAME[field]
    try_get(ascom_name, lambda n=ascom_name: ocd.TimeSinceLastUpdate(n), "s")

# ── DeviceState ───────────────────────────────────────────────────────────────

print_header("DeviceState")
try:
    for sv in ocd.DeviceState:
        print(f"  {sv['Name']:<22} = {sv['Value']}")
except Exception as e:
    print(f"  ERROR: {e}")

# ── Consecutive live readings ─────────────────────────────────────────────────

N_SAMPLES = 5
INTERVAL  = 10.0   # seconds

print_header(f"Live readings ({N_SAMPLES} × {INTERVAL:.0f} s)")

# Build a compact header from whichever sensors are active
col_width = 15
header_fields = [f"{SENSOR_MAP[f][1]:>{col_width}}" for f in active_sensors]
print("  " + "  ".join(header_fields))
print("  " + "  ".join(["─" * col_width] * len(active_sensors)))

for i in range(N_SAMPLES):
    row = []
    for field in active_sensors:
        getter, _, unit = SENSOR_MAP[field]
        try:
            val = getter(ocd)
            row.append(f"{val:>{col_width}.2f}")
        except Exception:
            row.append(f"{'ERR':>{col_width}}")
    print("  " + "  ".join(row))
    if i < N_SAMPLES - 1:
        time.sleep(INTERVAL)

# ── Disconnect ────────────────────────────────────────────────────────────────

print_header("Disconnecting")
ocd.Connected = False
print(f"  Connected = {ocd.Connected}")
print()

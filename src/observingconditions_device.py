from collections import deque
from datetime import datetime, timezone
import math
from threading import Event, Lock, Thread, Timer
from typing import Optional

from config import DeviceConfig
from log import get_logger


logger = get_logger()


# ──────────────────────────────────────────────────────────────────────────────
# Ecowitt push fields recognised from an Ambient Weather station.
#
# Ambient Weather consoles (WS-2000, WS-5000, WS-2902, ObserverIP, …) are Fine
# Offset hardware and speak the Ecowitt "Customized" upload protocol: the
# station POSTs named, imperial-unit fields to this server on its own interval.
# Each recognised field is converted to the ASCOM ObservingConditions unit:
#
#   tempf         → temperature     °F      → °C
#   humidity      → humidity        %       → %
#   baromabsin    → pressure        inHg    → hPa   (absolute, site pressure)
#   windspeedmph  → wind_speed      mph     → m/s
#   windgustmph   → wind_gust       mph     → m/s
#   winddir       → wind_direction  deg     → deg
#   rainratein    → rain_rate       in/hr   → mm/hr
#
# DewPoint is not sent in the Ecowitt push; it is derived from temperature and
# humidity (Magnus formula). Sky/cloud sensors have no weather-station analogue
# and are reported as NotImplemented by the Alpaca layer.
# ──────────────────────────────────────────────────────────────────────────────


# ──────────────────────────────────────────────────────────────────────────────
# Exception for properties that have not yet received data
# ──────────────────────────────────────────────────────────────────────────────
# Window used to derive RainRate from the station's accumulation counters when
# the push carries no instantaneous rate. Ambient computes its own Rain Rate as
# "the rainfall in the last 10 minutes, multiplied by 6"; matching that window
# reproduces the value shown on the console.
RAIN_RATE_WINDOW = 600.0  # seconds
RAIN_RATE_MIN_SPAN = 120.0  # need this much history before deriving a rate


class ValueNotReadyError(Exception):
    """Raised when a sensor property is accessed before any data has arrived."""
    pass


def safe_property(func):
    """Decorator: raise ValueNotReadyError if the underlying value is None."""

    @property
    def wrapper(self):
        value = func(self)
        if value is None:
            raise ValueNotReadyError(
                f"{func.__name__} has not received data yet"
            )
        return value

    return wrapper


class ObservingConditionsDevice:
    """Low-level driver for an Ambient Weather station (Ecowitt push)."""

    def __init__(self, device_config: DeviceConfig):
        self._config = device_config

        self._average_period = max(1, int(device_config.average_period))  # seconds; minimum 1
        self._use_averaged_values = True

        # Connection state
        self._connected = False
        self._connecting = False
        self._stop_event = Event()
        self._first_data_event = Event()
        self._reader_thread: Optional[Thread] = None

        # Latest Ecowitt push, delivered asynchronously by ingest():
        #   _pending   – newest unprocessed push (form, arrival) or None
        #   _last_push – newest push seen, retained so a reconnect can
        #                re-acquire it without waiting for the next upload
        self._push_lock = Lock()
        self._pending: Optional[tuple] = None
        self._last_push: Optional[tuple] = None

        # Current (instantaneous) sensor readings
        self._sensor_data = {
            k: None
            for k in (
                "dewpoint", "humidity", "pressure", "rain_rate", "temperature",
                "wind_direction", "wind_gust", "wind_speed", "time_since_last_update", "timestamp",
            )
        }

        # Rolling buffers for time-windowed averaging
        self._rolling_data = {k: deque() for k in self._sensor_data}
        self._averaged_data = {k: None for k in self._sensor_data}
        self._timestamps: deque = deque()

        # Wall-clock time of last successful parse (for TimeSinceLastUpdate)
        self._last_update_time: Optional[datetime] = datetime.now(timezone.utc)

        # (epoch seconds, rain accumulation in inches) used to derive RainRate
        # when the push carries no instantaneous rate field
        self._rain_history: deque = deque()


    #######################################
    # ASCOM Methods Common To All Devices #
    #######################################
    def connect(self):
        """Start the reader thread and wait for the first Ecowitt push."""
        if self._connecting or self._connected:
            return

        self._connecting = True
        try:
            # If the station has already pushed at least once, re-arm that
            # reading so a reconnect resolves immediately instead of blocking
            # until the next upload interval.
            with self._push_lock:
                if self._last_push is not None and self._pending is None:
                    self._pending = self._last_push

            logger.debug(f"Waiting for first Ecowitt push for {self._config.entity}...")

            self._first_data_event.clear()
            self._stop_event.clear()
            self._reader_thread = Thread(target=self._monitor_status, daemon=True)
            self._reader_thread.start()

            # ── Option A: block until the parser has processed one push ──
            if not self._first_data_event.wait(timeout=self._config.timeout):
                # Clean up on timeout
                self._stop_event.set()
                if self._reader_thread:
                    self._reader_thread.join(timeout=5)
                raise RuntimeError(
                    f"No Ecowitt data received for {self._config.entity} within "
                    f"{self._config.timeout}s. Check that the station's 'Customized' "
                    f"upload is enabled, set to the Ecowitt protocol, and pointed at "
                    f"this server (path /data/report/), and that its upload interval "
                    f"is shorter than this timeout."
                )

            self._connected = True
            logger.info(f"Connected to weather station: {self._config.entity}")
        except Exception as e:
            logger.error(f"Connection error: {e}")
            self._connected = False
            raise
        finally:
            self._connecting = False

    @property
    def connected(self) -> bool:
        return self._connected

    @connected.setter
    def connected(self, value: bool):
        if value and not self._connected:
            self.connect()
        elif not value and self._connected:
            self.disconnect()

    @property
    def connecting(self) -> bool:
        return self._connecting

    def disconnect(self):
        """Stop the background reader thread."""
        self._stop_event.set()
        if self._reader_thread:
            self._reader_thread.join(timeout=5)
        logger.info(f"Disconnected from weather sensor: {self._config.entity}")
        self._connected = False

    @property
    def entity(self) -> str:
        return self._config.entity

    @property
    def passkey(self) -> str:
        return self._config.passkey


    ###################################
    # IObservingConditions properties #
    ###################################
    @property
    def average_period(self) -> float:
        return self._average_period / 3600.0

    @average_period.setter
    def average_period(self, hours: float) -> None:
        self._average_period = max(1, int(hours * 3600))

    @safe_property
    def dewpoint(self) -> float:
        return self._averaged_data["dewpoint"] if self._use_averaged_values else self._sensor_data["dewpoint"]

    @safe_property
    def humidity(self) -> float:
        return self._averaged_data["humidity"] if self._use_averaged_values else self._sensor_data["humidity"]

    @safe_property
    def pressure(self) -> float:
        return self._averaged_data["pressure"] if self._use_averaged_values else self._sensor_data["pressure"]

    @safe_property
    def rain_rate(self) -> float:
        return self._averaged_data["rain_rate"] if self._use_averaged_values else self._sensor_data["rain_rate"]

    @safe_property
    def temperature(self) -> float:
        return self._averaged_data["temperature"] if self._use_averaged_values else self._sensor_data["temperature"]

    @safe_property
    def wind_direction(self) -> float:
        return self._averaged_data["wind_direction"] if self._use_averaged_values else self._sensor_data["wind_direction"]

    @safe_property
    def wind_gust(self) -> float:
        return self._averaged_data["wind_gust"] if self._use_averaged_values else self._sensor_data["wind_gust"]

    @safe_property
    def wind_speed(self) -> float:
        return self._averaged_data["wind_speed"] if self._use_averaged_values else self._sensor_data["wind_speed"]

    @property
    def timestamp(self) -> str:
        return self._averaged_data["timestamp"] if self._use_averaged_values else self._sensor_data["timestamp"]


    ################################
    # IObservingConditions methods #
    ################################
    def refresh(self):
        logger.info("Refresh(): using instantaneous sensor data; will revert after AveragePeriod")
        self._use_averaged_values = False

        def switch_back():
            self._use_averaged_values = True
            logger.info("Refresh(): returning to averaged values")

        Timer(self._average_period, switch_back).start()

    def sensor_description(self, sensorname: str) -> str:
        descriptions = {
            "DewPoint": "Default",
            "Humidity": "Default",
            "Pressure": "Default",
            "RainRate": "Default",
            "Temperature": "Default",
            "WindDirection": "Default",
            "WindGust": "Default",
            "WindSpeed": "Default",
        }
        return descriptions.get(sensorname, "Unavailable")

    def time_since_last_update(self, sensorname: str) -> float:
        return self._averaged_data['time_since_last_update'] if self._use_averaged_values else self._sensor_data[
            'time_since_last_update']

    ####################
    # Data ingest      #
    ####################
    def ingest(self, form: dict) -> None:
        """Accept one Ecowitt-protocol push from the station.

        The station POSTs its readings to the server on its own upload
        interval; the server routes each push here. We stamp its arrival time
        and hold it for the reader thread to process (and retain it so a later
        reconnect can re-acquire the last reading without waiting).
        """
        with self._push_lock:
            self._last_push = (form, datetime.now(timezone.utc))
            self._pending = self._last_push

    ####################
    # Internal helpers #
    ####################
    def _monitor_status(self):
        while not self._stop_event.is_set():
            try:
                raw = self._get_raw_message()
                if raw:
                    self._parse_status(raw)
                    self._update_rolling_averages()
                    # Signal that we have received at least one valid push
                    if not self._first_data_event.is_set():
                        self._first_data_event.set()
                        logger.debug("First valid push received from Ambient Weather station")
            except Exception as e:
                logger.error(f"Status monitoring error: {e}")
            self._stop_event.wait(1)

    def _get_raw_message(self):
        # Data arrives asynchronously via ingest(); hand the reader thread the
        # newest unprocessed push (form, arrival) exactly once, else None.
        with self._push_lock:
            pending = self._pending
            self._pending = None
        return pending

    def _parse_status(self, raw_message):
        try:
            form, dt = raw_message

            tslu = (dt - self._last_update_time).total_seconds()
            self._last_update_time = dt
            self._sensor_data["time_since_last_update"] = tslu
            self._sensor_data["timestamp"] = dt.isoformat().replace("+00:00", "Z")

            # Ecowitt pushes imperial units as named form fields; convert each
            # present field to the ASCOM ObservingConditions unit.
            if "tempf" in form:
                self._sensor_data["temperature"] = (float(form["tempf"]) - 32.0) * 5.0 / 9.0
            if "humidity" in form:
                self._sensor_data["humidity"] = float(form["humidity"])
            # ASCOM Pressure is the *absolute* pressure at the observatory, not
            # the sea-level-corrected (relative) value. Prefer the absolute
            # field; fall back to the relative names other formats send
            # (Ambient/Wunderground GET pushes may omit baromabsin).
            if "baromabsin" in form:
                self._sensor_data["pressure"] = float(form["baromabsin"]) * 33.8638866667
            elif "baromrelin" in form:
                self._sensor_data["pressure"] = float(form["baromrelin"]) * 33.8638866667
            elif "baromin" in form:
                self._sensor_data["pressure"] = float(form["baromin"]) * 33.8638866667
            if "windspeedmph" in form:
                self._sensor_data["wind_speed"] = float(form["windspeedmph"]) * 0.44704
            if "windgustmph" in form:
                self._sensor_data["wind_gust"] = float(form["windgustmph"]) * 0.44704
            if "winddir" in form:
                self._sensor_data["wind_direction"] = float(form["winddir"])
            # RainRate (mm/hr). The Ecowitt protocol sends rainratein — the true
            # instantaneous rate — so use it when present. The Ambient (amb)
            # protocol omits it, carrying only accumulation counters, so derive
            # the rate by differentiating one of those over RAIN_RATE_WINDOW.
            # That reproduces Ambient's own definition ("rainfall in the last 10
            # minutes x 6") and so tracks the rate shown on the console.
            # hourlyrainin is the last resort: it is a 60-minute accumulation,
            # i.e. an hour-averaged rate that badly lags the onset of rain.
            if "rainratein" in form:
                self._sensor_data["rain_rate"] = float(form["rainratein"]) * 25.4
            else:
                accumulation = None
                for key in ("dailyrainin", "eventrainin", "yearlyrainin"):
                    if key in form:
                        accumulation = float(form[key])
                        break

                derived = None
                if accumulation is not None:
                    now_s = dt.timestamp()
                    # Counters reset (daily at midnight, event after a dry
                    # spell); a drop means the baseline is gone, so start over.
                    if self._rain_history and accumulation < self._rain_history[-1][1]:
                        self._rain_history.clear()
                    self._rain_history.append((now_s, accumulation))
                    while self._rain_history and now_s - self._rain_history[0][0] > RAIN_RATE_WINDOW:
                        self._rain_history.popleft()

                    span = now_s - self._rain_history[0][0]
                    if span >= RAIN_RATE_MIN_SPAN:
                        delta = accumulation - self._rain_history[0][1]
                        derived = max(0.0, delta) / (span / 3600.0) * 25.4

                if derived is not None:
                    self._sensor_data["rain_rate"] = derived
                elif "hourlyrainin" in form:
                    self._sensor_data["rain_rate"] = float(form["hourlyrainin"]) * 25.4

            # DewPoint is not part of the Ecowitt push — derive it from the
            # temperature and humidity via the Magnus formula (result in °C).
            t = self._sensor_data["temperature"]
            rh = self._sensor_data["humidity"]
            if t is not None and rh is not None and rh > 0:
                a, b = 17.62, 243.12
                gamma = math.log(rh / 100.0) + (a * t) / (b + t)
                self._sensor_data["dewpoint"] = (b * gamma) / (a - gamma)

            # Per ASCOM spec: wind direction must be 0 when wind speed is 0
            if self._sensor_data.get("wind_speed") == 0.0:
                self._sensor_data["wind_direction"] = 0.0

        except Exception as e:
            logger.error(f"Status parsing error: {e}")

    def _update_rolling_averages(self):
        now = datetime.now(timezone.utc)
        self._timestamps.append(now)

        # Store current instantaneous values
        for key in self._sensor_data:
            if self._sensor_data[key] is not None:
                self._rolling_data[key].append(self._sensor_data[key])

        # Trim to averaging window
        cutoff = now.timestamp() - self._average_period
        while self._timestamps and self._timestamps[0].timestamp() < cutoff:
            self._timestamps.popleft()
            for key in self._rolling_data:
                if self._rolling_data[key]:
                    self._rolling_data[key].popleft()

        # Compute averages
        for key in self._sensor_data:
            buf = self._rolling_data[key]
            if not buf:
                continue

            if key == "wind_direction":
                # Circular mean for angles
                sin_sum = sum(math.sin(math.radians(v)) for v in buf)
                cos_sum = sum(math.cos(math.radians(v)) for v in buf)
                avg = math.degrees(math.atan2(sin_sum, cos_sum)) % 360
                self._averaged_data[key] = avg
            elif key == "timestamp":
                self._averaged_data[key] = buf[-1]  # most recent
            else:
                self._averaged_data[key] = sum(buf) / len(buf)

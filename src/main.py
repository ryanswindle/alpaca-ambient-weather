"""
ASCOM Alpaca Ambient Weather Observing Conditions Server – Main FastAPI Application

Entrypoint that:
  - Creates the FastAPI application
  - Configures logging (loguru everywhere, including uvicorn)
  - Instantiates ObservingConditionsDevice instances from config
  - Exposes the Ecowitt push endpoint the weather station uploads to
  - Starts the Alpaca discovery responder (UDP 32227)
  - Includes management, setup, and observingconditions routers
  - Handles graceful shutdown (disconnects all devices)
"""

from contextlib import asynccontextmanager
from typing import Dict

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, PlainTextResponse

from config import config
from discovery import DiscoveryResponder
from log import get_logger, setup_logging
import management
import observingconditions
from observingconditions_device import ObservingConditionsDevice
import setup


setup_logging()
logger = get_logger()

# Device registry: device_number → ObservingConditionsDevice
devices: Dict[int, ObservingConditionsDevice] = {}


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Application lifespan manager – startup and shutdown."""
    logger.info(f"Starting {config.entity} on {config.server.host}:{config.server.port}")

    # Instantiate devices from config
    for device_config in config.devices:
        dev = ObservingConditionsDevice(device_config)
        devices[device_config.device_number] = dev
        logger.info(f"Registered device: {device_config.entity}")

    # Share devices dict with routers
    observingconditions.set_devices(devices)
    management.set_devices(devices)

    # Start discovery responder
    try:
        DiscoveryResponder(config.server.host, config.server.port)
    except Exception as e:
        logger.warning(f"Could not start discovery responder: {e}")

    yield

    # Shutdown: disconnect all devices
    for dev in devices.values():
        if dev.connected:
            try:
                dev.disconnect()
            except Exception as e:
                logger.warning(f"Error disconnecting {config.entity}: {e}")
    logger.info("Server shutdown complete")


# Create FastAPI application
app = FastAPI(
    title="ASCOM Alpaca Ambient Weather Server",
    description="ASCOM Alpaca API for Ambient Weather stations (Ecowitt push)",
    version="1.0.0",
    lifespan=lifespan,
)

@app.exception_handler(RequestValidationError)
async def _alpaca_validation_handler(request: Request, exc: RequestValidationError):
    """Alpaca clients (e.g. ConformU) expect HTTP 400 for malformed
    parameters; FastAPI defaults to 422. Remap so we match the spec."""
    return JSONResponse(status_code=400, content={"detail": exc.errors()})


@app.middleware("http")
async def _normalize_and_log(request: Request, call_next):
    """Ambient consoles using the 'Ambient Weather' (amb) protocol build the
    upload URL as '<path>&<params>' with no '?' separator, so the whole query
    string lands in the path and the /data/report route never matches. Split it
    back into path + query. Also logs each request at DEBUG for bring-up."""
    scope = request.scope
    path = scope.get("path", "")
    if path.startswith("/data/report") and "=" in path:
        rest = path.split("/data/report", 1)[1].lstrip("/").lstrip("?&")
        existing = scope.get("query_string", b"").decode()
        scope["query_string"] = "&".join(p for p in (rest, existing) if p).encode()
        scope["path"] = "/data/report/"
        scope["raw_path"] = b"/data/report/"
    logger.debug(f"REQ {request.method} {scope.get('path')} q={scope.get('query_string', b'').decode()[:120]} from {request.client.host if request.client else '?'}")
    return await call_next(request)


@app.api_route("/data/report/", methods=["GET", "POST"], summary="")
@app.api_route("/data/report", methods=["GET", "POST"], summary="")
async def ambient_report(request: Request):
    """Receive an Ambient Weather 'Customized' push and hand it to the matching
    device.

    Ambient consoles send this as an HTTP GET (query string) when the Customized
    protocol type is 'Ambient Weather' or 'Wunderground'; Ecowitt-format consoles
    POST a form body. Accept both and merge the fields. Configure the station
    (awnet app -> Customized) with this server's IP and port, and path
    /data/report/. The push is routed to the device whose configured `passkey`
    matches the station's PASSKEY; a device with an empty `passkey` accepts any
    station, and a single configured device receives everything. The station
    only needs an HTTP 200 in reply."""
    data = {k: str(v) for k, v in request.query_params.items()}
    try:
        for k, v in (await request.form()).items():
            data[str(k)] = str(v)
    except Exception:
        pass

    logger.debug(f"Customized push received ({len(data)} fields): {data}")

    passkey = data.get("PASSKEY") or data.get("passkey") or ""

    target = None
    if len(devices) == 1:
        target = next(iter(devices.values()))
    else:
        for dev in devices.values():
            if dev.passkey and dev.passkey == passkey:
                target = dev
                break
        if target is None:
            for dev in devices.values():
                if not dev.passkey:
                    target = dev
                    break

    if target is not None:
        target.ingest(data)
    else:
        logger.warning(f"Ecowitt push with PASSKEY={passkey!r} matched no configured device")

    return PlainTextResponse("OK")


# Include routers
app.include_router(management.router)
app.include_router(setup.router)
app.include_router(observingconditions.router)


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(
        "main:app",
        host=config.server.host,
        port=config.server.port,
        reload=False,
        access_log=False,
    )

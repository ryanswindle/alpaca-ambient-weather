from typing import Annotated, Dict

from fastapi import APIRouter, Depends, Form, HTTPException

from exceptions import (
    DriverException,
    InvalidValueException,
    NotConnectedException,
    NotImplementedException,
    ValueNotSetException,
)
from log import get_logger
from observingconditions_device import ObservingConditionsDevice, ValueNotReadyError
from responses import MethodResponse, PropertyResponse, StateValue
from shr import AlpacaGetParams, AlpacaPutParams, alpaca_put_params, to_bool


logger = get_logger()

router = APIRouter(prefix="/api/v1/observingconditions", tags=["ObservingConditions"])

devices: Dict[int, ObservingConditionsDevice] = {}


def set_devices(dev_dict: Dict[int, ObservingConditionsDevice]):
    global devices
    devices = dev_dict


def get_device(devnum: int) -> ObservingConditionsDevice:
    if devnum not in devices:
        raise HTTPException(
            status_code=400,
            detail=f"Device number {devnum} does not exist.",
        )
    return devices[devnum]


##################################
# High-level device/library info #
##################################
class DeviceMetadata:
    Name = "Ambient Weather"
    Version = "1.0.0"
    Description = "Ambient Weather Station ASCOM Alpaca Driver via Ecowitt"
    DeviceType = "ObservingConditions"
    Info = "Alpaca Device\nImplements IObservingConditionsV2\nASCOM Initiative"
    InterfaceVersion = 2


_UNAVAILABLE_SENSORS = frozenset({
    "CloudCover", "SkyBrightness", "SkyQuality", "SkyTemperature", "StarFWHM",
})

# Per IObservingConditionsV2, the valid SensorName values for queries
# like SensorDescription / TimeSinceLastUpdate are these case-sensitive
# strings. Anything else is "Bad value" and should return 400 BadRequest
# regardless of connection state.
_VALID_SENSORS = frozenset({
    "CloudCover", "DewPoint", "Humidity", "Pressure",
    "RainRate", "SkyBrightness", "SkyQuality", "SkyTemperature",
    "StarFWHM", "Temperature", "WindDirection", "WindGust", "WindSpeed",
})


def _connected_property(device: ObservingConditionsDevice, value, params):
    if not device.connected:
        return PropertyResponse.create(
            value=None,
            client_transaction_id=params.client_transaction_id,
            error=NotConnectedException(),
        ).model_dump()
    return PropertyResponse.create(
        value=value,
        client_transaction_id=params.client_transaction_id,
    ).model_dump()


#######################################
# ASCOM Methods Common To All Devices #
#######################################
@router.put("/{devnum}/action", summary="")
async def action(devnum: int, params: AlpacaPutParams = Depends(alpaca_put_params)):
    get_device(devnum)
    return MethodResponse.create(
        client_transaction_id=params.client_transaction_id,
        error=NotImplementedException("Action"),
    ).model_dump()


@router.put("/{devnum}/commandblind", summary="")
async def commandblind(devnum: int, params: AlpacaPutParams = Depends(alpaca_put_params)):
    get_device(devnum)
    return MethodResponse.create(
        client_transaction_id=params.client_transaction_id,
        error=NotImplementedException("CommandBlind"),
    ).model_dump()


@router.put("/{devnum}/commandbool", summary="")
async def commandbool(devnum: int, params: AlpacaPutParams = Depends(alpaca_put_params)):
    get_device(devnum)
    return MethodResponse.create(
        client_transaction_id=params.client_transaction_id,
        error=NotImplementedException("CommandBool"),
    ).model_dump()


@router.put("/{devnum}/commandstring", summary="")
async def commandstring(devnum: int, params: AlpacaPutParams = Depends(alpaca_put_params)):
    get_device(devnum)
    return MethodResponse.create(
        client_transaction_id=params.client_transaction_id,
        error=NotImplementedException("CommandString"),
    ).model_dump()


@router.put("/{devnum}/connect", summary="")
async def connect(devnum: int, params: AlpacaPutParams = Depends(alpaca_put_params)):
    device = get_device(devnum)
    try:
        device.connect()
        return MethodResponse.create(
            client_transaction_id=params.client_transaction_id,
        ).model_dump()
    except Exception as ex:
        return MethodResponse.create(
            client_transaction_id=params.client_transaction_id,
            error=DriverException(0x500, "ObservingConditions.Connect failed", ex),
        ).model_dump()


@router.get("/{devnum}/connected", summary="")
async def connected_get(devnum: int, params: AlpacaGetParams = Depends()):
    device = get_device(devnum)
    return PropertyResponse.create(
        value=device.connected,
        client_transaction_id=params.client_transaction_id,
    ).model_dump()


@router.put("/{devnum}/connected", summary="")
async def connected_put(devnum: int, params: AlpacaPutParams = Depends(alpaca_put_params)):
    device = get_device(devnum)
    value = params.get("Connected")
    if value is None:
        raise HTTPException(status_code=400, detail="Missing required parameter 'Connected'")
    conn = to_bool(value)
    try:
        device.connected = conn
        return MethodResponse.create(
            client_transaction_id=params.client_transaction_id,
        ).model_dump()
    except HTTPException:
        raise
    except Exception as ex:
        return MethodResponse.create(
            client_transaction_id=params.client_transaction_id,
            error=DriverException(0x500, "ObservingConditions.Connected failed", ex),
        ).model_dump()


@router.get("/{devnum}/connecting", summary="")
async def connecting_get(devnum: int, params: AlpacaGetParams = Depends()):
    device = get_device(devnum)
    return PropertyResponse.create(
        value=device.connecting,
        client_transaction_id=params.client_transaction_id,
    ).model_dump()


@router.get("/{devnum}/description", summary="")
async def description(devnum: int, params: AlpacaGetParams = Depends()):
    get_device(devnum)
    return PropertyResponse.create(
        value=DeviceMetadata.Description,
        client_transaction_id=params.client_transaction_id,
    ).model_dump()


@router.get("/{devnum}/devicestate", summary="")
async def devicestate(devnum: int, params: AlpacaGetParams = Depends()):
    device = get_device(devnum)
    if not device.connected:
        return PropertyResponse.create(
            value=[],
            client_transaction_id=params.client_transaction_id,
            error=NotConnectedException(),
        ).model_dump()
    try:
        states = []
        for sensor_name, getter in [
            ("DewPoint", lambda d: d.dewpoint),
            ("Humidity", lambda d: d.humidity),
            ("Pressure", lambda d: d.pressure),
            ("RainRate", lambda d: d.rain_rate),
            ("Temperature", lambda d: d.temperature),
            ("WindDirection", lambda d: d.wind_direction),
            ("WindGust", lambda d: d.wind_gust),
            ("WindSpeed", lambda d: d.wind_speed),
        ]:
            try:
                val = getter(device)
            except ValueNotReadyError:
                val = None
            states.append(StateValue(Name=sensor_name, Value=val).model_dump())
        states.append(StateValue(Name="TimeStamp", Value=device.timestamp).model_dump())
        return PropertyResponse.create(
            value=states,
            client_transaction_id=params.client_transaction_id,
        ).model_dump()
    except Exception as ex:
        return PropertyResponse.create(
            value=None,
            client_transaction_id=params.client_transaction_id,
            error=DriverException(0x500, "ObservingConditions.DeviceState failed", ex),
        ).model_dump()


@router.put("/{devnum}/disconnect", summary="")
async def disconnect(devnum: int, params: AlpacaPutParams = Depends(alpaca_put_params)):
    device = get_device(devnum)
    try:
        device.disconnect()
        return MethodResponse.create(
            client_transaction_id=params.client_transaction_id,
        ).model_dump()
    except Exception as ex:
        return MethodResponse.create(
            client_transaction_id=params.client_transaction_id,
            error=DriverException(0x500, "ObservingConditions.Disconnect failed", ex),
        ).model_dump()


@router.get("/{devnum}/driverinfo", summary="")
async def driverinfo(devnum: int, params: AlpacaGetParams = Depends()):
    get_device(devnum)
    return PropertyResponse.create(
        value=DeviceMetadata.Info,
        client_transaction_id=params.client_transaction_id,
    ).model_dump()


@router.get("/{devnum}/driverversion", summary="")
async def driverversion(devnum: int, params: AlpacaGetParams = Depends()):
    get_device(devnum)
    return PropertyResponse.create(
        value=DeviceMetadata.Version,
        client_transaction_id=params.client_transaction_id,
    ).model_dump()


@router.get("/{devnum}/interfaceversion", summary="")
async def interfaceversion(devnum: int, params: AlpacaGetParams = Depends()):
    get_device(devnum)
    return PropertyResponse.create(
        value=DeviceMetadata.InterfaceVersion,
        client_transaction_id=params.client_transaction_id,
    ).model_dump()


@router.get("/{devnum}/name", summary="")
async def name(devnum: int, params: AlpacaGetParams = Depends()):
    get_device(devnum)
    return PropertyResponse.create(
        value=DeviceMetadata.Name,
        client_transaction_id=params.client_transaction_id,
    ).model_dump()


@router.get("/{devnum}/supportedactions", summary="")
async def supportedactions(devnum: int, params: AlpacaGetParams = Depends()):
    get_device(devnum)
    return PropertyResponse.create(
        value=[],
        client_transaction_id=params.client_transaction_id,
    ).model_dump()


###################################
# IObservingConditions properties #
###################################
@router.get("/{devnum}/averageperiod", summary="")
async def averageperiod_get(devnum: int, params: AlpacaGetParams = Depends()):
    device = get_device(devnum)
    if not device.connected:
        return PropertyResponse.create(
            value=None,
            client_transaction_id=params.client_transaction_id,
            error=NotConnectedException(),
        ).model_dump()
    try:
        return PropertyResponse.create(
            value=device.average_period,
            client_transaction_id=params.client_transaction_id,
        ).model_dump()
    except Exception as ex:
        return PropertyResponse.create(
            value=None,
            client_transaction_id=params.client_transaction_id,
            error=DriverException(0x500, "ObservingConditions.AveragePeriod failed", ex),
        ).model_dump()


@router.put("/{devnum}/averageperiod", summary="")
async def averageperiod_put(devnum: int, AveragePeriod: Annotated[float, Form()], params: AlpacaPutParams = Depends(alpaca_put_params)):
    device = get_device(devnum)
    if not device.connected:
        return MethodResponse.create(
            client_transaction_id=params.client_transaction_id,
            error=NotConnectedException(),
        ).model_dump()
    try:
        device.average_period = AveragePeriod
        return MethodResponse.create(
            client_transaction_id=params.client_transaction_id,
        ).model_dump()
    except Exception as ex:
        return MethodResponse.create(
            client_transaction_id=params.client_transaction_id,
            error=DriverException(0x500, "ObservingConditions.AveragePeriod failed", ex),
        ).model_dump()


@router.get("/{devnum}/cloudcover", summary="")
async def cloudcover(devnum: int, params: AlpacaGetParams = Depends()):
    get_device(devnum)
    return PropertyResponse.create(
        value=None,
        client_transaction_id=params.client_transaction_id,
        error=NotImplementedException("CloudCover"),
    ).model_dump()


@router.get("/{devnum}/dewpoint", summary="")
async def dewpoint(devnum: int, params: AlpacaGetParams = Depends()):
    device = get_device(devnum)
    if not device.connected:
        return PropertyResponse.create(
            value=None,
            client_transaction_id=params.client_transaction_id,
            error=NotConnectedException(),
        ).model_dump()
    try:
        return PropertyResponse.create(
            value=device.dewpoint,
            client_transaction_id=params.client_transaction_id,
        ).model_dump()
    except ValueNotReadyError as ex:
        return PropertyResponse.create(
            value=None,
            client_transaction_id=params.client_transaction_id,
            error=ValueNotSetException(str(ex)),
        ).model_dump()
    except Exception as ex:
        return PropertyResponse.create(
            value=None,
            client_transaction_id=params.client_transaction_id,
            error=DriverException(0x500, "ObservingConditions.DewPoint failed", ex),
        ).model_dump()


@router.get("/{devnum}/humidity", summary="")
async def humidity(devnum: int, params: AlpacaGetParams = Depends()):
    device = get_device(devnum)
    if not device.connected:
        return PropertyResponse.create(
            value=None,
            client_transaction_id=params.client_transaction_id,
            error=NotConnectedException(),
        ).model_dump()
    try:
        return PropertyResponse.create(
            value=device.humidity,
            client_transaction_id=params.client_transaction_id,
        ).model_dump()
    except ValueNotReadyError as ex:
        return PropertyResponse.create(
            value=None,
            client_transaction_id=params.client_transaction_id,
            error=ValueNotSetException(str(ex)),
        ).model_dump()
    except Exception as ex:
        return PropertyResponse.create(
            value=None,
            client_transaction_id=params.client_transaction_id,
            error=DriverException(0x500, "ObservingConditions.Humidity failed", ex),
        ).model_dump()


@router.get("/{devnum}/pressure", summary="")
async def pressure(devnum: int, params: AlpacaGetParams = Depends()):
    device = get_device(devnum)
    if not device.connected:
        return PropertyResponse.create(
            value=None,
            client_transaction_id=params.client_transaction_id,
            error=NotConnectedException(),
        ).model_dump()
    try:
        return PropertyResponse.create(
            value=device.pressure,
            client_transaction_id=params.client_transaction_id,
        ).model_dump()
    except ValueNotReadyError as ex:
        return PropertyResponse.create(
            value=None,
            client_transaction_id=params.client_transaction_id,
            error=ValueNotSetException(str(ex)),
        ).model_dump()
    except Exception as ex:
        return PropertyResponse.create(
            value=None,
            client_transaction_id=params.client_transaction_id,
            error=DriverException(0x500, "ObservingConditions.Pressure failed", ex),
        ).model_dump()


@router.get("/{devnum}/rainrate", summary="")
async def rainrate(devnum: int, params: AlpacaGetParams = Depends()):
    device = get_device(devnum)
    if not device.connected:
        return PropertyResponse.create(
            value=None,
            client_transaction_id=params.client_transaction_id,
            error=NotConnectedException(),
        ).model_dump()
    try:
        return PropertyResponse.create(
            value=device.rain_rate,
            client_transaction_id=params.client_transaction_id,
        ).model_dump()
    except ValueNotReadyError as ex:
        return PropertyResponse.create(
            value=None,
            client_transaction_id=params.client_transaction_id,
            error=ValueNotSetException(str(ex)),
        ).model_dump()
    except Exception as ex:
        return PropertyResponse.create(
            value=None,
            client_transaction_id=params.client_transaction_id,
            error=DriverException(0x500, "ObservingConditions.RainRate failed", ex),
        ).model_dump()


@router.get("/{devnum}/skybrightness", summary="")
async def skybrightness(devnum: int, params: AlpacaGetParams = Depends()):
    get_device(devnum)
    return PropertyResponse.create(
        value=None,
        client_transaction_id=params.client_transaction_id,
        error=NotImplementedException("SkyBrightness"),
    ).model_dump()


@router.get("/{devnum}/skyquality", summary="")
async def skyquality(devnum: int, params: AlpacaGetParams = Depends()):
    get_device(devnum)
    return PropertyResponse.create(
        value=None,
        client_transaction_id=params.client_transaction_id,
        error=NotImplementedException("SkyQuality"),
    ).model_dump()


@router.get("/{devnum}/skytemperature", summary="")
async def skytemperature(devnum: int, params: AlpacaGetParams = Depends()):
    get_device(devnum)
    return PropertyResponse.create(
        value=None,
        client_transaction_id=params.client_transaction_id,
        error=NotImplementedException("SkyTemperature"),
    ).model_dump()


@router.get("/{devnum}/starfwhm", summary="")
async def starfwhm(devnum: int, params: AlpacaGetParams = Depends()):
    get_device(devnum)
    return PropertyResponse.create(
        value=None,
        client_transaction_id=params.client_transaction_id,
        error=NotImplementedException("StarFWHM"),
    ).model_dump()


@router.get("/{devnum}/temperature", summary="")
async def temperature(devnum: int, params: AlpacaGetParams = Depends()):
    device = get_device(devnum)
    if not device.connected:
        return PropertyResponse.create(
            value=None,
            client_transaction_id=params.client_transaction_id,
            error=NotConnectedException(),
        ).model_dump()
    try:
        return PropertyResponse.create(
            value=device.temperature,
            client_transaction_id=params.client_transaction_id,
        ).model_dump()
    except ValueNotReadyError as ex:
        return PropertyResponse.create(
            value=None,
            client_transaction_id=params.client_transaction_id,
            error=ValueNotSetException(str(ex)),
        ).model_dump()
    except Exception as ex:
        return PropertyResponse.create(
            value=None,
            client_transaction_id=params.client_transaction_id,
            error=DriverException(0x500, "ObservingConditions.Temperature failed", ex),
        ).model_dump()


@router.get("/{devnum}/winddirection", summary="")
async def winddirection(devnum: int, params: AlpacaGetParams = Depends()):
    device = get_device(devnum)
    if not device.connected:
        return PropertyResponse.create(
            value=None,
            client_transaction_id=params.client_transaction_id,
            error=NotConnectedException(),
        ).model_dump()
    try:
        return PropertyResponse.create(
            value=device.wind_direction,
            client_transaction_id=params.client_transaction_id,
        ).model_dump()
    except ValueNotReadyError as ex:
        return PropertyResponse.create(
            value=None,
            client_transaction_id=params.client_transaction_id,
            error=ValueNotSetException(str(ex)),
        ).model_dump()
    except Exception as ex:
        return PropertyResponse.create(
            value=None,
            client_transaction_id=params.client_transaction_id,
            error=DriverException(0x500, "ObservingConditions.WindDirection failed", ex),
        ).model_dump()


@router.get("/{devnum}/windgust", summary="")
async def windgust(devnum: int, params: AlpacaGetParams = Depends()):
    device = get_device(devnum)
    if not device.connected:
        return PropertyResponse.create(
            value=None,
            client_transaction_id=params.client_transaction_id,
            error=NotConnectedException(),
        ).model_dump()
    try:
        return PropertyResponse.create(
            value=device.wind_gust,
            client_transaction_id=params.client_transaction_id,
        ).model_dump()
    except ValueNotReadyError as ex:
        return PropertyResponse.create(
            value=None,
            client_transaction_id=params.client_transaction_id,
            error=ValueNotSetException(str(ex)),
        ).model_dump()
    except Exception as ex:
        return PropertyResponse.create(
            value=None,
            client_transaction_id=params.client_transaction_id,
            error=DriverException(0x500, "ObservingConditions.WindGust failed", ex),
        ).model_dump()


@router.get("/{devnum}/windspeed", summary="")
async def windspeed(devnum: int, params: AlpacaGetParams = Depends()):
    device = get_device(devnum)
    if not device.connected:
        return PropertyResponse.create(
            value=None,
            client_transaction_id=params.client_transaction_id,
            error=NotConnectedException(),
        ).model_dump()
    try:
        return PropertyResponse.create(
            value=device.wind_speed,
            client_transaction_id=params.client_transaction_id,
        ).model_dump()
    except ValueNotReadyError as ex:
        return PropertyResponse.create(
            value=None,
            client_transaction_id=params.client_transaction_id,
            error=ValueNotSetException(str(ex)),
        ).model_dump()
    except Exception as ex:
        return PropertyResponse.create(
            value=None,
            client_transaction_id=params.client_transaction_id,
            error=DriverException(0x500, "ObservingConditions.WindSpeed failed", ex),
        ).model_dump()


################################
# IObservingConditions methods #
################################
@router.put("/{devnum}/refresh", summary="")
async def refresh(devnum: int, params: AlpacaPutParams = Depends(alpaca_put_params)):
    device = get_device(devnum)
    if not device.connected:
        return MethodResponse.create(
            client_transaction_id=params.client_transaction_id,
            error=NotConnectedException(),
        ).model_dump()
    try:
        device.refresh()
        return MethodResponse.create(
            client_transaction_id=params.client_transaction_id,
        ).model_dump()
    except Exception as ex:
        return MethodResponse.create(
            client_transaction_id=params.client_transaction_id,
            error=DriverException(0x500, "ObservingConditions.Refresh failed", ex),
        ).model_dump()


@router.get("/{devnum}/sensordescription", summary="")
async def sensordescription(devnum: int, params: AlpacaGetParams = Depends()):
    device = get_device(devnum)
    # SensorName is read case-insensitively from the query string per spec,
    # then validated *before* the connected check so bad values always
    # return 400 BadRequest, per ConformU.
    SensorName = params.get("SensorName") or ""
    if not SensorName:
        raise HTTPException(status_code=400, detail="SensorName query parameter is required.")
    if SensorName not in _VALID_SENSORS:
        raise HTTPException(status_code=400, detail=f"SensorName {SensorName!r} is not a valid sensor.")
    if not device.connected:
        return PropertyResponse.create(
            value=None,
            client_transaction_id=params.client_transaction_id,
            error=NotConnectedException(),
        ).model_dump()
    if SensorName in _UNAVAILABLE_SENSORS:
        return PropertyResponse.create(
            value=None,
            client_transaction_id=params.client_transaction_id,
            error=NotImplementedException(SensorName),
        ).model_dump()
    try:
        return PropertyResponse.create(
            value=device.sensor_description(SensorName),
            client_transaction_id=params.client_transaction_id,
        ).model_dump()
    except Exception as ex:
        return PropertyResponse.create(
            value=None,
            client_transaction_id=params.client_transaction_id,
            error=DriverException(0x500, "ObservingConditions.SensorDescription failed", ex),
        ).model_dump()


@router.get("/{devnum}/timesincelastupdate", summary="")
async def timesincelastupdate(devnum: int, params: AlpacaGetParams = Depends()):
    device = get_device(devnum)
    # SensorName is read case-insensitively from the query string per spec.
    # It's optional (empty means "any sensor"); if supplied it must be a
    # valid sensor name. Validate before the connected check so bad values
    # always return 400.
    SensorName = params.get("SensorName") or ""
    if SensorName and SensorName not in _VALID_SENSORS:
        raise HTTPException(status_code=400, detail=f"SensorName {SensorName!r} is not a valid sensor.")
    if not device.connected:
        return PropertyResponse.create(
            value=None,
            client_transaction_id=params.client_transaction_id,
            error=NotConnectedException(),
        ).model_dump()
    if SensorName in _UNAVAILABLE_SENSORS:
        return PropertyResponse.create(
            value=None,
            client_transaction_id=params.client_transaction_id,
            error=NotImplementedException(SensorName),
        ).model_dump()
    try:
        return PropertyResponse.create(
            value=device.time_since_last_update(SensorName),
            client_transaction_id=params.client_transaction_id,
        ).model_dump()
    except ValueNotReadyError as ex:
        return PropertyResponse.create(
            value=None,
            client_transaction_id=params.client_transaction_id,
            error=ValueNotSetException(str(ex)),
        ).model_dump()
    except Exception as ex:
        return PropertyResponse.create(
            value=None,
            client_transaction_id=params.client_transaction_id,
            error=DriverException(0x500, "ObservingConditions.TimeSinceLastUpdate failed", ex),
        ).model_dump()

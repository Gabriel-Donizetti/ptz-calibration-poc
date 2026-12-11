"""Geographic calibration in degrees; independent of the camera transport."""

import math


def finite(value: float, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f"{name} must be a finite number")
    return float(value)


def validate_coordinates(latitude: float, longitude: float) -> None:
    if not -90 <= finite(latitude, "latitude") <= 90:
        raise ValueError("Latitude must be between -90 and 90")
    if not -180 <= finite(longitude, "longitude") <= 180:
        raise ValueError("Longitude must be between -180 and 180")


def validate_sign(pan_sign: int) -> None:
    if type(pan_sign) is not int or pan_sign not in (-1, 1):
        raise ValueError("pan_sign must be +1 (clockwise) or -1 (counterclockwise)")


def normalize(angle: float) -> float:
    return finite(angle, "angle") % 360


def calculate_bearing(camera_lat: float, camera_lon: float,
                      reference_lat: float, reference_lon: float,
                      *, min_distance_m: float = 10) -> float:
    validate_coordinates(camera_lat, camera_lon)
    validate_coordinates(reference_lat, reference_lon)
    if finite(min_distance_m, "min_distance_m") <= 0:
        raise ValueError("Minimum reference distance must be positive")
    lat1, lat2 = map(math.radians, (camera_lat, reference_lat))
    delta_lon = math.radians(reference_lon - camera_lon)
    haversine = (math.sin((lat2 - lat1) / 2) ** 2
                 + math.cos(lat1) * math.cos(lat2) * math.sin(delta_lon / 2) ** 2)
    distance = 2 * 6371008.8 * math.asin(math.sqrt(max(0, min(1, haversine))))
    if distance < min_distance_m:
        raise ValueError("Reference is coincident or too close for calibration")
    x = math.sin(delta_lon) * math.cos(lat2)
    y = (math.cos(lat1) * math.sin(lat2)
         - math.sin(lat1) * math.cos(lat2) * math.cos(delta_lon))
    if math.hypot(x, y) < 1e-15 or abs(camera_lat) == 90:
        raise ValueError("Reference has no well-defined bearing")
    return math.degrees(math.atan2(x, y)) % 360


def calculate_north_pan(bearing: float, reference_pan: float, pan_sign: int) -> float:
    validate_sign(pan_sign)
    return normalize(normalize(reference_pan) - pan_sign * normalize(bearing))


def calculate_azimuth(current_pan: float, north_pan: float, pan_sign: int) -> float:
    validate_sign(pan_sign)
    return normalize(pan_sign * (normalize(current_pan) - normalize(north_pan)))


def geographic_to_pan(azimuth: float, north_pan: float, pan_sign: int) -> float:
    validate_sign(pan_sign)
    return normalize(normalize(north_pan) + pan_sign * normalize(azimuth))


def angular_error(actual: float, expected: float) -> float:
    return abs((normalize(actual) - normalize(expected) + 180) % 360 - 180)

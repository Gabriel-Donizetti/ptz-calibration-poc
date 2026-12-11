"""Small Digest-authenticated ISAPI adapter for the AbsoluteHigh XML format."""

from dataclasses import dataclass
import hashlib
import http.client
import ssl
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import (
    HTTPDigestAuthHandler, HTTPPasswordMgrWithDefaultRealm, HTTPRedirectHandler,
    HTTPSHandler, ProxyHandler, Request, build_opener,
)
import xml.etree.ElementTree as ET

from geography import finite, normalize


class CameraError(RuntimeError):
    pass


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise CameraError("Camera redirected the request; configure its exact URL")


def text(root: ET.Element, path: str) -> str:
    node = root.find(path)
    if node is None or node.text is None or not node.text.strip():
        raise CameraError(f"ISAPI XML is missing {path}")
    return node.text.strip()


def integer(root: ET.Element, path: str) -> int:
    try:
        return int(text(root, path))
    except ValueError:
        raise CameraError(f"Expected native integer at {path}") from None


@dataclass(frozen=True)
class Position:
    azimuth: int
    elevation: int
    zoom: int
    namespace: str


@dataclass(frozen=True)
class Limits:
    pan: tuple[int, int]
    tilt: tuple[int, int]
    zoom: tuple[int, int]

    def validate(self, position: Position) -> None:
        for name, value, limits in (
            ("Pan", position.azimuth, self.pan),
            ("Tilt", position.elevation, self.tilt),
            ("Zoom", position.zoom, self.zoom),
        ):
            if not limits[0] <= value <= limits[1]:
                raise CameraError(f"{name} is outside the advertised native limits")


class ISAPI:
    def __init__(self, url: str, username: str, password: str, *, angle_unit: str,
                 channel: int = 1, timeout: float = 5, ca_file: str | None = None):
        parsed = urlsplit(url)
        if (parsed.scheme not in ("http", "https") or not parsed.hostname
                or parsed.username is not None or parsed.password is not None
                or parsed.path not in ("", "/") or parsed.query or parsed.fragment):
            raise ValueError("URL must be an HTTP(S) origin without credentials or path")
        if type(channel) is not int or channel < 1:
            raise ValueError("Channel must be a positive integer")
        if angle_unit not in ("tenths", "degrees"):
            raise ValueError("Explicit angle unit must be tenths or degrees")
        if finite(timeout, "timeout") <= 0:
            raise ValueError("HTTP timeout must be positive")
        self.url = url.rstrip("/")
        self.channel = channel
        self.scale = 0.1 if angle_unit == "tenths" else 1.0
        self.angle_unit = angle_unit
        self.timeout = timeout
        manager = HTTPPasswordMgrWithDefaultRealm()
        manager.add_password(None, self.url + "/", username, password)
        self.opener = build_opener(
            ProxyHandler({}), HTTPDigestAuthHandler(manager), NoRedirect(),
            HTTPSHandler(context=ssl.create_default_context(cafile=ca_file)),
        )

    @property
    def channel_path(self) -> str:
        return f"/ISAPI/PTZCtrl/channels/{self.channel}"

    def request(self, method: str, path: str, payload: bytes | None = None) -> ET.Element:
        request = Request(self.url + path, data=payload, method=method,
                          headers={"Accept": "application/xml", "Content-Type": "application/xml"})
        try:
            with self.opener.open(request, timeout=self.timeout) as response:
                body = response.read(1024 * 1024 + 1)
                if not 200 <= response.status < 300:
                    raise CameraError(f"ISAPI {method} failed: HTTP {response.status}")
        except HTTPError as error:
            if error.code in (401, 403):
                raise CameraError(f"ISAPI {method}: HTTP {error.code} (authentication, permission, or unsupported operation)") from None
            raise CameraError(f"ISAPI {method}: HTTP {error.code}") from None
        except (URLError, OSError, http.client.HTTPException):
            raise CameraError("Camera connection, TLS validation, or timeout failed") from None
        if len(body) > 1024 * 1024:
            raise CameraError("ISAPI XML response is too large")
        try:
            root = ET.fromstring(body)
        except ET.ParseError:
            raise CameraError("Camera returned invalid XML") from None
        tag = root.tag.rsplit("}", 1)[-1]
        if tag == "ResponseStatus":
            if text(root, "{*}statusCode") not in ("0", "1"):
                raise CameraError("ISAPI rejected the operation (ResponseStatus)")
        return root

    def device(self) -> dict:
        root = self.request("GET", "/ISAPI/System/deviceInfo")
        serial = text(root, "{*}serialNumber")
        return {
            "model": text(root, "{*}model"),
            "firmware": text(root, "{*}firmwareVersion"),
            "device_fingerprint": hashlib.sha256(serial.encode()).hexdigest(),
        }

    def status(self) -> Position:
        root = self.request("GET", self.channel_path + "/status")
        if root.tag.rsplit("}", 1)[-1] != "PTZStatus":
            raise CameraError("Expected PTZStatus")
        position = Position(
            integer(root, "{*}AbsoluteHigh/{*}azimuth"),
            integer(root, "{*}AbsoluteHigh/{*}elevation"),
            integer(root, "{*}AbsoluteHigh/{*}absoluteZoom"),
            root.tag[1:].split("}")[0] if root.tag.startswith("{") else "",
        )
        if not 0 <= position.azimuth * self.scale <= 360 or position.zoom < 0:
            raise CameraError("Status is incompatible with the selected angle unit")
        return position

    def pan(self, position: Position) -> float:
        return normalize(position.azimuth * self.scale)

    def capabilities(self) -> Limits:
        root = self.request("GET", self.channel_path + "/capabilities")
        def interval(path):
            low, high = integer(root, path + "/{*}Min"), integer(root, path + "/{*}Max")
            if low > high:
                raise CameraError("Invalid ISAPI position limits")
            return low, high
        return Limits(
            interval("{*}AbsolutePanTiltPositionSpace/{*}XRange"),
            interval("{*}AbsolutePanTiltPositionSpace/{*}YRange"),
            interval("{*}AbsoluteZoomPositionSpace/{*}ZRange"),
        )

    def target(self, pan: float, current: Position, limits: Limits) -> Position:
        units_per_turn = round(360 / self.scale)
        native_pan = round(normalize(pan) / self.scale) % units_per_turn
        position = Position(native_pan, current.elevation, current.zoom, current.namespace)
        limits.validate(position)
        return position

    def absolute(self, target: Position, limits: Limits) -> None:
        limits.validate(target)
        if target.namespace:
            ET.register_namespace("", target.namespace)
        namespace = f"{{{target.namespace}}}" if target.namespace else ""
        root = ET.Element(namespace + "PTZData", {"version": "2.0"})
        high = ET.SubElement(root, namespace + "AbsoluteHigh")
        for name, value in (("azimuth", target.azimuth), ("elevation", target.elevation),
                            ("absoluteZoom", target.zoom)):
            ET.SubElement(high, namespace + name).text = str(value)
        response = self.request("PUT", self.channel_path + "/absolute",
                                ET.tostring(root, encoding="utf-8", xml_declaration=True))
        if response.tag.rsplit("}", 1)[-1] != "ResponseStatus":
            raise CameraError("Movement response is missing ResponseStatus")

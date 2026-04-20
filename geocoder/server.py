from __future__ import annotations

import json
import os
import urllib.error
import urllib.parse
import urllib.request
from http import HTTPStatus
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


BASE_DIR = Path(__file__).resolve().parent
ENV_PATH = BASE_DIR / ".env"


def load_env_file() -> None:
    if not ENV_PATH.exists():
        return

    for raw_line in ENV_PATH.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip("'").strip('"')
        if key and key not in os.environ:
            os.environ[key] = value


def json_response(handler: "GeocoderHandler", status: int, payload: dict) -> None:
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    handler.send_response(status)
    handler.send_header("Content-Type", "application/json; charset=utf-8")
    handler.send_header("Content-Length", str(len(body)))
    handler.end_headers()
    handler.wfile.write(body)


def read_json(handler: "GeocoderHandler") -> dict:
    length = int(handler.headers.get("Content-Length", "0"))
    raw_body = handler.rfile.read(length) if length > 0 else b"{}"
    if not raw_body:
        return {}
    return json.loads(raw_body.decode("utf-8"))


def request_json(url: str) -> dict:
    request = urllib.request.Request(
        url,
        headers={
            "Accept": "application/json",
            "User-Agent": "geocoder-proxy/1.0",
        },
    )
    with urllib.request.urlopen(request, timeout=20) as response:
        return json.loads(response.read().decode("utf-8"))


def geocode_amap(key: str, address: str, city: str) -> dict:
    key = key.strip() or os.environ.get("AMAP_KEY", "").strip()
    if not key:
        return {"success": False, "message": "未提供高德 Key。"}

    params = {"key": key, "address": address, "output": "JSON"}
    if city:
        params["city"] = city

    data = request_json("https://restapi.amap.com/v3/geocode/geo?" + urllib.parse.urlencode(params))
    if str(data.get("status")) != "1":
        return {"success": False, "message": data.get("info", "高德接口返回失败")}

    geocodes = data.get("geocodes") or []
    if not geocodes or not geocodes[0].get("location"):
        return {"success": False, "message": "无匹配结果"}

    first = geocodes[0]
    lon, lat = str(first["location"]).split(",")
    city_value = first.get("city", "")
    if isinstance(city_value, list):
        city_value = "".join(city_value)

    return {
        "success": True,
        "matched_address": first.get("formatted_address") or address,
        "lat": float(lat),
        "lon": float(lon),
        "level": first.get("level", ""),
        "adcode": first.get("adcode", ""),
        "province": first.get("province", ""),
        "city": city_value,
        "district": first.get("district", ""),
        "message": "",
    }


def geocode_baidu(ak: str, address: str, city: str) -> dict:
    ak = ak.strip() or os.environ.get("BAIDU_AK", "").strip()
    if not ak:
        return {"success": False, "message": "未提供百度 AK。"}

    params = {
        "address": address,
        "output": "json",
        "ak": ak,
        "ret_coordtype": "bd09ll",
    }
    if city:
        params["city"] = city

    data = request_json("https://api.map.baidu.com/geocoding/v3/?" + urllib.parse.urlencode(params))
    if int(data.get("status", -1)) != 0:
        return {"success": False, "message": data.get("msg", f"百度接口返回状态码 {data.get('status')}")}

    result = data.get("result") or {}
    location = result.get("location") or {}
    if "lat" not in location or "lng" not in location:
        return {"success": False, "message": "无匹配结果"}

    return {
        "success": True,
        "matched_address": f"{address} ({result.get('level', '')})" if result.get("level") else address,
        "lat": float(location["lat"]),
        "lon": float(location["lng"]),
        "precise": str(result.get("precise", "")),
        "confidence": str(result.get("confidence", "")),
        "comprehension": str(result.get("comprehension", "")),
        "level": result.get("level", ""),
        "message": "",
    }


class GeocoderHandler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(BASE_DIR), **kwargs)

    def do_POST(self) -> None:
        if self.path not in {"/api/geocode/amap", "/api/geocode/baidu"}:
            json_response(self, HTTPStatus.NOT_FOUND, {"error": "接口不存在"})
            return

        try:
            payload = read_json(self)
        except json.JSONDecodeError:
            json_response(self, HTTPStatus.BAD_REQUEST, {"error": "请求体不是合法 JSON"})
            return

        key = str(payload.get("key", "")).strip()
        address = str(payload.get("address", "")).strip()
        city = str(payload.get("city", "")).strip()
        if not address:
            json_response(self, HTTPStatus.BAD_REQUEST, {"error": "address 不能为空"})
            return

        try:
            result = geocode_amap(key, address, city) if self.path == "/api/geocode/amap" else geocode_baidu(key, address, city)
        except urllib.error.HTTPError as exc:
            json_response(self, HTTPStatus.BAD_GATEWAY, {"error": f"上游接口 HTTP 错误：{exc.code}"})
            return
        except urllib.error.URLError as exc:
            json_response(self, HTTPStatus.BAD_GATEWAY, {"error": f"上游接口连接失败：{exc.reason}"})
            return
        except Exception as exc:  # noqa: BLE001
            json_response(self, HTTPStatus.INTERNAL_SERVER_ERROR, {"error": str(exc)})
            return

        json_response(self, HTTPStatus.OK, result)

    def log_message(self, format: str, *args) -> None:
        return


def main() -> None:
    load_env_file()
    host = os.environ.get("GEOCODER_HOST", "0.0.0.0")
    port = int(os.environ.get("PORT") or os.environ.get("GEOCODER_PORT", "8000"))

    server = ThreadingHTTPServer((host, port), GeocoderHandler)
    print(f"地理编码代理服务已启动：http://{host}:{port}/")
    print(f"高德页面：http://{host}:{port}/index.html")
    print(f"百度页面：http://{host}:{port}/baidu.html")
    server.serve_forever()


if __name__ == "__main__":
    main()

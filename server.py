from mcp.server.fastmcp import FastMCP
from urllib.parse import urlparse
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple
import re
import os
import httpx

# Load .env variables
from dotenv import load_dotenv
load_dotenv()

mcp = FastMCP("Demo", json_response=True)
NWS_API_BASE = "https://api.weather.gov"
DEFAULT_WEATHER_MODELS_RAW = os.getenv("WEATHER_DEFAULT_MODELS", "nbm,gfs,hrrr")
DEFAULT_WEATHER_MODELS = tuple(
    model.strip().lower()
    for model in DEFAULT_WEATHER_MODELS_RAW.split(",")
    if model.strip()
) or ("nbm",)


class WeatherProviderError(Exception):
    """Raised when a downstream weather provider cannot return data."""


@mcp.tool()
def add(a: int, b: int) -> int:
    """Add two numbers"""
    return a + b

@mcp.resource("greeting://{name}")
def get_greeting(name: str) -> str:
    """Get a personalized greeting"""
    return f"Hello, {name}!"

@mcp.prompt()
def greet_user(name: str, style: str = "friendly") -> str:
    """Generate a greeting prompt"""
    styles = {
        "friendly": "Please write a warm, warm greeting",
        "formal": "Please write a formal, professional greeting",
        "casual": "Please write a casual greeting",
    }
    return f"{styles.get(style, styles['friendly'])} for someone named {name}."

@mcp.tool()
def check_url(url: str) -> dict:
    """
    Perform a safety assessment of a URL.

    - Offline heuristics (structure / keywords / IP / HTTP vs HTTPS)
    - Optional online reputation lookup (e.g., VirusTotal) if VT_API_KEY is set

    NOTE: This is just an example and NOT a full replacement for enterprise URL
    filtering or secure email gateways.
    """
    original_url = url
    if "://" not in url:
        url = "http://" + url

    parsed = urlparse(url)
    domain = parsed.hostname or ""
    path = parsed.path or ""
    query = parsed.query or ""

    # --- Offline heuristics ---
    reasons = []
    score = 0

    if "://" not in original_url:
        score += 1
        reasons.append("No explicit scheme (http/https) provided.")

    # Raw IPv4
    if re.fullmatch(r"\d{1,3}(\.\d{1,3}){3}", domain):
        score += 2
        reasons.append("Domain is a raw IP address (often used in phishing).")

    # Long domain
    if len(domain) > 45:
        score += 1
        reasons.append("Very long domain name.")

    # Many subdomains
    if domain.count(".") >= 4:
        score += 1
        reasons.append("Many subdomains (can be used to obscure real domain).")

    # Phishy keywords
    suspicious_keywords = ["login", "verify", "update", "secure", "paypal", "bank"]
    lower_url = url.lower()
    if any(k in lower_url for k in suspicious_keywords):
        score += 1
        reasons.append("Contains common phishing keywords in URL.")

    # '@' trick
    if "@" in original_url:
        score += 2
        reasons.append("Contains '@' in URL (can hide real destination).")

    # HTTP vs HTTPS
    if parsed.scheme == "http":
        score += 1
        reasons.append("Uses HTTP instead of HTTPS.")

    suspicious = score >= 3

    result: dict = {
        "url": original_url,
        "normalized_url": url,
        "domain": domain,
        "path": path,
        "query": query,
        "heuristic_score": score,
        "heuristic_suspicious": suspicious,
        "heuristic_reasons": reasons,
    }

    # --- Optional online reputation lookup ---
    vt_api_key = os.getenv("VT_API_KEY")
    if vt_api_key:
        try:
            vt_data = vt_lookup(url)
            result["virustotal"] = vt_data
        except Exception as e:
            result["virustotal"] = {"error": str(e)}

    return result

def vt_lookup(url: str) -> dict:
    api_key = os.getenv("VT_API_KEY")
    if not api_key:
        return {"error": "VT_API_KEY is not set"}

    submit_url = "https://www.virustotal.com/api/v3/urls"
    headers = {"x-apikey": api_key}

    # 1) Submit URL for scanning
    try:
        resp = httpx.post(submit_url, data={"url": url}, headers=headers, timeout=10)
        resp.raise_for_status()
        data = resp.json()
    except Exception as e:
        return {"error": f"VT submit failed: {e}"}

    analysis_id = data.get("data", {}).get("id")
    if not analysis_id:
        return {"error": "VT response missing analysis ID"}

    # 2) Retrieve the analysis report
    analysis_url = f"https://www.virustotal.com/api/v3/analyses/{analysis_id}"
    try:
        resp = httpx.get(analysis_url, headers=headers, timeout=10)
        resp.raise_for_status()
        report = resp.json()
    except Exception as e:
        return {"error": f"VT report fetch failed: {e}"}

    stats = (
        report.get("data", {})
        .get("attributes", {})
        .get("stats", {})
    )

    malicious = stats.get("malicious", 0)
    suspicious = stats.get("suspicious", 0)

    if malicious > 0:
        verdict = "malicious"
    elif suspicious > 0:
        verdict = "suspicious"
    else:
        verdict = "clean"

    return {
        "verdict": verdict,
        "stats": stats,
        "raw_analysis_id": analysis_id,
    }


def _nws_headers() -> Dict[str, str]:
    user_agent = os.getenv("NWS_USER_AGENT")
    if not user_agent:
        raise WeatherProviderError(
            "Set NWS_USER_AGENT in your .env with contact info per weather.gov requirements."
        )
    return {
        "User-Agent": user_agent,
        "Accept": "application/geo+json",
    }


def _validate_coordinates(latitude: float, longitude: float) -> Tuple[float, float]:
    try:
        lat = float(latitude)
        lon = float(longitude)
    except (TypeError, ValueError) as exc:
        raise WeatherProviderError("Latitude and longitude must be numeric.") from exc

    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        raise WeatherProviderError("Latitude must be between -90 and 90, longitude between -180 and 180.")
    return lat, lon


def _download_json(url: str, headers: Dict[str, str], label: str) -> Dict[str, Any]:
    if not url:
        raise WeatherProviderError(f"{label} URL is missing.")
    try:
        resp = httpx.get(url, headers=headers, timeout=15.0)
        resp.raise_for_status()
        return resp.json()
    except Exception as exc:
        raise WeatherProviderError(f"{label} request failed: {exc}") from exc


def _condense_period(period: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "name": period.get("name"),
        "startTime": period.get("startTime"),
        "temperature": period.get("temperature"),
        "temperatureUnit": period.get("temperatureUnit"),
        "windSpeed": period.get("windSpeed"),
        "windDirection": period.get("windDirection"),
        "shortForecast": period.get("shortForecast"),
        "detailedForecast": period.get("detailedForecast"),
        "probabilityOfPrecipitation": (
            (period.get("probabilityOfPrecipitation") or {}).get("value")
        ),
    }


def fetch_nbm_forecast(latitude: float, longitude: float, include_hourly: bool = False) -> Dict[str, Any]:
    headers = _nws_headers()
    lat, lon = _validate_coordinates(latitude, longitude)
    points_url = f"{NWS_API_BASE}/points/{lat},{lon}"
    point_data = _download_json(points_url, headers, "NWS points lookup")
    props = point_data.get("properties", {})

    relative = props.get("relativeLocation", {}).get("properties", {})
    city = relative.get("city")
    state = relative.get("state")
    location_label = ", ".join(part for part in [city, state] if part) or props.get("forecastOffice", "Unknown")

    forecast_url = props.get("forecast")
    hourly_url = props.get("forecastHourly")
    forecast_data = _download_json(forecast_url, headers, "NWS forecast")
    periods = [
        _condense_period(period)
        for period in forecast_data.get("properties", {}).get("periods", [])[:6]
    ]

    hourly_periods: Optional[List[Dict[str, Any]]] = None
    if include_hourly and hourly_url:
        hourly_data = _download_json(hourly_url, headers, "NWS hourly forecast")
        hourly_periods = [
            _condense_period(period)
            for period in hourly_data.get("properties", {}).get("periods", [])[:6]
        ]

    return {
        "location_label": location_label,
        "source": "weather.gov (National Blend of Models)",
        "periods": periods,
        "hourly": hourly_periods,
        "notes": "See https://www.weather.gov/documentation/services-web-api for units & details.",
    }


def fetch_unconfigured_model(model_name: str, *_args, **_kwargs) -> Dict[str, Any]:
    env_url = f"{model_name.upper()}_WEATHER_URL"
    env_key = f"{model_name.upper()}_WEATHER_API_KEY"
    raise WeatherProviderError(
        f"No {model_name.upper()} provider configured. Set {env_url} (and {env_key} if needed) in your .env."
    )


WEATHER_MODEL_FETCHERS = {
    "nbm": fetch_nbm_forecast,
    "gfs": lambda *args, **kwargs: fetch_unconfigured_model("gfs", *args, **kwargs),
    "hrrr": lambda *args, **kwargs: fetch_unconfigured_model("hrrr", *args, **kwargs),
}


@mcp.tool()
def get_weather_outlook(
    latitude: float,
    longitude: float,
    models: Optional[List[str]] = None,
    include_hourly: bool = False,
) -> Dict[str, Any]:
    """
    Aggregate short-term forecasts from configured weather models.

    Args:
        latitude: Decimal degrees.
        longitude: Decimal degrees.
        models: Optional list of model identifiers (e.g., ["nbm", "gfs", "hrrr"]).
        include_hourly: Include additional hourly slices when the provider supports it.
    """

    lat, lon = _validate_coordinates(latitude, longitude)
    requested = models or list(DEFAULT_WEATHER_MODELS)
    requested = [model.strip().lower() for model in requested if model]
    if not requested:
        raise WeatherProviderError("Provide at least one model name.")

    reports: List[Dict[str, Any]] = []
    location_label: Optional[str] = None

    for model_name in requested:
        fetcher = WEATHER_MODEL_FETCHERS.get(model_name)
        if not fetcher:
            reports.append(
                {
                    "model": model_name,
                    "status": "error",
                    "message": f"Model '{model_name}' is not registered on the server.",
                }
            )
            continue

        try:
            payload = fetcher(lat, lon, include_hourly=include_hourly)
        except WeatherProviderError as exc:
            reports.append(
                {"model": model_name, "status": "error", "message": str(exc)}
            )
            continue

        if not location_label:
            location_label = payload.get("location_label")

        reports.append(
            {
                "model": model_name,
                "status": "ok",
                "source": payload.get("source"),
                "periods": payload.get("periods"),
                "hourly": payload.get("hourly"),
                "notes": payload.get("notes"),
            }
        )

    return {
        "latitude": lat,
        "longitude": lon,
        "location_label": location_label or f"{lat:.3f},{lon:.3f}",
        "models_requested": requested,
        "reports": reports,
        "generated_at": datetime.utcnow().isoformat(timespec="seconds") + "Z",
    }

# main http transport thing

if __name__ == "__main__":
    mcp.run(transport="streamable-http")

import argparse
import asyncio
import json
import os
from datetime import datetime, timedelta
from typing import List
from zoneinfo import ZoneInfo

import httpx
from dotenv import load_dotenv
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client

load_dotenv()

MCP_SERVER_URL = os.getenv("MCP_SERVER_URL", "http://127.0.0.1:8000/mcp")
WEATHER_TOOL_NAME = os.getenv("WEATHER_TOOL_NAME", "get_weather_outlook")
DEFAULT_MODELS = [
    model.strip().lower()
    for model in os.getenv("WEATHER_DEFAULT_MODELS", "nbm,gfs,hrrr").split(",")
    if model.strip()
] or ["nbm"]
DEFAULT_LAT = float(os.getenv("WEATHER_DEFAULT_LAT", "35.2271"))
DEFAULT_LON = float(os.getenv("WEATHER_DEFAULT_LON", "-80.8431"))
DEFAULT_LABEL = os.getenv("WEATHER_DEFAULT_LABEL", "Charlotte, NC")

TWILIO_ACCOUNT_SID = os.getenv("TWILIO_ACCOUNT_SID")
TWILIO_AUTH_TOKEN = os.getenv("TWILIO_AUTH_TOKEN")
TWILIO_FROM_NUMBER = os.getenv("TWILIO_FROM_NUMBER")
WEATHER_ALERT_TO = os.getenv("WEATHER_ALERT_TO")


async def call_weather_tool(
    latitude: float,
    longitude: float,
    models: List[str],
    include_hourly: bool,
) -> dict:
    client_context = streamablehttp_client(MCP_SERVER_URL)
    read_stream, write_stream, _ = await client_context.__aenter__()
    session_context = ClientSession(read_stream, write_stream)
    session = await session_context.__aenter__()

    try:
        await session.initialize()
        result = await session.call_tool(
            WEATHER_TOOL_NAME,
            {
                "latitude": latitude,
                "longitude": longitude,
                "models": models,
                "include_hourly": include_hourly,
            },
        )
        raw = getattr(result.content[0], "text", "{}") if result.content else "{}"
        return json.loads(raw)
    finally:
        await session_context.__aexit__(None, None, None)
        await client_context.__aexit__(None, None, None)


def build_sms_body(payload: dict) -> str:
    label = payload.get("location_label", DEFAULT_LABEL)
    pieces = [f"{label} forecast ({payload.get('generated_at', 'now')}):"]
    for report in payload.get("reports", []):
        model = (report.get("model") or "model").upper()
        status = report.get("status", "ok")
        if status != "ok":
            pieces.append(f"{model}: {report.get('message', 'no data')}")
            continue

        periods = report.get("periods") or []
        if not periods:
            pieces.append(f"{model}: no period data")
            continue

        primary = periods[0]
        text = f"{primary.get('name')}: {primary.get('temperature')}{primary.get('temperatureUnit','')} and {primary.get('shortForecast')}"
        precip = primary.get("probabilityOfPrecipitation")
        if isinstance(precip, (int, float)):
            text += f", precip {precip:.0f}%"
        pieces.append(f"{model}: {text}")

    return "\n".join(pieces)


async def send_sms(message: str) -> None:
    print("[WeatherNotify] SMS sending is disabled (cost-saving mode). Here's the message body:\n")
    print(message)
    # --- Twilio implementation (leave commented until ready) ---
    # if not all([TWILIO_ACCOUNT_SID, TWILIO_AUTH_TOKEN, TWILIO_FROM_NUMBER, WEATHER_ALERT_TO]):
    #     print("[WeatherNotify] Twilio credentials missing; printing message instead.\n")
    #     print(message)
    #     return
    #
    # url = f"https://api.twilio.com/2010-04-01/Accounts/{TWILIO_ACCOUNT_SID}/Messages.json"
    # async with httpx.AsyncClient(timeout=15.0) as client:
    #     resp = await client.post(
    #         url,
    #         data={
    #             "To": WEATHER_ALERT_TO,
    #             "From": TWILIO_FROM_NUMBER,
    #             "Body": message[:1600],
    #         },
    #         auth=(TWILIO_ACCOUNT_SID, TWILIO_AUTH_TOKEN),
    #     )
    #     resp.raise_for_status()
    # print(f"[WeatherNotify] SMS sent to {WEATHER_ALERT_TO}.")


async def run_job(include_hourly: bool) -> None:
    payload = await call_weather_tool(DEFAULT_LAT, DEFAULT_LON, DEFAULT_MODELS, include_hourly)
    message = build_sms_body(payload)
    await send_sms(message)


def seconds_until(hour: int, minute: int, tz_name: str) -> float:
    tz = ZoneInfo(tz_name)
    now = datetime.now(tz)
    run_at = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if run_at <= now:
        run_at = run_at + timedelta(days=1)
    return (run_at - now).total_seconds()


async def scheduler(hour: int, minute: int, tz_name: str, include_hourly: bool) -> None:
    while True:
        wait_seconds = seconds_until(hour, minute, tz_name)
        print(f"[WeatherNotify] Sleeping {wait_seconds/3600:.2f} hours until next alert...")
        await asyncio.sleep(wait_seconds)
        try:
            await run_job(include_hourly)
        except Exception as exc:  # pylint: disable=broad-except
            print(f"[WeatherNotify] Job failed: {exc}")


async def main() -> None:
    parser = argparse.ArgumentParser(description="Push MCP weather summaries over SMS.")
    parser.add_argument("--once", action="store_true", help="Send a single update and exit.")
    parser.add_argument("--hour", type=int, default=int(os.getenv("WEATHER_ALERT_HOUR", "7")), help="Hour of day (0-23).")
    parser.add_argument("--minute", type=int, default=int(os.getenv("WEATHER_ALERT_MINUTE", "0")), help="Minute of hour.")
    parser.add_argument("--tz", default=os.getenv("WEATHER_ALERT_TZ", "America/New_York"), help="IANA timezone name.")
    parser.add_argument("--hourly", action="store_true", help="Include hourly slices when available.")
    args = parser.parse_args()

    if args.once:
        await run_job(include_hourly=args.hourly)
    else:
        await scheduler(args.hour, args.minute, args.tz, include_hourly=args.hourly)


if __name__ == "__main__":
    asyncio.run(main())

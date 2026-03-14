import asyncio
import json
from typing import Optional
import os
import re

import httpx
from dotenv import load_dotenv
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client

load_dotenv()

# 🔧 Change this to whatever model you have pulled in Ollama
OLLAMA_MODEL = "gpt-oss:20b"          # e.g. "llama3", "llama3.1", "qwen2.5", etc.
OLLAMA_CHAT_URL = "http://localhost:11434/api/chat"

MCP_SERVER_URL = "http://127.0.0.1:8000/mcp"  # Your FastMCP server

WEATHER_TOOL_NAME = os.getenv("WEATHER_TOOL_NAME", "get_weather_outlook")
DEFAULT_WEATHER_MODELS = [
    model.strip().lower()
    for model in os.getenv("WEATHER_DEFAULT_MODELS", "nbm,gfs,hrrr").split(",")
    if model.strip()
] or ["nbm"]
DEFAULT_LAT = float(os.getenv("WEATHER_DEFAULT_LAT", "35.2271"))
DEFAULT_LON = float(os.getenv("WEATHER_DEFAULT_LON", "-80.8431"))
DEFAULT_LOCATION_LABEL = os.getenv("WEATHER_DEFAULT_LABEL", "Charlotte, NC")
WEATHER_KEYWORDS = [
    "weather",
    "forecast",
    "rain",
    "snow",
    "umbrella",
    "temperature",
    "wind",
    "hrrr",
    "gfs",
    "nbm",
]


def summarize_weather_payload(payload: dict) -> str:
    location_label = payload.get("location_label", f"{payload.get('latitude')},{payload.get('longitude')}")
    generated_at = payload.get("generated_at", "")
    lines = [
        f"Weather outlook for {location_label} (generated {generated_at})."
    ]

    reports = payload.get("reports") or []
    if not reports:
        return "\n".join(lines + ["No model data returned."])

    for report in reports:
        model = (report.get("model") or "unknown").upper()
        status = report.get("status", "ok")

        if status != "ok":
            lines.append(f"- {model}: {report.get('message', 'no data available')}")
            continue

        periods = report.get("periods") or []
        if periods:
            lines.append(f"- {model}: {report.get('source', 'provider')}")
            for period in periods[:2]:
                temp = period.get("temperature")
                unit = period.get("temperatureUnit", "")
                short = period.get("shortForecast", "")
                precip = period.get("probabilityOfPrecipitation")
                precip_txt = f", precip {precip:.0f}%" if isinstance(precip, (int, float)) and precip is not None else ""
                lines.append(
                    f"    {period.get('name')}: {temp}{unit} / {short}{precip_txt} (wind {period.get('windSpeed')} {period.get('windDirection')})"
                )
        else:
            lines.append(f"- {model}: No period data returned.")

        notes = report.get("notes")
        if notes:
            lines.append(f"    note: {notes}")

    return "\n".join(lines)


class MCPHost:
    """
    Tiny "host" that glues:
    - Ollama (LLM)
    - Your MCP server (tools)
    """

    def __init__(self, server_url: str):
        self.server_url = server_url
        self.session: Optional[ClientSession] = None
        self.client_context = None
        self.session_context = None
        self.tools = []

    async def connect(self) -> None:
        """
        Connect to the MCP server over Streamable HTTP and list tools.
        """
        print(f"[Host] Connecting to MCP server at {self.server_url} ...")
        self.client_context = streamablehttp_client(self.server_url)
        read_stream, write_stream, _ = await self.client_context.__aenter__()

        self.session_context = ClientSession(read_stream, write_stream)
        self.session = await self.session_context.__aenter__()

        await self.session.initialize()
        resp = await self.session.list_tools()
        self.tools = resp.tools

        print("[Host] Connected. Tools available:")
        if not self.tools:
            print("  (no tools found!)")
        for t in self.tools:
            print(f"  - {t.name}: {t.description}")

    async def close(self) -> None:
        """
        Cleanly close MCP session + stream contexts.
        """
        print("[Host] Shutting down...")
        if self.session_context:
            await self.session_context.__aexit__(None, None, None)
        if self.client_context:
            await self.client_context.__aexit__(None, None, None)

    async def decide_with_ollama(self, user_input: str) -> dict:
        """
        Ask Ollama whether to call a tool or just answer directly.

        Returns a dict like:
          {"tool": "add", "args": {"a": 2, "b": 3}}
          {"tool": "check_url", "args": {"url": "http://example.com"}}
        or:
          {"tool": null, "answer": "some natural language answer"}
        """

        # 🔁 Simple heuristic fallback BEFORE hitting the LLM:
        # If the user clearly wants a URL check, just call check_url directly.
        lowered = user_input.lower()
        url_match = re.search(
            r"\bhttps?://[^\s]+|\b[a-z0-9.-]+\.[a-z]{2,}\b",
            lowered,
        )

        if url_match and any(
            kw in lowered
            for kw in ["check url", "check this url", "check the url", "safe", "safety", "suspicious"]
        ):
            url_str = url_match.group(0)
            # strip trailing punctuation if we matched like "apple.com."
            url_str = url_str.rstrip(".,);]")
            return {"tool": "check_url", "args": {"url": url_str}}

        if any(keyword in lowered for keyword in WEATHER_KEYWORDS):
            return {
                "tool": WEATHER_TOOL_NAME,
                "args": {
                    "latitude": DEFAULT_LAT,
                    "longitude": DEFAULT_LON,
                    "models": DEFAULT_WEATHER_MODELS,
                    "include_hourly": False,
                },
            }

        system_prompt = """
You are an AI assistant that can optionally call tools.

You have access to THREE tools:

1) add(a: int, b: int) -> int
   - Use this when the user asks you to add two integers.

2) check_url(url: str) -> dict
   - Use this when the user asks you to check, evaluate, or assess a URL or link
     for safety, suspiciousness, or whether it may be malicious or phishing.

3) get_weather_outlook(latitude: float, longitude: float, models: Optional[list], include_hourly: bool)
   - Use this when the user asks for a weather forecast, mentions rain/snow/temperature,
     or requests model comparisons (NBM, GFS, HRRR, etc.).

Your job:
- Read the user's request.

If they are asking you to add two numbers, respond ONLY with:
  {"tool": "add", "args": {"a": 2, "b": 3}}

If they are asking you to check a URL, respond ONLY with:
  {"tool": "check_url", "args": {"url": "<the URL they gave you>"}}

If they are asking something else, respond ONLY with:
  {"tool": null, "answer": "<your natural language answer>"}

Examples:

User: "add 2 and 5"
Assistant: {"tool": "add", "args": {"a": 2, "b": 5}}

User: "please check url apple.com"
Assistant: {"tool": "check_url", "args": {"url": "apple.com"}}

User: "is https://google.com a safe link?"
Assistant: {"tool": "check_url", "args": {"url": "https://google.com"}}

User: "what's the weather tomorrow morning in Charlotte?"
Assistant: {"tool": "get_weather_outlook", "args": {"latitude": 35.2271, "longitude": -80.8431, "models": ["nbm","gfs","hrrr"], "include_hourly": false}}

User: "who are you?"
Assistant: {"tool": null, "answer": "I am an AI assistant that can also use tools when needed."}

Rules:
- Output MUST be valid JSON.
- Do NOT include any explanation, markdown, comments, or extra text.
- Do NOT wrap the JSON in backticks.
- Do NOT include chain-of-thought or reasoning text.
"""

        payload = {
            "model": OLLAMA_MODEL,
            "stream": False,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_input},
            ],
        }

        async with httpx.AsyncClient() as client:
            resp = await client.post(
                OLLAMA_CHAT_URL, json=payload, timeout=120
            )
            resp.raise_for_status()
            data = resp.json()

        # Ollama chat responses look like:
        # { "message": { "role": "assistant", "content": "..." }, ... }
        content = data["message"]["content"]
        print(f"[Host] Raw Ollama content: {content!r}")  # 🔍 helpful debug
        try:
            decision = json.loads(content)
        except json.JSONDecodeError:
            # If the model didn't follow instructions, just treat it as a plain answer.
            return {"tool": None, "answer": content}

        return decision

    async def process_query(self, user_input: str) -> str:
        decision = await self.decide_with_ollama(user_input)
        tool_name = decision.get("tool")

        if tool_name:
            args = decision.get("args", {}) or {}
            print(f"[Host] Calling MCP tool '{tool_name}' with args={args!r}")

            result = await self.session.call_tool(tool_name, args)

            # MCP client's result.content is usually a list of TextContent objects
            if tool_name == "check_url":
                # Grab JSON string from the first TextContent
                if result.content:
                    raw = getattr(result.content[0], "text", "{}")
                else:
                    raw = "{}"

                try:
                    data = json.loads(raw)
                except json.JSONDecodeError:
                    return f"Raw check_url output (could not parse JSON): {raw!r}"

                # Build a simple human-readable summary
                url = data.get("url")
                heuristic_score = data.get("heuristic_score")
                heuristic_suspicious = data.get("heuristic_suspicious")
                reasons = data.get("heuristic_reasons", [])
                vt = data.get("virustotal", {})

                verdict = vt.get("verdict", "unknown")
                stats = vt.get("stats", {})
                mal = stats.get("malicious", 0)
                sus = stats.get("suspicious", 0)
                harmless = stats.get("harmless", 0)

                summary_lines = [
                    f"URL: {url}",
                    f"Heuristic score: {heuristic_score} (suspicious={heuristic_suspicious})",
                ]
                if reasons:
                    summary_lines.append("Heuristic reasons:")
                    summary_lines.extend([f"  - {r}" for r in reasons])

                summary_lines.append(
                    f"VirusTotal verdict: {verdict} "
                    f"(malicious={mal}, suspicious={sus}, harmless={harmless})"
                )

                return "\n".join(summary_lines)

            if tool_name == WEATHER_TOOL_NAME:
                if result.content:
                    raw = getattr(result.content[0], "text", "{}")
                else:
                    raw = "{}"

                try:
                    data = json.loads(raw)
                except json.JSONDecodeError:
                    return f"Raw weather output (could not parse JSON): {raw!r}"

                return summarize_weather_payload(data)

            # Default behavior for other tools (like add)
            return f"Tool `{tool_name}` returned: {result.content!r}"
        else:
            return decision.get("answer", "(no answer produced)")

    async def chat_loop(self) -> None:
        """
        Simple REPL in the terminal.
        """
        print()
        print("Type something like:  'add 2 and 5'")
        print("Type 'exit' or 'quit' to stop.")
        print()

        while True:
            try:
                user_input = input("You: ").strip()
            except (EOFError, KeyboardInterrupt):
                break

            if user_input.lower() in {"exit", "quit"}:
                break

            answer = await self.process_query(user_input)
            print(f"Assistant: {answer}")
            print()


async def main() -> None:
    host = MCPHost(MCP_SERVER_URL)
    try:
        await host.connect()
        await host.chat_loop()
    finally:
        await host.close()


if __name__ == "__main__":
    asyncio.run(main())

# learning-mcp

Small playground for running a FastMCP server locally, pointing an Ollama-hosted LLM at the tools, and now testing weather-alert flows.

## Components
- `server.py` – FastMCP server with demo tools (`add`, `check_url`, greetings) plus the new `get_weather_outlook` tool that pulls National Blend of Models (weather.gov) data and leaves hooks for GFS/HRRR integrations.
- `hosts.py` – lightweight MCP host that chats with Ollama, heuristically picks between the tools, and prints nicely formatted URL or weather summaries.
- `notify_weather.py` – optional scheduler that calls the MCP weather tool once (for testing) or every morning, then pushes the summary over Twilio SMS (or just logs if credentials are missing).

## Environment
Create a `.env` with at least:

```
# Required for weather.gov calls (per https://www.weather.gov/documentation/services-web-api)
NWS_USER_AGENT="learning-mcp-weather (contact@example.com)"

# Default target location/models
WEATHER_DEFAULT_LAT=35.2271
WEATHER_DEFAULT_LON=-80.8431
WEATHER_DEFAULT_LABEL="Charlotte, NC"
WEATHER_DEFAULT_MODELS="nbm,gfs,hrrr"

# Twilio (optional; notify_weather.py logs instead if these are missing)
TWILIO_ACCOUNT_SID="ACxxxxxxxx"
TWILIO_AUTH_TOKEN="xxxxxxxx"
TWILIO_FROM_NUMBER="+1xxxxxxxxxx"
WEATHER_ALERT_TO="+1xxxxxxxxxx"

```

Keep `.env` out of git (already covered by `.gitignore`). Any extra provider keys can follow the `MODEL_WEATHER_URL` / `MODEL_WEATHER_API_KEY` naming that the skeleton expects.

## Usage (step-by-step)
1. **Activate your virtualenv (if needed)**  
   ```powershell
   .venv\Scripts\activate
   ```
2. **Start the MCP server**  
   ```powershell
   python server.py
   ```
3. **Run the Ollama host in another terminal**  
   ```powershell
   python hosts.py
   ```  
   Ask things like `check url example.com` or `what's the weather tomorrow morning?` and the host will automatically choose the right tool.
4. **Fetch weather data only (no SMS costs)**  
   ```powershell
   python notify_weather.py --once --hourly
   ```  
   The script currently prints the text body instead of sending an SMS; uncomment the Twilio block when you’re ready to enable delivery.
5. **Schedule daily alerts (optional)**  
   ```powershell
   python notify_weather.py --hour 7 --minute 0 --tz America/New_York
   ```  
   Leave out `--once` to keep the scheduler running. Combine with Task Scheduler/systemd if you want it to start automatically on boot.

## Next ideas
- Wire real APIs for GFS/HRRR (or third-party providers) by filling in `GFS_WEATHER_URL`, `GFS_WEATHER_API_KEY`, etc.
- Expand the host with more tool-aware heuristics (finance feeds, security lookups, etc.).

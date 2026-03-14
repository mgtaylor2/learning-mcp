from mcp.server.fastmcp import FastMCP
from urllib.parse import urlparse
import re
import os
import httpx

# Load .env variables
from dotenv import load_dotenv
load_dotenv()

mcp = FastMCP("Demo", json_response=True)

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

# main http transport thing

if __name__ == "__main__":
    mcp.run(transport="streamable-http")

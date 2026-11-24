"""Read-only provider checks. Never prints credentials or generates paid model text."""
from pathlib import Path
import json
import httpx
from dotenv import dotenv_values


def check():
    config = dotenv_values(Path(__file__).resolve().parents[2] / ".env")
    result = {}
    base = (config.get("OPENAI_BASE_URL") or "https://api.openai.com/v1").rstrip("/")
    with httpx.Client(timeout=15, follow_redirects=False) as client:
        try:
            response = client.get(base + "/models", headers={"Authorization": "Bearer " + (config.get("OPENAI_API_KEY") or "")})
            data = response.json()
            models = [m["id"] for m in data.get("data", [])] if response.is_success else []
            result["model_provider"] = {"http_status": response.status_code, "available_models": models,
                                        "configured_model": config.get("AGENT_MODEL"),
                                        "configured_model_listed": config.get("AGENT_MODEL") in models}
        except (httpx.HTTPError, ValueError, KeyError) as exc:
            result["model_provider"] = {"error_type": type(exc).__name__}
        try:
            response = client.get("https://restapi.amap.com/v3/geocode/geo", params={"key": config.get("AMAP_API_KEY"), "address": "杭州"})
            data = response.json()
            result["amap_web_service"] = {"http_status": response.status_code, "status": data.get("status"),
                                           "info": data.get("info"), "infocode": data.get("infocode")}
        except (httpx.HTTPError, ValueError) as exc:
            result["amap_web_service"] = {"error_type": type(exc).__name__}
    result["frontend_map"] = {"js_key_set": bool(config.get("VITE_AMAP_API_KEY")),
                              "security_code_set": bool(config.get("VITE_AMAP_SECURITY_JS_CODE"))}
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    check()

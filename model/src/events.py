import os
import threading

import requests

# Same value as COMPROCTOR_PIPELINE_KEY on the PC running the backend.
# Set it in the shell that runs run.py; never put the real key in config.yaml.
API_KEY = os.environ.get("COMPROCTOR_PIPELINE_KEY", "")


def auth_headers():
    return {"X-API-Key": API_KEY}


def warn_if_error(reply, what):
    """Print the backend's answer when it is not 2xx, so a wrong key or bad payload shows up."""
    if reply.status_code >= 400:
        print(f"[warning] {what}: backend said {reply.status_code}: {reply.text[:200]}")


def send_event(url, event):
    """Post an event to the API in a background thread so the video loop never waits."""
    def post():
        try:
            reply = requests.post(url, json=event, headers=auth_headers(), timeout=3)
            warn_if_error(reply, "POST /events")
        except requests.RequestException as error:
            print(f"[warning] could not send event: {error}")

    threading.Thread(target=post, daemon=True).start()

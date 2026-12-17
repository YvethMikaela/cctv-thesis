import threading

import requests


def send_event(url, event):
    """Post an event to the API in a background thread so the video loop never waits."""
    def post():
        try:
            requests.post(url, json=event, timeout=3)
        except requests.RequestException as error:
            print(f"[warning] could not send event: {error}")

    threading.Thread(target=post, daemon=True).start()

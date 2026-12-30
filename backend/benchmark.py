"""Week 14 benchmark: API latency, alert latency, server resource usage.

Plays the AI pipeline of several cameras at once against a RUNNING backend,
and the professor's app at the same time:

  - every camera sends POST /detections at the pipeline's rate (5 per second),
    with a few students; one student per camera keeps turning their head, so
    the server rules create incidents (same seat on every camera, so the
    overlapping-camera merge is exercised too)
  - each new incident gets an evidence upload, like the real pipeline
  - the "app" lists incidents every 2 s and listens on WS /ws/alerts
  - the server process's CPU and RAM are sampled every second

What is measured:
  API latency      time for each request, from send to reply (client side),
                   and the server's own part of it (Server-Timing header)
  alert latency    from sending the frame that completes the behavior to the
                   WebSocket alert arriving at the "app"
  event processing frames processed per second, incidents created
  resources        server CPU % and RAM (MB), whole-computer CPU, RAM and
                   temperature (temperature only where the OS reports it)

Usage (start the server first, with the same COMPROCTOR_PIPELINE_KEY):

    PowerShell:
      $env:COMPROCTOR_PIPELINE_KEY = "<pipeline key>"
      $env:COMPROCTOR_BENCH_USER = "<professor username>"
      $env:COMPROCTOR_BENCH_PASSWORD = "<professor password>"
      python benchmark.py --seconds 120 --cameras 2

Options: --url (default http://127.0.0.1:8000), --seconds, --cameras,
--students (per camera), --rate (frames per second per camera),
--server-pid (if the server process is not found by itself), --out.

Results go to benchmark_results/<date_time>/: summary.md (tables for the
paper), requests.csv, alerts.csv and resources.csv (raw data).

Use a test database: the run creates a monitoring session, cameras named
BENCH-CAM1.. and incidents. Stop any running session first; the benchmark
starts its own and stops it at the end. Needs: pip install psutil
"""
import argparse
import csv
import json
import os
import platform
import statistics
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

import httpx

try:
    import psutil
except ImportError:  # resources are skipped, everything else still works
    psutil = None

try:
    from websockets.sync.client import connect as ws_connect
except ImportError:
    ws_connect = None

FAKE_JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 20_000   # about the size of a real alert frame
TURNER_SEAT = "R1-C1"                                 # the student who keeps turning


# ---------- small helpers ----------

def percentile(values, p):
    """p-th percentile (0-100), linear between the two nearest values."""
    if not values:
        return None
    ordered = sorted(values)
    k = (len(ordered) - 1) * p / 100
    low = int(k)
    high = min(low + 1, len(ordered) - 1)
    return ordered[low] + (ordered[high] - ordered[low]) * (k - low)


def summary(values):
    if not values:
        return {"n": 0, "mean": None, "p50": None, "p95": None, "p99": None, "max": None}
    return {"n": len(values), "mean": statistics.fmean(values),
            "p50": percentile(values, 50), "p95": percentile(values, 95),
            "p99": percentile(values, 99), "max": max(values)}


def fmt(value, digits=1):
    return "–" if value is None else f"{value:.{digits}f}"


def server_ms(response):
    """The server's own time from the Server-Timing header, in ms."""
    header = response.headers.get("server-timing", "")
    for part in header.split(";"):
        if part.strip().startswith("dur="):
            try:
                return float(part.strip()[4:])
            except ValueError:
                return None
    return None


def now_iso():
    return datetime.now(timezone.utc).isoformat()


# ---------- the run ----------

class Benchmark:
    def __init__(self, args):
        self.args = args
        self.url = args.url.rstrip("/")
        self.stop = threading.Event()
        self.lock = threading.Lock()
        self.requests = []      # (t, who, endpoint, status, client_ms, server_ms)
        self.created = {}       # incident_id -> dict(camera, sent, replied, merged_into)
        self.ws_messages = []   # (t, type, incident_id, also_seen_by_count)
        self.resources = []     # (t, proc_cpu, proc_mb, sys_cpu, sys_ram_pct, temp_c)
        self.frames = 0
        self.t0 = None

        key = os.getenv("COMPROCTOR_PIPELINE_KEY")
        user = os.getenv("COMPROCTOR_BENCH_USER")
        password = os.getenv("COMPROCTOR_BENCH_PASSWORD")
        missing = [name for name, value in (("COMPROCTOR_PIPELINE_KEY", key),
                                            ("COMPROCTOR_BENCH_USER", user),
                                            ("COMPROCTOR_BENCH_PASSWORD", password)) if not value]
        if missing:
            sys.exit("Set these first: " + ", ".join(missing))
        self.pipeline_headers = {"X-API-Key": key}
        self.user, self.password = user, password

    # ----- recording -----

    def record(self, who, endpoint, response, started):
        elapsed = (time.perf_counter() - started) * 1000
        with self.lock:
            self.requests.append((started - self.t0, who, endpoint,
                                  response.status_code if response is not None else 0,
                                  elapsed, server_ms(response) if response is not None else None))

    def timed(self, client, who, endpoint, method, path, **kwargs):
        started = time.perf_counter()
        try:
            response = client.request(method, path, **kwargs)
        except httpx.HTTPError:
            response = None
        self.record(who, endpoint, response, started)
        return response, started

    # ----- setup and teardown -----

    def setup(self):
        self.app = httpx.Client(base_url=self.url, timeout=10)
        r = self.app.post("/auth/login", json={"username": self.user, "password": self.password})
        if r.status_code != 200:
            sys.exit(f"Login failed ({r.status_code}): check COMPROCTOR_BENCH_USER/PASSWORD")
        self.token = r.json()["access_token"]
        self.app.headers["Authorization"] = f"Bearer {self.token}"
        self.rules = self.app.get("/rules").json()

        name = f"Benchmark {datetime.now():%Y-%m-%d %H:%M}"
        r = self.app.post("/sessions/start", json={"session_name": name})
        if r.status_code == 409:
            sys.exit("A monitoring session is already running. Stop it in the app first.")
        r.raise_for_status()
        self.session_id = r.json()["id"]

        pipe = httpx.Client(base_url=self.url, timeout=10, headers=self.pipeline_headers)
        existing = {c["camera_name"]: c["id"] for c in pipe.get("/cameras").json()}
        self.cameras = []
        for n in range(1, self.args.cameras + 1):
            name = f"BENCH-CAM{n}"
            if name not in existing:
                r = pipe.post("/cameras", json={"camera_name": name})
                r.raise_for_status()
                existing[name] = r.json()["id"]
            pipe.put(f"/cameras/{existing[name]}/status", json={"status": "online"})
            self.cameras.append((name, existing[name]))
        pipe.close()

    def teardown(self):
        self.app.post(f"/sessions/{self.session_id}/stop")
        self.app.close()

    # ----- the student who keeps turning -----

    def turn_script(self):
        """(label, seconds) list for one cycle that the server rules flag once."""
        turn = self.rules["min_turn_seconds"] + 0.6
        calm = max(1.5, self.rules["gap_tolerance_seconds"] * 3)
        cycle = [("normal", 2.0)]
        for i in range(int(self.rules["turn_repetitions"])):
            cycle += [("head_left" if i % 2 == 0 else "head_right", turn), ("normal", calm)]
        # wait out the cooldown so the next cycle makes a NEW incident
        cycle.append(("normal", self.rules["incident_cooldown_seconds"] + 3))
        return cycle

    def label_at(self, elapsed, cycle, total):
        t = elapsed % total
        for label, seconds in cycle:
            if t < seconds:
                return label
            t -= seconds
        return "normal"

    # ----- threads -----

    def camera_loop(self, index, name, camera_id):
        client = httpx.Client(base_url=self.url, timeout=10, headers=self.pipeline_headers)
        cycle = self.turn_script()
        total = sum(seconds for _, seconds in cycle)
        period = 1 / self.args.rate
        start = time.perf_counter() + index * period / max(1, self.args.cameras)  # spread out
        k = 0
        while not self.stop.is_set():
            target = start + k * period
            delay = target - time.perf_counter()
            if delay > 0:
                time.sleep(delay)
            k += 1
            label = self.label_at(time.perf_counter() - self.t0, cycle, total)
            tracks = []
            for student in range(1, self.args.students + 1):
                row, col = divmod(student - 1, 6)
                tracks.append({
                    "track_id": student,
                    "bbox": {"x1": 40 + col * 200, "y1": 80 + row * 100,
                             "x2": 180 + col * 200, "y2": 380 + row * 100},
                    "person_confidence": 0.9,
                    "head_label": label if student == 1 else "normal",
                    "body_label": "normal",
                    "seat_id": f"R{row + 1}-C{col + 1}",
                })
            response, sent = self.timed(client, name, "POST /detections", "POST", "/detections",
                                        json={"session_id": self.session_id,
                                              "camera_id": camera_id,
                                              "frame_ts": now_iso(), "tracks": tracks})
            replied = time.perf_counter()
            if response is None or response.status_code != 201:
                continue
            with self.lock:
                self.frames += 1
            for incident in response.json().get("incidents", []):
                if incident["action"] != "created":
                    continue
                with self.lock:
                    self.created[incident["incident_id"]] = {
                        "camera": name, "sent": sent, "replied": replied,
                        "merged_into": incident.get("merged_into")}
                self.timed(client, name, "POST /incidents/{id}/evidence", "POST",
                           f"/incidents/{incident['incident_id']}/evidence",
                           files={"file": ("alert.jpg", FAKE_JPEG, "image/jpeg")})
        client.close()

    def app_loop(self):
        client = httpx.Client(base_url=self.url, timeout=10,
                              headers={"Authorization": f"Bearer {self.token}"})
        while not self.stop.wait(2.0):
            self.timed(client, "app", "GET /incidents", "GET", "/incidents",
                       params={"session_id": self.session_id})
            self.timed(client, "app", "GET /cameras", "GET", "/cameras")
        client.close()

    def ws_loop(self, ready):
        parts = urlsplit(self.url)
        scheme = "wss" if parts.scheme == "https" else "ws"
        address = f"{scheme}://{parts.netloc}/ws/alerts?token={self.token}"
        try:
            with ws_connect(address, open_timeout=10) as ws:
                ready.set()
                while not self.stop.is_set():
                    try:
                        text = ws.recv(timeout=0.5)
                    except TimeoutError:
                        continue
                    arrived = time.perf_counter()
                    message = json.loads(text)
                    data = message.get("data") or {}
                    with self.lock:
                        self.ws_messages.append((arrived, message.get("type"), data.get("id"),
                                                 len(data.get("also_seen_by") or [])))
        except Exception as error:  # the run still reports the HTTP results
            print(f"[warning] WebSocket stopped: {error}")
            ready.set()

    def resource_loop(self, process):
        if process is not None:
            process.cpu_percent(None)       # first call only starts the measurement
        psutil.cpu_percent(None)
        while not self.stop.wait(1.0):
            try:
                proc_cpu = process.cpu_percent(None) if process else None
                proc_mb = process.memory_info().rss / 2**20 if process else None
            except psutil.Error:
                proc_cpu = proc_mb = None
            self.resources.append((time.perf_counter() - self.t0, proc_cpu, proc_mb,
                                   psutil.cpu_percent(None), psutil.virtual_memory().percent,
                                   cpu_temperature()))

    # ----- main -----

    def run(self):
        self.setup()
        process = find_server_process(self.url, self.args.server_pid)
        if psutil is None:
            print("[info] psutil not installed: CPU/RAM are not measured (pip install psutil)")
        elif process is None:
            print("[info] server process not found: only whole-computer CPU/RAM is measured "
                  "(pass --server-pid)")

        ready = threading.Event()
        self.t0 = time.perf_counter()
        threads = []
        if ws_connect is not None:
            threads.append(threading.Thread(target=self.ws_loop, args=(ready,), daemon=True))
            threads[-1].start()
            ready.wait(10)
        else:
            print("[info] websockets not installed: alert latency is not measured")
        self.t0 = time.perf_counter()
        for index, (name, camera_id) in enumerate(self.cameras):
            threads.append(threading.Thread(target=self.camera_loop,
                                            args=(index, name, camera_id), daemon=True))
        threads.append(threading.Thread(target=self.app_loop, daemon=True))
        if psutil is not None:
            threads.append(threading.Thread(target=self.resource_loop, args=(process,),
                                            daemon=True))
        for thread in threads[1 if ws_connect else 0:]:
            thread.start()

        print(f"Running {self.args.seconds} s: {self.args.cameras} cameras x "
              f"{self.args.students} students at {self.args.rate}/s ...")
        try:
            for second in range(int(self.args.seconds)):
                time.sleep(1)
                if (second + 1) % 10 == 0:
                    print(f"  {second + 1:>4} s  frames {self.frames:>6}  "
                          f"incidents {len(self.created)}")
        except KeyboardInterrupt:
            print("Stopped early.")
        self.duration = time.perf_counter() - self.t0
        with self.lock:
            self.frames_done = self.frames   # frames sent during the timed part only
        time.sleep(1.5)                 # let the last alerts arrive
        self.stop.set()
        for thread in threads:
            thread.join(timeout=5)
        self.teardown()
        return self.report(process)

    # ----- results -----

    def alert_latencies(self):
        """Frame sent -> WebSocket alert received, per incident (ms)."""
        rows = []
        for incident_id, info in sorted(self.created.items()):
            primary = info["merged_into"]
            if primary is None:
                wanted, target = "incident.created", incident_id
            else:   # another camera's copy: the app gets an update of the primary
                wanted, target = "incident.updated", primary
            arrived = next((t for t, kind, iid, _ in self.ws_messages
                            if kind == wanted and iid == target and t >= info["sent"]), None)
            rows.append({"incident_id": incident_id, "camera": info["camera"],
                         "merged_into": primary, "message": wanted,
                         "reply_ms": (info["replied"] - info["sent"]) * 1000,
                         "alert_ms": None if arrived is None else (arrived - info["sent"]) * 1000})
        return rows

    def report(self, process):
        out = Path(self.args.out) / datetime.now().strftime("%Y%m%d_%H%M%S")
        out.mkdir(parents=True, exist_ok=True)

        with open(out / "requests.csv", "w", newline="") as file:
            writer = csv.writer(file)
            writer.writerow(["t_s", "who", "endpoint", "status", "client_ms", "server_ms"])
            for t, who, endpoint, status, client_ms, srv in self.requests:
                writer.writerow([f"{t:.3f}", who, endpoint, status, f"{client_ms:.2f}",
                                 "" if srv is None else f"{srv:.2f}"])
        alerts = self.alert_latencies()
        with open(out / "alerts.csv", "w", newline="") as file:
            writer = csv.writer(file)
            writer.writerow(["incident_id", "camera", "merged_into", "ws_message",
                             "reply_ms", "alert_ms"])
            for a in alerts:
                writer.writerow([a["incident_id"], a["camera"], a["merged_into"] or "",
                                 a["message"], f"{a['reply_ms']:.2f}",
                                 "" if a["alert_ms"] is None else f"{a['alert_ms']:.2f}"])
        with open(out / "resources.csv", "w", newline="") as file:
            writer = csv.writer(file)
            writer.writerow(["t_s", "server_cpu_pct", "server_ram_mb", "system_cpu_pct",
                             "system_ram_pct", "cpu_temp_c"])
            for row in self.resources:
                writer.writerow(["" if v is None else f"{v:.2f}" for v in row])

        lines = self.summary_lines(alerts, process)
        (out / "summary.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
        print("\n".join(lines))
        print(f"\nSaved to {out}")
        return out

    def summary_lines(self, alerts, process):
        a = self.args
        lines = [
            "# ComProctor backend benchmark",
            "",
            f"- Date: {datetime.now():%Y-%m-%d %H:%M}",
            f"- Computer: {platform.node() or 'unknown'} — {platform.system()} "
            f"{platform.release()}, {platform.processor() or platform.machine()}, "
            f"{os.cpu_count()} logical CPUs"
            + (f", {psutil.virtual_memory().total / 2**30:.1f} GB RAM" if psutil else ""),
            f"- Server: {self.url}",
            f"- Load: {a.cameras} cameras × {a.students} students, {a.rate} frames/s per camera, "
            f"{self.duration:.0f} s",
            "",
            "## API latency (ms)",
            "",
            "Client = send to reply as the caller sees it. Server = the server's own work "
            "(Server-Timing).",
            "",
            "| Endpoint | Requests | Errors | Client mean | Client p50 | Client p95 | "
            "Client p99 | Client max | Server mean | Server p95 |",
            "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
        ]
        for endpoint in sorted({r[2] for r in self.requests}):
            rows = [r for r in self.requests if r[2] == endpoint]
            ok = [r for r in rows if 200 <= r[3] < 300]
            c = summary([r[4] for r in ok])
            s = summary([r[5] for r in ok if r[5] is not None])
            lines.append(f"| `{endpoint}` | {len(rows)} | {len(rows) - len(ok)} | "
                         f"{fmt(c['mean'])} | {fmt(c['p50'])} | {fmt(c['p95'])} | "
                         f"{fmt(c['p99'])} | {fmt(c['max'])} | {fmt(s['mean'])} | "
                         f"{fmt(s['p95'])} |")

        expected = a.cameras * a.rate * self.duration
        created = [x for x in alerts if x["merged_into"] is None]
        merged = [x for x in alerts if x["merged_into"] is not None]
        lines += [
            "",
            "## Event processing",
            "",
            "| Measure | Value |",
            "|---|---:|",
            f"| Frames processed | {self.frames_done} of {expected:.0f} planned |",
            f"| Frames per second (all cameras) | {self.frames_done / self.duration:.1f} |",
            f"| Alerts shown to the professor | {len(created)} |",
            f"| Records merged into another camera's alert | {len(merged)} |",
        ]

        lat = summary([x["alert_ms"] for x in created if x["alert_ms"] is not None])
        upd = summary([x["alert_ms"] for x in merged if x["alert_ms"] is not None])
        missing = sum(1 for x in alerts if x["alert_ms"] is None)
        lines += [
            "",
            "## Alert latency (ms)",
            "",
            "From the pipeline sending the frame that completes the behavior, to the app "
            "receiving the WebSocket message (same computer, so no clock difference).",
            "",
            "| Message | Alerts | Mean | p50 | p95 | Max |",
            "|---|---:|---:|---:|---:|---:|",
            f"| `incident.created` (new alert) | {lat['n']} | {fmt(lat['mean'])} | "
            f"{fmt(lat['p50'])} | {fmt(lat['p95'])} | {fmt(lat['max'])} |",
            f"| `incident.updated` (other camera's copy) | {upd['n']} | {fmt(upd['mean'])} | "
            f"{fmt(upd['p50'])} | {fmt(upd['p95'])} | {fmt(upd['max'])} |",
        ]
        if missing:
            lines.append(f"\n{missing} alert(s) never arrived on the WebSocket.")

        lines += ["", "## Resource usage", ""]
        if not self.resources:
            lines.append("Not measured (install psutil).")
        else:
            def column(i):
                return [row[i] for row in self.resources if row[i] is not None]
            lines += [
                "| Measure | Mean | Max |",
                "|---|---:|---:|",
            ]
            for label, i in (("Server CPU (% of one core)", 1), ("Server RAM (MB)", 2),
                             ("Computer CPU (%)", 3), ("Computer RAM (%)", 4),
                             ("CPU temperature (°C)", 5)):
                values = column(i)
                if values:
                    lines.append(f"| {label} | {statistics.fmean(values):.1f} | "
                                 f"{max(values):.1f} |")
                else:
                    lines.append(f"| {label} | – | – |")
            if process is None:
                lines.append("\nThe server process was not found, so server CPU/RAM are "
                             "missing (pass --server-pid).")
            if not column(5):
                lines.append("\nThe OS does not report CPU temperature here (Windows usually "
                             "does not); read it with a tool such as HWiNFO during the run.")
        lines += ["", "Raw data: requests.csv, alerts.csv, resources.csv."]
        return lines


def cpu_temperature():
    if psutil is None or not hasattr(psutil, "sensors_temperatures"):
        return None
    try:
        sensors = psutil.sensors_temperatures()
    except Exception:
        return None
    for name in ("coretemp", "k10temp", "cpu_thermal", "acpitz"):
        for entry in sensors.get(name, []):
            if entry.current:
                return entry.current
    return None


def find_server_process(url, pid):
    """The backend's process: --server-pid, else whoever listens on the URL's port."""
    if psutil is None:
        return None
    if pid:
        return psutil.Process(pid)
    port = urlsplit(url).port or 80
    try:
        for conn in psutil.net_connections(kind="tcp"):
            if conn.status == psutil.CONN_LISTEN and conn.laddr and conn.laddr.port == port \
                    and conn.pid:
                return psutil.Process(conn.pid)
    except (psutil.AccessDenied, PermissionError):
        pass
    for proc in psutil.process_iter(["cmdline"]):   # fallback: look for uvicorn main:app
        cmdline = " ".join(proc.info.get("cmdline") or [])
        if "uvicorn" in cmdline and "main:app" in cmdline and str(port) in cmdline:
            return proc
    return None


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--url", default="http://127.0.0.1:8000")
    parser.add_argument("--seconds", type=float, default=120)
    parser.add_argument("--cameras", type=int, default=2)
    parser.add_argument("--students", type=int, default=12, help="per camera (max 36)")
    parser.add_argument("--rate", type=float, default=5, help="frames per second per camera")
    parser.add_argument("--server-pid", type=int)
    parser.add_argument("--out", default="benchmark_results")
    args = parser.parse_args()
    if not 1 <= args.students <= 36:
        parser.error("--students must be 1 to 36 (6 x 6 seats)")
    Benchmark(args).run()


if __name__ == "__main__":
    main()

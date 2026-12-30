# ComProctor Backend (FastAPI + SQLite)

API reference: [`docs/API_CONTRACT.md`](../docs/API_CONTRACT.md) ·
Database: [`docs/ERD.md`](../docs/ERD.md)

## Setup

```bash
python -m venv .venv
.venv\Scripts\activate            # macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
python -m pytest -q               # all tests should pass
```

## Run on the processing PC

1. Set the secrets once per terminal. Pick your own long random values and
   give the same pipeline key to the AI pipeline.

   ```powershell
   # Windows PowerShell
   $env:COMPROCTOR_SECRET_KEY = "<long random text, 32+ characters>"
   $env:COMPROCTOR_PIPELINE_KEY = "<another long random text>"
   ```

2. Create a professor account (asks for the password):

   ```bash
   python create_user.py prof.santos "Prof. Santos"
   ```

3. Start the server so the phone can reach it on the LAN:

   ```bash
   uvicorn main:app --host 0.0.0.0 --port 8000
   ```

   Interactive docs: `http://localhost:8000/docs`. Use `POST /auth/login`,
   then the **Authorize** button: paste the token under **HTTPBearer**, and
   the pipeline key under **APIKeyHeader** to try the pipeline endpoints.

   Behavior-rule thresholds can be changed for calibration with the
   `COMPROCTOR_RULE_*` settings (see section 3 of the API contract);
   `GET /rules` shows the values in use.

   Real-time alerts for the app: `ws://<PC-IP>:8000/ws/alerts?token=<token>`
   (not shown in `/docs`; see section 10 of the API contract).

4. Optional: fake AI pipeline (needs the same `COMPROCTOR_PIPELINE_KEY`):

   ```bash
   python simulate_pipeline.py
   ```

   If no session is running, start one from the app, or set
   `COMPROCTOR_SIM_USER` and `COMPROCTOR_SIM_PASSWORD` first.

Do not commit `comproctor.db`, `evidence_store/` or real keys
(they are in `.gitignore`).

## Benchmark (Week 14)

`benchmark.py` measures API latency, alert latency (frame sent → WebSocket
alert in the app), frames processed per second, and the server's CPU and RAM.
It plays several cameras and the professor's app at the same time against a
running server. Use a **test database**: the run makes its own session,
cameras `BENCH-CAM1..` and incidents. Stop any running session first.

```powershell
pip install -r requirements.txt          # adds psutil
$env:COMPROCTOR_PIPELINE_KEY = "<same key as the server>"
$env:COMPROCTOR_BENCH_USER = "<professor username>"
$env:COMPROCTOR_BENCH_PASSWORD = "<professor password>"
python benchmark.py --seconds 120 --cameras 2 --students 12
```

Results go to `benchmark_results/<date_time>/`: `summary.md` (tables for
the paper) and the raw `requests.csv`, `alerts.csv`, `resources.csv`. Run it on
the actual processing computer, ideally while Loren's two `run.py` are also
running, so CPU and RAM show the real load. Windows does not report CPU
temperature; read it with a tool such as HWiNFO during the run.

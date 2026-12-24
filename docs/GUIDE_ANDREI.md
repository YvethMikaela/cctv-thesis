# Guide: Flutter app → backend

For: Andrei (Member 3) · From: Yveth (Member 2, backend) · Matches `API_CONTRACT.md` v0.12

Every endpoint the app needs is built and tested. The full request and
response shapes are in [`API_CONTRACT.md`](API_CONTRACT.md); this guide says
which ones each screen uses and the rules the app must follow. You can build
the whole app now: `backend/simulate_pipeline.py` makes fake incidents so you
do not need the cameras or the AI model.

The Dart code below is a sketch to show the calls. It has not been compiled;
adjust it to your project's structure.

---

## 1. Connecting the phone to the backend

The backend runs on the processing PC; the phone must be on the **same Wi-Fi/LAN**.

1. On the PC, start the server with `--host 0.0.0.0` (not the default
   `127.0.0.1`, which only the PC itself can reach):
   ```powershell
   python -m uvicorn main:app --host 0.0.0.0 --port 8000
   ```
2. Find the PC's IP: `ipconfig` → "IPv4 Address", for example `192.168.1.20`.
3. Allow port 8000 in Windows Firewall (Windows usually asks the first time;
   choose **Private networks**).
4. Test from the phone's browser: `http://192.168.1.20:8000/` should show a
   small JSON message.
5. Let the user type the server address in the app (settings or login screen);
   do not hard-code the IP, it changes between rooms.

**Android:** the backend is plain `http://` on the LAN, so allow cleartext traffic
in `android/app/src/main/AndroidManifest.xml`:

```xml
<application android:usesCleartextTraffic="true" ...>
```

Suggested packages: `http`, `web_socket_channel`, `flutter_secure_storage`.

## 2. Login and the token

| Step | Call |
|---|---|
| Login button | `POST /auth/login` `{"username", "password"}` → `access_token`, `expires_in`, `user` |
| Every later request | header `Authorization: Bearer <access_token>` |
| App opens with a saved token | `GET /auth/me`: `200` = still valid, `401` = show login |
| **Any `401`** | delete the token, go to the login screen |
| `403` | the account is not allowed to do this (should not happen with a professor account) |

- Keep the token in `flutter_secure_storage`, not plain shared preferences.
- Tokens last 8 hours. All tokens also end when the server restarts unless the
  PC has `COMPROCTOR_SECRET_KEY` set, so handle `401` anywhere.
- There is no sign-up screen. Accounts are made on the PC with
  `python create_user.py <username> "<Full Name>"`.

```dart
class Api {
  Api(this.baseUrl, this.token);
  final String baseUrl;   // e.g. http://192.168.1.20:8000
  String? token;

  Map<String, String> get _headers => {
        'Content-Type': 'application/json',
        if (token != null) 'Authorization': 'Bearer $token',
      };

  Future<dynamic> get(String path) async {
    final r = await http.get(Uri.parse('$baseUrl$path'), headers: _headers);
    return _decode(r);
  }

  Future<dynamic> post(String path, [Object? body]) async {
    final r = await http.post(Uri.parse('$baseUrl$path'),
        headers: _headers, body: body == null ? null : jsonEncode(body));
    return _decode(r);
  }

  dynamic _decode(http.Response r) {
    if (r.statusCode == 401) throw UnauthorizedException(); // → login screen
    if (r.statusCode >= 400) throw ApiException(r.statusCode, r.body);
    return jsonDecode(utf8.decode(r.bodyBytes));
  }
}
```

## 3. Screens and the endpoints they use

| Screen | Calls |
|---|---|
| **Login** | `POST /auth/login`, `GET /auth/me` |
| **Session control** | `GET /sessions/active` (`404` = none running), `POST /sessions/start` `{"session_name"}`, `POST /sessions/{id}/stop`, `GET /sessions` for history. `409` on start = a session is already running |
| **Live dashboard** | `GET /cameras` (online/offline, `last_seen`), `GET /sessions/{id}/counts` (per camera), WebSocket (section 4) |
| **Incident list** | `GET /incidents?session_id=&camera_id=&review_status=` (newest first) |
| **Incident detail** | `GET /incidents/{id}`, image from `GET /incidents/{id}/evidence` |
| **Review buttons** | `PUT /incidents/{id}/review` `{"review_status": "Reviewed"}` or `"Dismissed"` |
| **Export** | `GET /incidents/export?session_id=` → CSV file to save or share |
| **Settings (optional)** | `POST /evidence/purge`, `GET /rules` (to show the thresholds in use) |

### Evidence image

There is **no public image URL**. Load it with the token in the header, and
only when `has_evidence` is `true`:

```dart
Image.network(
  '$baseUrl/incidents/${incident.id}/evidence',
  headers: {'Authorization': 'Bearer $token'},
  errorBuilder: (_, __, ___) => const Text('Image not available'),
)
```

`404` means the image was never uploaded or was deleted after the retention
period (`evidence_deleted_at` is set); the incident itself stays. Do not build
a URL from `evidence_path`, and do not save the image in the phone's gallery.

### Counts

`GET /sessions/{id}/counts` returns **one object per camera**. Show them
separately ("Camera A: 18 students"). **Never add the cameras together**: the
same student can be seen by both. Refresh every few seconds while the dashboard
is open (there is no WebSocket message for counts).

## 4. Real-time alerts (WebSocket)

```
ws://<PC-IP>:8000/ws/alerts?token=<access_token>
```

Every message is JSON `{"type": ..., "data": ...}`; `data` has the same shape
as the REST response, so reuse your models.

| `type` | What the app does |
|---|---|
| `incident.created` | add to the list, show a notification ("Possible risk behavior – Camera A, seat R2-C3") |
| `incident.updated` | replace the incident with the same `id` (end time moved, image arrived, or reviewed on another phone) |
| `camera.status` | update the camera's online/offline badge |
| `session.status` | update the session screen (started / stopped) |
| `ping` | nothing; it only proves the connection is alive (every 15 s) |

Rules:

- **Reconnect:** if nothing (not even `ping`) arrives for **30 s**, or the
  socket closes, show an **Offline / Disconnected** banner and reconnect after
  1 s, 2 s, 4 s … up to 30 s.
- **Catch up after every (re)connect:** call `GET /incidents?session_id=…` and
  `GET /cameras`. The WebSocket is only the fast signal; the database is the
  source of truth, so nothing is lost while the phone was disconnected.
- Refused at connect (HTTP 403) or close code **1008** = bad or expired token → login screen. Code **1013** =
  too many phones connected (max 20) → retry later.
- The app does not need to send anything on the socket.

```dart
void connect() {
  final uri = Uri.parse('${baseUrl.replaceFirst('http', 'ws')}/ws/alerts?token=$token');
  final channel = WebSocketChannel.connect(uri);
  catchUp(); // GET /incidents + GET /cameras
  channel.stream.listen(
    (raw) {
      lastMessageAt = DateTime.now();
      final msg = jsonDecode(raw as String);
      switch (msg['type']) {
        case 'incident.created':
        case 'incident.updated':
          upsertIncident(Incident.fromJson(msg['data']));
        case 'camera.status':
          upsertCamera(Camera.fromJson(msg['data']));
        case 'session.status':
          setSession(Session.fromJson(msg['data']));
      }
    },
    onDone: () => scheduleReconnect(channel.closeCode),
    onError: (_) => scheduleReconnect(null),
  );
}
```

## 5. Data rules the app must follow

These come from the adviser's review; please keep the exact meaning.

- **Wording:** an incident is a **"possible risk behavior"** to review. Never
  show "cheating", "cheater", "guilty" or a percentage. There is no
  confidence or probability field on purpose.
- **Review status:** new incidents are always `Pending`. The professor chooses
  `Reviewed` or `Dismissed`, and can undo it by setting `Pending` again
  (`reviewed_at` and `reviewed_by` become `null`; the note is kept).
- **Track ID** is temporary and per camera. Label it "Track 4 (temporary)" and
  never as a student's name or ID. Track 4 on Camera A and Track 4 on Camera B
  are different people.
- **Seat** (`seat_id`, e.g. `R3-C4`) is from that camera's seat map. It can be
  `null` ("Seat unknown"). Show it with the camera name.
- **Overlapping cameras:** one alert can be seen by two cameras
  (`API_CONTRACT.md` §8a). `GET /incidents` already returns one row per
  alert. When `also_seen_by` is not empty, show "Also seen by Camera B" on the
  card, and in the detail screen show each camera's image
  (`GET /incidents/{incident_id}/evidence` for the primary and for every
  `also_seen_by[].incident_id` with `has_evidence: true`). One review button
  covers all of them.
- **Times** are UTC with `Z`. Convert with `DateTime.parse(ts).toLocal()`.
  `end_ts` can be `null` while the behavior is still going on.
- **No exam timer:** only start and stop of a monitoring session.

### Behavior names to display

| `behavior_type` | Show as |
|---|---|
| `repeated_head_turning` | Repeated head turning |
| `sustained_lateral_leaning` | Sustained leaning |
| `head_left` / `head_right` / `head_behind` | Head turned left / right / behind |
| `head_forward_peek` | Looking forward at another paper |
| `lean` | Leaning |
| `arm_extended` | Arm extended |

The first two are the adviser's measurable behaviors (made by the server's
rules). The others come from the AI pipeline's own alerts while that route is
still used. Show any unknown value as it is instead of crashing.

## 6. Testing without the cameras

On the processing PC (or any laptop with the repo):

```powershell
# Window 1 (backend\)
$env:COMPROCTOR_SECRET_KEY = "<long random text>"
$env:COMPROCTOR_PIPELINE_KEY = "<any key>"
python -m uvicorn main:app --host 0.0.0.0 --port 8000

# Window 2 (backend\): make a professor account once
python create_user.py prof.test "Prof. Test"
```

1. Log in from the app and start a session.
2. Window 2: set `$env:COMPROCTOR_PIPELINE_KEY` to the same key, then
   `python simulate_pipeline.py`.
3. The phone should get `incident.created` (repeated head turning, seat
   `R2-C3`), then `incident.updated` when the image arrives, then a second
   incident. About 2 minutes in total.
4. Stop the simulator for more than 15 s while the session is running: the
   camera should turn **offline** on the phone.

`http://<PC-IP>:8000/docs` (Swagger) shows every endpoint and lets you try
them by hand; use **Authorize** with the token from `/auth/login`.

Questions → Yveth.

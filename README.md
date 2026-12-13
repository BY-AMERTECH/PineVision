
# PineVision

**Group name: Amertech**

**PineVision: A Drone-Assisted Pre-Harvest Pineapple Monitoring System for Fruit Estimation Through Bearing Plant Classification**

PineVision is a browser-based pineapple plantation monitoring system. It processes live drone footage or uploaded MP4 video, detects and tracks plants, classifies them as **bearing**, **non-bearing**, or **non-viable**, and stores monitoring results for block-level review, crop-cycle history, alerts, and reporting. Its purpose is to support pre-harvest assessment and farm-management decisions.

## System access and official users

- **Hosted system:** [Open PineVision](https://pinevision.vercel.app/) — the existing sign-in application, not a separate landing page.
- **Local system:** [http://localhost:5000](http://localhost:5000).
- **Farm Manager / Administrator** (`farm_manager`): manages official user accounts, reviews plantation results and reports, and accesses authorized activity records.
- **Field Operator** (`client`): manages their plantation blocks, performs scans, reviews results, and generates reports.

The capstone paper identifies Farm Manager and Field Operator as its two main actors and describes the administrator responsibilities as belonging to the Farm Manager. Developer-maintenance access is outside the official end-user scope. There is **no public sign-up**; official account creation is performed through the Farm Manager workflow.

## Features and modules

This inventory describes the current implementation, including PineVision-specific workflows beyond authentication, notifications, and audit requirements. Implementation does not imply that every deployment or external integration has been verified; see [Current limitations](#current-limitations).

| Module | Users | Features and purpose |
| --- | --- | --- |
| Authentication and sessions | Both roles | Username-based sign-in through the existing login page, Firebase Email/Password authentication, role selection and mismatch rejection, disabled-account checks, remember-me/session handling, and confirmed logout. The shared authentication helper also supports email identifiers. |
| Farm Manager dashboard | Farm Manager | Account and scan summaries, bearing-rate indicators, scan-volume charts, activity feed, account summaries, and links to monitoring and management modules. |
| Field Operator dashboard | Field Operator | Own-block summaries, estimated plant counts, bearing/non-bearing/non-viable indicators, distribution charts, block comparisons, and monitoring shortcuts. |
| Account management | Farm Manager | Create Farm Manager and Field Operator accounts; search, filter, sort and inspect account records; edit eligible profiles; manage Field Operator access/status; perform supported bulk account actions; delete eligible accounts; and reset managed passwords. Permissions restrict changes to other managers and prevent disabling the current account. |
| Account welcome email and activation | Both roles | Manager-created accounts receive a branded email containing their username, manager-entered temporary password and expiry. A non-dismissible first-login password-change modal blocks normal use until replacement. Password visibility controls, confirmation and a live strength checklist guide the change. |
| Forgot Password and recovery | Both roles | Login-page email modal, email-format validation, generic account-existence messaging, automatically generated secure temporary passwords, branded email delivery, 20-minute expiry, and a maximum of three requests per normalized email per rolling hour. Expired credentials are rejected; replacement invalidates the temporary password. |
| Plantation block management | Field Operator | Create and edit block ID/name, section, area, planting date, forcing date and days after forcing (DAF); search, filter and sort blocks; inspect current condition, classification breakdowns and growth information. |
| Crop cycles and historical monitoring | Field Operator; manager review | Start a new crop cycle, preserve previous cycle metadata and scans, reset active-cycle monitoring metrics, view scan/cycle history, inspect trends and tooltips, and download history as an Excel workbook. Starting a new cycle is blocked while a scan remains active. |
| Live drone connection | Field Operator | Prepare the streaming service, use the supplied RTMP publishing URL, validate/connect the stream, view connection state, and start or end an authenticated live scan for the selected block. |
| MP4 scanning and playback | Field Operator | Upload an MP4 for a selected block, process it in the background with progress feedback, store a per-frame detection manifest, and play the recorded video with synchronized detection overlays after analysis. |
| Detection, tracking and scan lifecycle | Scanning backend | Load the trained YOLO model, track plants with DeepSORT, count confirmed tracks with stable classes, update scan/block results, and persist completed or failed scan states. Only one detection scan runs at a time. CPU inference is supported; CUDA is used when available. |
| Live results and overlays | Field Operator | Authenticated Socket.IO live-detection updates and bounding-box overlays, with Firestore-backed scan progress/results. Uploaded-video overlays use the saved manifest rather than simulated live detections. |
| Scan Log | Field Operator | Chronological history of the operator's scans, recorded status, timestamps, classification results and estimated plant counts. |
| Fruit Blocks and Flights & Scans | Farm Manager | Shared plantation/block review, block detail and history, scan/session listings, completion status, durations and classification summaries for management oversight. |
| Crop-health alerts and thresholds | Field Operator; manager review | Watch/critical/resolved monitoring alerts, condition summaries, threshold reference and per-account threshold controls. Completed scans generate or resolve relevant crop-health alerts. Threshold settings affect supported account-specific status views; backend scan-alert generation also has its own thresholds. |
| Real-time account notifications | Both roles | Personal notifications for successful login and managed/recovery password activity, automatic unread-count updates, All/Unread/Read filters, full-detail pop-ups, and persistent read/unread actions. These notifications use Firestore listeners and target the affected account. |
| Scheduled expiry reminder | Both roles | A backend task checks every 60 seconds and sends one in-app reminder during the final five minutes of a temporary password's lifetime, after that account has signed in. It skips changed, expired, disabled or unused credentials. The backend must remain running. |
| Account Alerts | Farm Manager | Review account/security events and crop-health alerts, inspect details, filter severity/type/status, and resolve supported alert records. This management view is distinct from the personal notification bell. |
| Activity Logs and Audit Trail | Farm Manager | Audit summaries, activity timeline and session views; searchable/filterable entries; detail panels; and CSV activity export. Managed history is scoped to the manager's own account and accounts with a verified matching `createdBy` relationship. Entries include available user, role, action, time, description, module and status information. |
| Reports and exports | Both roles | Generate farm-performance reports using available block/operator, date and condition filters; review summary metrics and result tables; export supported reports as Excel workbooks. Block scan/cycle history has a separate Excel export. |
| Archive and restoration | Field Operator | Archive an owned block, inspect archived metadata, restore it to active records, or permanently delete an archived block after confirmation. |
| Settings and accessibility | Both roles | Theme and font-size controls, account information, role-specific display/preferences and reset controls. Farm Manager settings also provide an ordinary password-change form with current-password reauthentication. Some preference controls are stored locally and do not configure backend notification scheduling. |

### Typical end-to-end workflow

1. The Farm Manager creates an official user account and the system sends its welcome email.
2. The recipient signs in and replaces the temporary password before proceeding.
3. The Field Operator creates a plantation block and supplies its crop/growth information.
4. The operator connects a real drone stream or uploads an MP4 and performs a scan.
5. Detection results update the scan and block; the user reviews classifications, history and relevant alerts.
6. The operator generates/exports reports; the Farm Manager reviews monitoring results and authorized activity records.
7. A later crop cycle preserves previous monitoring history. Blocks can be archived and restored when appropriate.

## Technologies and frameworks

| Layer | Technologies |
| --- | --- |
| Frontend | HTML5, CSS, vanilla JavaScript, Bootstrap, Chart.js, Firebase JavaScript SDK and browser export utilities. Pages are served directly without a frontend build step. |
| Web/API server | Python, Flask, Flask-CORS, Flask-SocketIO and `simple-websocket`. |
| Authentication and database | Firebase Authentication, Cloud Firestore and Firebase Admin SDK; repository Firestore/Storage rules. |
| Computer vision | PyTorch/torchvision, Ultralytics YOLO loading the supplied trained weights, DeepSORT, OpenCV and NumPy. The active model version should be established from the supplied weights rather than inferred from old comments. |
| Streaming and video | MediaMTX for RTMP/HLS/RTSP, FFmpeg, PyAV and Socket.IO live delivery. |
| Configuration and email | `python-dotenv`, Python SMTP/TLS and MIME email with the PineVision logo and plain-text/HTML alternatives. |

Python dependencies are listed in [backend/requirements.txt](backend/requirements.txt). The `setuptools<80` constraint is intentional because DeepSORT depends on `pkg_resources`.

## System requirements

- A 64-bit Python environment. Source syntax requires Python 3.10 or newer; the existing local environment uses **Python 3.12.10, 64-bit**. Other Python/dependency combinations have not been established by this README update.
- Windows for the documented complete local setup: the current live-stream process manager launches `mediamtx.exe`. Cross-platform MediaMTX launcher changes are not supplied here.
- Git for cloning the repository, and an up-to-date browser with JavaScript and browser storage enabled.
- Internet access for Firebase, the configured SMTP provider, and externally hosted frontend libraries/fonts.
- A Firebase project with Email/Password Authentication and a Cloud Firestore database, plus authorized project-owner access for configuration.
- The project's real trained model at `backend/best.pt`. Obtain the approved weights from the project maintainers; do not substitute an empty or unrelated file.
- FFmpeg available on `PATH`. For live streaming, the compatible MediaMTX executable and repository configuration must also be present.
- For live-drone operation: compatible drone/controller/publishing software capable of supplying the RTMP feed, and network connectivity between the publisher, backend and browser. Uploaded-MP4 scanning does not require a connected drone.
- A usable SMTP sender is required for managed-account creation and email recovery.

A CUDA-capable NVIDIA GPU is optional; the code can fall back to CPU inference. Required RAM, disk space and throughput depend on the weights and input video; this repository does not establish benchmarked minimum hardware specifications.

## Installation and configuration

The commands below use **PowerShell** and run from a new checkout unless a working directory is stated. They do not provide credentials, create default accounts or initialize sample production data.

### 1. Clone and install Python dependencies

```powershell
git clone --branch IT415-requirement https://github.com/BY-AMERTECH/PineVision.git
cd PineVision
py -3.12 -m venv backend/venv
.\backend\venv\Scripts\python.exe -m pip install -r backend/requirements.txt
```

The commands invoke the virtual environment directly, so PowerShell activation is optional. No `npm install` or frontend build is needed to serve the application; the separate `scripts/` utilities are not a frontend build pipeline.

### 2. Install video dependencies and supply required local assets

1. Install FFmpeg using the [official download instructions](https://ffmpeg.org/download.html), add its executable directory to `PATH`, and confirm `ffmpeg -version` works in a new terminal.
2. For live streaming, follow the [MediaMTX installation instructions](https://mediamtx.org/docs/kickoff/install) and place the compatible Windows executable at `mediamtx/mediamtx.exe`. Retain the project's `mediamtx/mediamtx.yml` configuration. The application can start it when preparing a drone connection.
3. Place the approved trained weights at `backend/best.pt`.
4. Obtain a real Firebase Admin service-account file privately from the project owner and save it as `backend/serviceAccountKey.json`. **Never paste its contents into the README, browser code, issues, logs or a commit.** The current backend loads this file from its working directory; a new environment-variable path alone does not replace that implementation.

The model, private Firebase file and MediaMTX executable are local deployment assets, not PineVision application installers.

### 3. Configure Firebase Authentication and Firestore

1. Create/select the intended Firebase project and register its web application.
2. In Authentication, enable the **Email/Password** sign-in provider. See the [Firebase password-authentication guide](https://firebase.google.com/docs/auth/web/password-auth).
3. Create the Cloud Firestore database. No SQL server, SQL import or relational migration is required.
4. Configure the `firebaseConfig` object in `frontend/js/auth.js` for that same project using your authorized project configuration. This README intentionally does not reproduce API keys or project configuration values. Backend `.env` variables are not automatically loaded into this vanilla-JavaScript frontend.
5. Ensure the private backend service account belongs to the same project as the frontend. Add the actual local/hosted domains to Firebase Authentication's authorized domains as needed.
6. Review and publish the repository's [firestore.rules](firestore.rules) to the intended Firestore database using the Firebase console or the project's approved rules workflow. Review [storage.rules](storage.rules) separately if using Cloud Storage. Publishing local files is a separate deployment step; editing them does not change live rules.

The root `firebase.json` currently configures **Storage rules only**. Do not assume that deploying with that configuration also publishes Firestore rules. `firebase.notifications.conf` is the separate Firestore/emulator configuration described in [backend/ACCOUNT_NOTIFICATIONS.md](backend/ACCOUNT_NOTIFICATIONS.md). Firebase's [rules deployment documentation](https://firebase.google.com/docs/rules/manage-deploy) explains the publishing workflow.

Firestore is schemaless; application transactions create their records when used. The relevant collections are:

| Collection | Purpose |
| --- | --- |
| `users` | Account profiles keyed by Firebase Authentication UID, roles, account status, verified creator relationships and supported account preferences. |
| `blocks` | Plantation metadata, active crop cycle, current monitoring summary and archive state. |
| `cropCycles` | Active/completed crop cycles and historical planting/forcing information. |
| `scans` | Scan lifecycle, owner/block/cycle links, timestamps, progress, classifications and manifest readiness. |
| `monitoring_alerts` | Crop-condition watch/critical alerts and resolution state. |
| `activity_logs` | Recorded account, authentication and supported transaction activity. |
| `alerts` | Account/security events and personal account notifications, including read state. |
| `password_recovery`, `password_recovery_limits` | Private recovery hashes, expiry/operation state and request-rate limits; never manually insert plaintext passwords. |

Rules also contain legacy `missions` and `scheduled_scans` matches. These do not establish an implemented automatic drone-scan scheduler, and no seed documents are required for normal setup. If Firestore reports a missing index for a query, follow its project-specific index link and create the indicated index; do not invent account ownership or historical data to suppress an error.

### 4. Provision the initial Farm Manager privately

There is no public registration or automatic default-account seed. The authorized project owner must provision the first Farm Manager through the trusted Firebase administration process:

- Create its Firebase Authentication Email/Password account using a private password.
- Create the matching `users/<Firebase UID>` document. Populate `uid`, `username` (unique), `email` (matching Authentication), `fullName`, `role: "farm_manager"`, `status: "active"`, and an appropriate `createdAt` timestamp.
- Do not invent `createdBy` relationships or set temporary-password flags without the corresponding backend recovery state.

After this one-time bootstrap, use the Farm Manager's account-management interface for normal official account creation. Keep all login details private; this repository supplies no shared username/password.

### 5. Configure backend environment variables

The safe configuration template is [backend/.env.example](backend/.env.example). From the repository root, copy it only if a local file does not already exist:

```powershell
if (-not (Test-Path backend/.env)) {
    Copy-Item backend/.env.example backend/.env
}
```

Edit `backend/.env` locally, or supply the same names through the backend hosting environment:

| Variable | Meaning |
| --- | --- |
| `SMTP_HOST` | Your SMTP provider's server hostname. |
| `SMTP_PORT` | Provider port; the template defaults to `587` for STARTTLS. |
| `SMTP_SSL` | `false` for STARTTLS; use `true` only with the provider's implicit-TLS configuration, commonly port `465`. |
| `SMTP_FROM` | Authorized sender address, optionally with a display name such as `PineVision <your-sender-address>`. |
| `SMTP_USERNAME` | SMTP authentication username, when required by the provider. |
| `SMTP_PASSWORD` | SMTP credential or provider-issued app password. Never use a documented/shared example password. |

All credential/sender fields in the template are empty. For Gmail, use the account's approved app-password setup and an authorized matching sender address; do not place a normal mailbox password in source code. Restart the backend after changing configuration. Missing SMTP configuration blocks managed-account creation and recovery email delivery.

`backend/.env` and `backend/serviceAccountKey.json` must remain private and untracked. Never put service-account credentials, SMTP passwords, access tokens or user passwords in frontend files, screenshots, documentation or commits.

## Run the system locally

Start from the repository root, then change into `backend` so the configured Firebase/model paths resolve correctly:

```powershell
cd backend
.\venv\Scripts\python.exe test_imports.py
.\venv\Scripts\python.exe app.py
```

`test_imports.py` is a manual dependency smoke check, not a test suite; inspect its individual success/error messages. Startup should report a successful Firebase connection. Open **http://localhost:5000** through Flask, choose the appropriate official role and use your privately provisioned account. Do not open frontend HTML with `file://`.

The development entry point binds `0.0.0.0:5000` with Flask debug mode. This is the local development command, not a production-server configuration. A read-only backend health endpoint is available at `http://localhost:5000/api/test`.

### Local video and network configuration

| Service | Default local port | Use |
| --- | --- | --- |
| Flask / Socket.IO | `5000` | Frontend, authenticated APIs and live detection events. |
| MediaMTX RTMP | `1935` | Video publishing from compatible drone/controller software. |
| MediaMTX HLS | `8888` | Browser-consumable stream. |
| MediaMTX RTSP | `8554` | Backend capture transport where available. |
| MediaMTX control API | `9997` | Local stream inspection/process readiness. |

For a live scan, sign in as a Field Operator, choose a block, open **New Scan**, prepare/connect the drone and use the publishing URL supplied by the application. A publisher on another device must reach the actual backend machine over the network; its own `localhost` does not refer to that machine. For an MP4 scan, choose **Upload MP4** in the same workspace and wait for processing before reviewing playback/results. Scanning writes real Firestore records, so use designated sample accounts/blocks when validating a setup.

Frontend backend routing is configured in `frontend/js/backend-config.js`: local Flask pages use the local backend, while hosted pages use the configured deployed backend. Some older archive/threshold calls still contain an explicit deployed origin. Consequently, those operations are not guaranteed to be isolated to localhost merely by opening the local frontend. Review those call sites when preparing a separate deployment; this README does not change application routing.

## Current limitations

- Public registration, registration email-verification links/codes, verified-email access gating, and single-use password-reset links are **not implemented** in the main workflow. Temporary-password delivery is not the same as email verification.
- Initial passwords for Farm Manager-created accounts are entered by the manager; automatic secure generation applies to Forgot Password recovery.
- The forced recovery form enforces its stronger password checklist. Ordinary settings password changes use a separate legacy validation path and do not necessarily create the same backend notification/audit events.
- Historical account activity without a verified creator relationship is not automatically assigned to a manager. Some older logs have generic/missing descriptions or module information; exhaustive audit completeness is not established.
- The account-list Export handler currently shows a preparation message without producing a file. Report/history Excel exports and activity-log CSV export are separate implemented paths.
- Some settings are local display/preferences controls. They do not establish email scheduling or an automatic drone-scan scheduler.
- Security-rule publication and deployed backend parity must be verified for the target environment. Existing permissive rules are not a completed authorization audit.
- The hosted sign-in page being reachable does not prove that every hosted integration works. Email acceptance does not guarantee Inbox placement, and live drone operation requires actual compatible hardware and a usable stream.

## Project layout and supporting documentation

| Location | Contents |
| --- | --- |
| `frontend/` | Shared JavaScript/CSS/assets and role-specific HTML pages. |
| `backend/app.py` | Flask entry point, frontend serving, account/authentication APIs and recovery scheduling. |
| `backend/drone_conn/` | Streaming integration, detection/tracking, live delivery and scan/block persistence. |
| `backend/assets/` | Branded email assets. |
| `mediamtx/` | Streaming configuration and the locally supplied executable. |
| `firestore.rules`, `storage.rules` | Source-controlled database/storage access rules. |
| `backend/.env.example` | Safe SMTP configuration template. |

Additional references: [temporary-password recovery](backend/PASSWORD_RECOVERY.md), [account notifications and activity access](backend/ACCOUNT_NOTIFICATIONS.md), and [developer setup notes](SETUP_INSTRUCTIONS.md). Older documentation can describe previous implementations; check current source before relying on a conflicting instruction.

## Development team — Amertech

- **Crystel Joyce S. Acino**
- **Mer Antoneth G. Gripo**


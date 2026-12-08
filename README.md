# Smart College Indoor Navigation System

An interactive 2D SVG indoor wayfinding and multi-floor shortest-path navigation web application built with **Python Flask**, **SQLite (local) / Neon PostgreSQL (production)**, **Vanilla JavaScript**, and **Dijkstra's / Yen's graph routing algorithms**.

Designed to help students, faculty, and visitors locate classrooms, laboratories, administrative offices, and verified campus facilities across six building levels using original 2D architectural floor plans—without requiring GPS, external map APIs, or external frontend CDNs.

---

## Overview

Indoor campus buildings are poorly served by outdoor GPS tools due to multi-level floor stacking and signal attenuation. The **Smart College Indoor Navigation System** models walkable corridors, room doorways, facility entrances, and verified inter-floor staircases as a weighted undirected graph, rendering optimal walking paths and geometric turn-by-turn directions directly over preserved 2D SVG floor maps.

### Mapped Building Levels (6 Floors)

| Level | Floor Name | SVG Blueprint Asset |
| :---: | :--- | :--- |
| `-2` | Basement 2 (Underground 2) | `static/maps/basement2 (Underground 2).svg` |
| `-1` | Basement 1 (Underground 1) | `static/maps/basement1 (Underground 1).svg` |
| `0` | Ground Floor | `static/maps/ground_floor.svg` |
| `+1` | First Floor | `static/maps/first_floor.svg` |
| `+2` | Second Floor | `static/maps/second_floor.svg` |
| `+3` | Third Floor | `static/maps/third_floor_plan.svg` |

---

## Key Features

- **Preserved 2D SVG Floor Plans**: Injects all six original SVG blueprints non-destructively into a synchronized pan/zoom viewport (`#original-svg-content` + `#map-overlay-layer`) with Fit-to-Screen, Reset View, drag panning, `Ctrl + Scroll` zoom, and two-finger touch pinch-to-zoom.
- **Instant Room & Facility Search**: Case-insensitive autocomplete search across **123 rooms** and **14 blueprint-verified facilities** (restrooms, waiting area, and building entrances) by room number, room name, department, or category, with one-click origin/destination swapping.
- **Optimal Multi-Floor Shortest-Path Routing**:
  - **Dijkstra's Algorithm** evaluates all valid doorways and verified staircase cores (`STAIR_CORE_NW`, `STAIR_CORE_NE`, `STAIR_CORE_SW`, `STAIR_CORE_SE`, `STAIR_B1_G_EAST`) to select the lowest-cost walking route.
  - **Yen's K-Shortest Loopless Paths Engine** computes strictly loopless alternative paths on demand via `/api/navigate/alternatives`.
- **Coordinate-Derived Turn-by-Turn Directions**: Classifies left turns, right turns, U-turns, straight segments, and staircase transitions directly from 2D SVG vector cross/dot products without hardcoding step text.
- **Guided Floor Transitions**: Multi-floor routes provide `Previous Floor` / `Next Floor` map previewing without route recalculation, plus `Confirm at Landing` progression across intermediate floors.
- **Safety, Restriction & Verification Guards**:
  - Restricted zones (such as the Principal's Chamber) are excluded as both endpoints and transit corridors.
  - Temporarily blocked edges (`is_blocked = 1`) and unverified staircase shafts (`connection_verified = 0`, such as `STAIR_B2_EAST`, `STAIR_G_SW_DOWN`, and `STAIR_G_SE_STAFF`) are never used in public routes.
  - Horizontal corridor distances use per-floor anisotropic calibration (`40 m × 30 m` reference corridor spans); routes traversing uncalibrated vertical stair flights explicitly disclose approximate horizontal metres rather than fabricating stair flight lengths.
- **Dual-Database Architecture**: Uses **SQLite** by default for zero-config local development and **Neon Serverless PostgreSQL** (via `psycopg` 3 and `DATABASE_URL`) in production.
- **Offline-Ready Frontend**: Zero external CDN, Google Fonts, or third-party JavaScript dependencies.
- **Secure Campus Administration Portal (`/admin`)**: Session-authenticated, CSRF-protected, and rate-limited dashboard for managing rooms, restricted areas, floors, verified facilities, graph nodes/edges, path blocks, staircase links, coordinate scale settings, and live graph/SVG SHA-256 integrity audits.

---

## Screenshots

### 1. Home Page
![Home Page](docs/screenshots/01_home_page.png)

### 2. Room & Facility Search
![Room Search Page](docs/screenshots/02_room_search.png)

### 3. Same-Floor Route & Turn-by-Turn Directions
![Same-Floor Navigation](docs/screenshots/03_same_floor_route.png)

### 4. Multi-Floor Route & Staircase Landing Guidance
![Multi-Floor Navigation](docs/screenshots/04_multifloor_route.png)

---

## Technology Stack

- **Backend**: Python 3.10+, Flask 3.x, Werkzeug 3.x (`ProxyFix`, password hashing), Gunicorn WSGI server
- **Database**:
  - **Local Development**: SQLite 3 (`PRAGMA foreign_keys = ON`, `WAL` journal mode)
  - **Production**: Neon Serverless PostgreSQL via `psycopg[binary]` 3.x (`sslmode=require`, PgBouncer-compatible `prepare_threshold=None`)
- **Pathfinding & Geometry**: Custom Python implementations of Dijkstra's shortest-path algorithm, Yen's K-shortest loopless paths algorithm, 2D ray-casting/segment-intersection wall validation, and vector turn classification
- **Frontend**: Semantic HTML5 (Jinja2 templates), CSS3 (*Amethyst Night* responsive design system), Vanilla ES6 JavaScript, inline 2D SVG vector overlays
- **Testing**: `pytest` (automated unit, integration, security, PostgreSQL compatibility, and graph optimality tests running against isolated temporary databases)

---

## Project Structure

```text
College_Navigation/
├── app.py                              # Flask application factory (create_app) & error/security handlers
├── wsgi.py                             # Production WSGI entry point (app = create_app())
├── config.py                           # Dual SQLite / PostgreSQL environment configuration
├── requirements.txt                    # Python dependencies (Flask, Werkzeug, Gunicorn, psycopg, pytest)
├── render.yaml                         # Render Blueprint configured for Neon PostgreSQL (DATABASE_URL)
├── .env.example                        # Safe template for local & production environment variables
├── database/
│   ├── schema.sql                      # 10-table SQLite schema & indexes
│   ├── schema_postgres.sql             # 10-table PostgreSQL / Neon schema & indexes
│   ├── db.py                           # Dual SQLite & Psycopg 3 connection, row & transaction adapter
│   ├── init_db.py                      # Dual-dialect schema initializer (`flask init-db`)
│   ├── migrate_sqlite_to_postgres.py   # Read-only SQLite -> Neon PostgreSQL data migrator & verifier
│   ├── _seed_floors.py                 # Idempotent floor definition module
│   ├── _seed_rooms.py                  # Verified 123-room inventory module
│   ├── _seed_facilities.py             # Blueprint-verified 14-facility module
│   └── _seed_navigation_graph.py       # Corridor/door/staircase graph builder with wall checks
├── navigation/
│   ├── graph.py                        # In-memory undirected graph loader with restriction filtering
│   ├── calibration.py                  # Per-floor anisotropic SVG-to-metre corridor calibration
│   ├── dijkstra.py                     # Dijkstra shortest-path solver
│   ├── alternatives.py                 # Yen's K-shortest loopless paths solver
│   └── route_builder.py                # 2D vector turn-by-turn instruction builder
├── routes/
│   ├── floor_routes.py                 # Building, floor, room, facility & SVG map REST APIs
│   ├── navigation_routes.py            # Search/navigation views & routing REST APIs
│   └── admin_routes.py                 # Authenticated & CSRF-protected admin dashboard & CRUD APIs
├── services/
│   └── auth.py                         # Admin session authentication, CSRF validation & JSON guard
├── static/
│   ├── css/style.css                   # Amethyst Night stylesheet & responsive breakpoints
│   ├── js/main.js                      # Global navigation & reduced-motion page transitions
│   ├── js/map.js                       # Interactive 2D SVG viewer & synchronized route overlay engine
│   └── maps/                           # Six original 2D architectural SVG floor maps
├── templates/                          # Jinja2 HTML templates (index, search, navigation, login, admin, errors)
└── tests/                              # Automated pytest suite (SQLite & PostgreSQL compatibility tests)
```

---

## Local Setup Instructions (SQLite Default)

### 1. Clone the Repository & Create a Virtual Environment

**Windows (PowerShell):**
```powershell
git clone <your-github-repo-url>
cd College_Navigation
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

**Linux / macOS:**
```bash
git clone <your-github-repo-url>
cd College_Navigation
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

### 2. Local SQLite Database

When `DATABASE_URL` is unset, the application automatically uses local SQLite at `database/campus.db` (excluded from Git via `.gitignore`).

- If you already have your backed-up `campus.db`, place it at `database/campus.db`—the application opens it directly without modifying or overwriting any records.
- If starting from an empty environment without a database file, initialize the schema via Flask CLI:
  ```bash
  export COLLEGE_NAV_ADMIN_USERNAME="admin"
  export COLLEGE_NAV_ADMIN_PASSWORD="<choose-a-strong-password>"
  flask --app app init-db
  ```

### 3. Run the Application Locally

```bash
python app.py
```

Open **http://127.0.0.1:5000/** in your browser:
- Public Home Page: `http://127.0.0.1:5000/`
- Room & Facility Search: `http://127.0.0.1:5000/search`
- Interactive Floor Map: `http://127.0.0.1:5000/navigate`
- Health Check Probe: `http://127.0.0.1:5000/api/health`
- Admin Portal: `http://127.0.0.1:5000/admin/login`

### 4. Run the Automated Test Suite

All tests run against isolated temporary databases and never alter `database/campus.db`:

```bash
pytest -v
```

---

## Deploying to Render with Neon PostgreSQL

The repository includes a ready-to-use [`render.yaml`](render.yaml) Blueprint configured for **Neon Serverless PostgreSQL** (no Render persistent disk required).

### 1. Prepare Neon PostgreSQL & Migrate Data Safely
1. Create a Neon PostgreSQL project and copy the **pooled** connection string (`postgresql://<user>:<pass>@ep-...-pooler.<region>.aws.neon.tech/<dbname>?sslmode=require`).
2. (Optional) Preview the local read-only SQLite inspection and PostgreSQL DDL without connecting to Neon:
   ```powershell
   python database/migrate_sqlite_to_postgres.py --dry-run
   ```
3. Run the one-way migration from your local machine to Neon:
   ```powershell
   $env:DATABASE_URL = "postgresql://<user>:<pass>@ep-...-pooler.<region>.aws.neon.tech/<dbname>?sslmode=require"
   python database/migrate_sqlite_to_postgres.py
   ```
   - Opens local `database/campus.db` strictly in **read-only** URI mode (`mode=ro`) and verifies its SHA-256 checksum before and after.
   - Refuses to overwrite non-empty target PostgreSQL tables unless `--truncate-target` is explicitly supplied.
   - Copies all 10 tables in foreign-key order, synchronizes all 9 PostgreSQL identity sequences (`setval`), and verifies Dijkstra route parity.
   - Remove `$env:DATABASE_URL` (`Remove-Item Env:DATABASE_URL`) afterward so local runs continue using SQLite.

### 2. Render Web Service Configuration
- **Build Command**:
  ```bash
  pip install -r requirements.txt
  ```
- **Start Command**:
  ```bash
  gunicorn "app:create_app()" --bind 0.0.0.0:$PORT --workers 1 --threads 4 --timeout 120
  ```
  *(Alternatively, `gunicorn wsgi:app --bind 0.0.0.0:$PORT --workers 1 --threads 4 --timeout 120` is also supported via `wsgi.py`.)*
- **Single-Worker Rate-Limiting Note**: Initial production deployment intentionally uses `--workers 1` (with 4 threads) because administrator login brute-force rate limiting in `routes/admin_routes.py` is process-local (in-memory) rather than distributed or shared across processes. Shared rate-limiting storage (such as Redis or a shared database store) should be implemented before scaling to multiple Gunicorn workers or multiple application instances.
- **Health Check Path**: `/api/health`
- **Required Environment Variables on Render**:
  - `FLASK_ENV` = `production`
  - `DATABASE_URL` = `<your-neon-postgresql-connection-string>`
  - `COLLEGE_NAV_SECRET_KEY` = `<64-character random hex string>` *(auto-generated by `render.yaml`)*

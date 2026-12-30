# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project

SurviveTheMonth — a Flask expense tracker with a jungle-survival theme: users set a monthly budget (default ₹30,000), log expenses, and watch a survival meter drain as they spend. Single-file Flask backend (`backend/app.py`), Jinja2 templates + one stylesheet in `frontend/`, Python 3.12 (`runtime.txt`).

## Commands

All backend commands run inside `backend/` with the repo's venv activated:

```
cd /home/alan/expense-tracker/backend
source ../venv/bin/activate
```

- **Run the app:** `./start.sh` — gunicorn bound to `0.0.0.0:${PORT:-10000}` (default port 10000). Equivalent: `gunicorn app:app`. The dev entry `python app.py` also works (`app.run(debug=False)`).
- **Install deps:** `pip install -r requirements.txt` (Flask 3.1.3, Flask-SQLAlchemy, Flask-Migrate/alembic 1.18.4, gunicorn, psycopg2-binary, …).
- **Database:** `db.create_all()` runs automatically when the app imports, creating `surviveThemonth.db` next to `app.py` (SQLite default). Alembic migrations live in `backend/migrations/` (base revision `c05db9422c06`) but are not the source of truth — do not rely on `flask db upgrade` to match the current models; models in `app.py` win.
- **Env vars:** `SECRET_KEY` (dev default set, change for production), `DATABASE_URL` (default `sqlite:///surviveThemonth.db`; a `postgres://` → `postgresql://` shim exists for Render).
- **Tests / lint:** run the permanent pytest suite before committing:

```
cd /home/alan/expense-tracker
source venv/bin/activate
pip install -r requirements-dev.txt   # installs pytest
python -m pytest tests/               # or: python -m pytest tests/test_app.py
```

Tests use Flask's `test_client()` with an in-memory SQLite DB and
`WTF_CSRF_ENABLED=True`, covering auth, dashboard, `/add`, `/edit`,
`/delete`, `/settings`, and `/api/meter`. All tests must pass before
committing. No linter is configured.

## Architecture

**`backend/app.py`** is the entire backend (~270 lines): Flask app, SQLAlchemy `db`, config, model definitions, all routes, and `db.create_all()` at import time.

- **Models:** `User(id, username, password_hash, monthly_budget)` with `set_password`/`check_password` (werkzeug hashing) and `survival_pct()`/`current_month_spent()` (current calendar month, UTC). `Expense(id, description, amount, category, date, user_id)`. `DEFAULT_BUDGET = 30000`.
- **Auth:** raw Flask session (`session['user_id']`) plus a `login_required` decorator; passwords are hashed, never stored plain. Flask-Login is installed but unused — templates reference `current_user` in `base.html` but the app never initializes a `LoginManager`.
- **Fixed categories:** `CATEGORIES = ['Rations', 'Shelter', 'Tools', 'Medicine', 'Expedition', 'Signal', 'Supplies', 'Other']`; amounts formatted in rupees (`₹`, `en-IN` locale).
- **Routes:** `/` (landing), `/login`, `/register`, `/demo` (hardcoded `DEMO_EXPENSES`, no auth), `/dashboard` (logged-in: current-month expenses, totals, survival %), `/add` (POST), `/delete/<id>` (POST), `/settings` (budget), `/logout`, `/api/meter` (JSON: survival_pct, spent, budget, remaining), `/favicon.ico`.
- **Demo data** is hardcoded in `app.py` (`DEMO_EXPENSES`); the register flow seeds a new user with `DEFAULT_BUDGET`.

**`frontend/`** holds templates and static assets. Templates are standalone HTML documents (they do not extend `base.html`; `base.html` exists but is not consistently used):

- `landing.html`, `login.html`, `register.html`, `dashboard.html`, `settings.html`, `demo.html`, `profile.html`, `edit.html`, `404.html`, `500.html`.
- `dashboard.html` renders the survival meter, the log-expense form, the expense table, and a Chart.js (cdnjs 4.4.1) doughnut category breakdown; inline JS builds a custom legend from `cat_totals | tojson`.
- `style.css` defines all design tokens in `:root` (jungle greens/reds/yellows, Bebas Neue / Share Tech Mono / Barlow fonts from Google Fonts) and is referenced by every template via `url_for('static', filename='style.css')`.
- Static assets: `static/favicon.ico`, `icon-192.png`, `icon-512.png`, `manifest.json`.

**Deployment hints present in repo:** `backend/Procfile` (`web: gunicorn app:app`), `runtime.txt` (`python-3.12.3`) — consistent with Render-style deploys; gunicorn binds `$PORT`.

## Legacy / out of scope

`app_old.py`, `start_old.sh`, `db_init.py`, `db_reset.py`, `migrate_csv_to_db.py`, `expenses*.db`, `survive.db`, `login.html` (root), `templates_backup/`, `backup_local/` are leftovers from before the frontend/backend split — they are not imported or run by the current app. `backend/db_init.py`/`db_reset.py` target `expenses.db` with the old `title`/`created_at` schema, not the current models.

## When changing the app

- Adding a route: add it to `app.py`, create/use a template under `frontend/`, and remember `@login_required` guards user data (session-based).
- Changing models: update the class in `app.py`; `db.create_all()` only creates missing tables, it does not migrate existing ones — you may need to delete/recreate `surviveThemonth.db` locally or write an Alembic revision.
- Templates use Jinja `get_flashed_messages(with_categories=true)` for flash categories (`success`, `danger`, `warning`, `info`).
- Currency/formatting: use `"{:,.0f}".format(x)` in templates and `toLocaleString('en-IN')` in JS.
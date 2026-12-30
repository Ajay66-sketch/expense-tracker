"""Permanent test suite for SurviveTheMonth Flask app.

Uses Flask's test_client() with an in-memory SQLite database (shared via
StaticPool so all connections see the same data) and WTF_CSRF_ENABLED=True
so CSRF protection is exercised end-to-end.
"""
import os
import re
import sys

import pytest
from sqlalchemy.pool import StaticPool

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

from app import app, db, User  # noqa: E402

app.template_folder = os.path.abspath(
    os.path.join(os.path.dirname(__file__), "..", "frontend")
)
app.config["TESTING"] = True
app.config["WTF_CSRF_ENABLED"] = True
app.config["SQLALCHEMY_DATABASE_URI"] = "sqlite:///:memory:"
app.config["SQLALCHEMY_ENGINE_OPTIONS"] = {
    "connect_args": {"check_same_thread": False},
    "poolclass": StaticPool,
}


def csrf_token(html):
    """Extract the CSRF token value from rendered HTML."""
    m = re.search(r'name="csrf_token" value="([^"]+)"', html)
    assert m, "csrf_token input not found in HTML"
    return m.group(1)


def fresh_token(client, url):
    """GET a page and return a fresh CSRF token (login clears the session)."""
    r = client.get(url)
    assert r.status_code == 200, f"GET {url}: {r.status_code}"
    return csrf_token(r.data.decode())


@pytest.fixture
def client():
    app.config["SQLALCHEMY_DATABASE_URI"] = "sqlite:///:memory:"
    with app.app_context():
        db.create_all()
    with app.test_client() as client:
        yield client
    with app.app_context():
        db.drop_all()


# ── Auth flows ──────────────────────────────────────────────────────────

def test_register_and_login_logout(client):
    # Register
    token = fresh_token(client, "/register")
    r = client.post(
        "/register",
        data={
            "username": "alice",
            "password": "secret123",
            "confirm_password": "secret123",
            "monthly_budget": "20000",
            "csrf_token": token,
        },
        follow_redirects=False,
    )
    assert r.status_code in (302,), f"register: {r.status_code}"

    # session.clear() on login invalidates the CSRF token; get a fresh one
    token = fresh_token(client, "/settings")
    r = client.post(
        "/login",
        data={
            "username": "alice",
            "password": "secret123",
            "csrf_token": token,
        },
        follow_redirects=False,
    )
    assert r.status_code in (302,), f"login: {r.status_code}"

    # /demo requires no auth
    r = client.get("/demo")
    assert r.status_code == 200, f"demo: {r.status_code}"

    # Logout
    r = client.get("/logout", follow_redirects=False)
    assert r.status_code in (302,), f"logout: {r.status_code}"


# ── Dashboard ───────────────────────────────────────────────────────────

def test_empty_dashboard(client):
    # Log in as a fresh user with no expenses
    token = fresh_token(client, "/register")
    client.post(
        "/register",
        data={
            "username": "bob",
            "password": "pw",
            "confirm_password": "pw",
            "monthly_budget": "30000",
            "csrf_token": token,
        },
        follow_redirects=False,
    )
    token = fresh_token(client, "/settings")
    client.post(
        "/login",
        data={"username": "bob", "password": "pw", "csrf_token": token},
        follow_redirects=False,
    )
    r = client.get("/dashboard")
    assert r.status_code == 200, f"empty dashboard: {r.status_code}"


def test_populated_dashboard(client):
    token = fresh_token(client, "/register")
    client.post(
        "/register",
        data={
            "username": "carol",
            "password": "pw",
            "confirm_password": "pw",
            "monthly_budget": "30000",
            "csrf_token": token,
        },
        follow_redirects=False,
    )
    token = fresh_token(client, "/settings")
    client.post(
        "/login",
        data={"username": "carol", "password": "pw", "csrf_token": token},
        follow_redirects=False,
    )

    token = fresh_token(client, "/settings")
    r = client.post(
        "/add",
        data={
            "description": "Groceries",
            "amount": "1500.50",
            "category": "Rations",
            "csrf_token": token,
        },
        follow_redirects=False,
    )
    assert r.status_code in (302,), f"add: {r.status_code}"

    r = client.get("/dashboard")
    assert r.status_code == 200, f"populated dashboard: {r.status_code}"
    html = r.data.decode()
    assert "Groceries" in html
    assert "₹1,500" in html


# ── /add validation ─────────────────────────────────────────────────────

def test_add_valid(client):
    token = fresh_token(client, "/register")
    client.post(
        "/register",
        data={
            "username": "dave",
            "password": "pw",
            "confirm_password": "pw",
            "monthly_budget": "30000",
            "csrf_token": token,
        },
        follow_redirects=False,
    )
    token = fresh_token(client, "/settings")
    client.post(
        "/login",
        data={"username": "dave", "password": "pw", "csrf_token": token},
        follow_redirects=False,
    )

    token = fresh_token(client, "/settings")
    r = client.post(
        "/add",
        data={
            "description": "Valid expense",
            "amount": "100",
            "category": "Shelter",
            "csrf_token": token,
        },
        follow_redirects=False,
    )
    assert r.status_code in (302,), f"add valid: {r.status_code}"


def test_add_nan_rejected(client):
    token = fresh_token(client, "/register")
    client.post(
        "/register",
        data={
            "username": "eve",
            "password": "pw",
            "confirm_password": "pw",
            "monthly_budget": "30000",
            "csrf_token": token,
        },
        follow_redirects=False,
    )
    token = fresh_token(client, "/settings")
    client.post(
        "/login",
        data={"username": "eve", "password": "pw", "csrf_token": token},
        follow_redirects=False,
    )

    token = fresh_token(client, "/settings")
    r = client.post(
        "/add",
        data={
            "description": "NaN",
            "amount": "nan",
            "category": "Other",
            "csrf_token": token,
        },
        follow_redirects=False,
    )
    assert r.status_code in (302,), f"add nan redirect: {r.status_code}"
    with app.app_context():
        from app import Expense
        bad = Expense.query.filter_by(description="NaN").first()
        assert bad is None, "nan amount should not be persisted"


def test_add_inf_rejected(client):
    token = fresh_token(client, "/register")
    client.post(
        "/register",
        data={
            "username": "frank",
            "password": "pw",
            "confirm_password": "pw",
            "monthly_budget": "30000",
            "csrf_token": token,
        },
        follow_redirects=False,
    )
    token = fresh_token(client, "/settings")
    client.post(
        "/login",
        data={"username": "frank", "password": "pw", "csrf_token": token},
        follow_redirects=False,
    )

    token = fresh_token(client, "/settings")
    r = client.post(
        "/add",
        data={
            "description": "Inf",
            "amount": "inf",
            "category": "Other",
            "csrf_token": token,
        },
        follow_redirects=False,
    )
    assert r.status_code in (302,), f"add inf redirect: {r.status_code}"
    with app.app_context():
        from app import Expense
        bad = Expense.query.filter_by(description="Inf").first()
        assert bad is None, "inf amount should not be persisted"


def test_add_negative_rejected(client):
    token = fresh_token(client, "/register")
    client.post(
        "/register",
        data={
            "username": "grace",
            "password": "pw",
            "confirm_password": "pw",
            "monthly_budget": "30000",
            "csrf_token": token,
        },
        follow_redirects=False,
    )
    token = fresh_token(client, "/settings")
    client.post(
        "/login",
        data={"username": "grace", "password": "pw", "csrf_token": token},
        follow_redirects=False,
    )

    token = fresh_token(client, "/settings")
    r = client.post(
        "/add",
        data={
            "description": "Negative",
            "amount": "-50",
            "category": "Other",
            "csrf_token": token,
        },
        follow_redirects=False,
    )
    assert r.status_code in (302,), f"add negative redirect: {r.status_code}"
    with app.app_context():
        from app import Expense
        bad = Expense.query.filter_by(description="Negative").first()
        assert bad is None, "negative amount should not be persisted"


def test_add_long_description_rejected(client):
    token = fresh_token(client, "/register")
    client.post(
        "/register",
        data={
            "username": "heidi",
            "password": "pw",
            "confirm_password": "pw",
            "monthly_budget": "30000",
            "csrf_token": token,
        },
        follow_redirects=False,
    )
    token = fresh_token(client, "/settings")
    client.post(
        "/login",
        data={"username": "heidi", "password": "pw", "csrf_token": token},
        follow_redirects=False,
    )

    token = fresh_token(client, "/settings")
    r = client.post(
        "/add",
        data={
            "description": "x" * 201,
            "amount": "10",
            "category": "Other",
            "csrf_token": token,
        },
        follow_redirects=False,
    )
    assert r.status_code in (302,), f"add long desc redirect: {r.status_code}"
    with app.app_context():
        from app import Expense
        bad = Expense.query.filter_by(description="x" * 201).first()
        assert bad is None, "over-long description should not be persisted"


def test_add_missing_csrf_400(client):
    token = fresh_token(client, "/register")
    client.post(
        "/register",
        data={
            "username": "ivan",
            "password": "pw",
            "confirm_password": "pw",
            "monthly_budget": "30000",
            "csrf_token": token,
        },
        follow_redirects=False,
    )
    token = fresh_token(client, "/settings")
    client.post(
        "/login",
        data={"username": "ivan", "password": "pw", "csrf_token": token},
        follow_redirects=False,
    )

    r = client.post(
        "/add",
        data={"description": "No CSRF", "amount": "10", "category": "Other"},
        follow_redirects=False,
    )
    assert r.status_code == 400, f"missing CSRF should be 400, got {r.status_code}"


# ── /edit ───────────────────────────────────────────────────────────────

def test_edit_get_prefilled(client):
    token = fresh_token(client, "/register")
    client.post(
        "/register",
        data={
            "username": "judy",
            "password": "pw",
            "confirm_password": "pw",
            "monthly_budget": "30000",
            "csrf_token": token,
        },
        follow_redirects=False,
    )
    token = fresh_token(client, "/settings")
    client.post(
        "/login",
        data={"username": "judy", "password": "pw", "csrf_token": token},
        follow_redirects=False,
    )

    token = fresh_token(client, "/settings")
    client.post(
        "/add",
        data={
            "description": "Editable",
            "amount": "1234.50",
            "category": "Rations",
            "csrf_token": token,
        },
        follow_redirects=False,
    )

    with app.app_context():
        from app import Expense
        exp = Expense.query.filter_by(description="Editable").first()
        eid = exp.id

    token = fresh_token(client, "/settings")
    r = client.get(f"/edit/{eid}")
    assert r.status_code == 200, f"edit GET: {r.status_code}"
    html = r.data.decode()
    assert "Editable" in html
    assert 'name="csrf_token"' in html


def test_edit_post_update(client):
    token = fresh_token(client, "/register")
    client.post(
        "/register",
        data={
            "username": "karl",
            "password": "pw",
            "confirm_password": "pw",
            "monthly_budget": "30000",
            "csrf_token": token,
        },
        follow_redirects=False,
    )
    token = fresh_token(client, "/settings")
    client.post(
        "/login",
        data={"username": "karl", "password": "pw", "csrf_token": token},
        follow_redirects=False,
    )

    token = fresh_token(client, "/settings")
    client.post(
        "/add",
        data={
            "description": "To Update",
            "amount": "500",
            "category": "Shelter",
            "csrf_token": token,
        },
        follow_redirects=False,
    )

    with app.app_context():
        from app import Expense
        exp = Expense.query.filter_by(description="To Update").first()
        eid = exp.id

    token = fresh_token(client, "/settings")
    r = client.post(
        f"/edit/{eid}",
        data={
            "description": "Updated",
            "amount": "9999",
            "category": "Medicine",
            "csrf_token": token,
        },
        follow_redirects=False,
    )
    assert r.status_code in (302,), f"edit POST: {r.status_code}"
    with app.app_context():
        from app import Expense
        exp = Expense.query.get(eid)
        assert exp.description == "Updated"
        assert exp.amount == 9999
        assert exp.category == "Medicine"


def test_edit_ownership_check(client):
    # User 1 creates an expense
    token = fresh_token(client, "/register")
    client.post(
        "/register",
        data={
            "username": "owner",
            "password": "pw",
            "confirm_password": "pw",
            "monthly_budget": "30000",
            "csrf_token": token,
        },
        follow_redirects=False,
    )
    token = fresh_token(client, "/settings")
    client.post(
        "/login",
        data={"username": "owner", "password": "pw", "csrf_token": token},
        follow_redirects=False,
    )
    token = fresh_token(client, "/settings")
    client.post(
        "/add",
        data={
            "description": "Owned",
            "amount": "100",
            "category": "Other",
            "csrf_token": token,
        },
        follow_redirects=False,
    )
    with app.app_context():
        from app import Expense
        exp = Expense.query.filter_by(description="Owned").first()
        eid = exp.id

    # User 2 tries to edit User 1's expense
    # Log out first so /register is accessible
    client.get("/logout", follow_redirects=False)
    token = fresh_token(client, "/register")
    client.post(
        "/register",
        data={
            "username": "attacker",
            "password": "pw",
            "confirm_password": "pw",
            "monthly_budget": "30000",
            "csrf_token": token,
        },
        follow_redirects=False,
    )
    token = fresh_token(client, "/settings")
    client.post(
        "/login",
        data={"username": "attacker", "password": "pw", "csrf_token": token},
        follow_redirects=False,
    )
    token = fresh_token(client, "/settings")
    r = client.post(
        f"/edit/{eid}",
        data={
            "description": "Hacked",
            "amount": "1",
            "category": "Other",
            "csrf_token": token,
        },
        follow_redirects=False,
    )
    assert r.status_code in (302,), f"edit other user redirect: {r.status_code}"
    with app.app_context():
        from app import Expense
        exp = Expense.query.get(eid)
        assert exp.description == "Owned", "ownership check failed"


# ── /delete ─────────────────────────────────────────────────────────────

def test_delete_valid(client):
    token = fresh_token(client, "/register")
    client.post(
        "/register",
        data={
            "username": "leo",
            "password": "pw",
            "confirm_password": "pw",
            "monthly_budget": "30000",
            "csrf_token": token,
        },
        follow_redirects=False,
    )
    token = fresh_token(client, "/settings")
    client.post(
        "/login",
        data={"username": "leo", "password": "pw", "csrf_token": token},
        follow_redirects=False,
    )
    token = fresh_token(client, "/settings")
    client.post(
        "/add",
        data={
            "description": "To Delete",
            "amount": "100",
            "category": "Other",
            "csrf_token": token,
        },
        follow_redirects=False,
    )
    with app.app_context():
        from app import Expense
        exp = Expense.query.filter_by(description="To Delete").first()
        eid = exp.id

    token = fresh_token(client, "/settings")
    r = client.post(
        f"/delete/{eid}",
        data={"csrf_token": token},
        follow_redirects=False,
    )
    assert r.status_code in (302,), f"delete: {r.status_code}"
    with app.app_context():
        from app import Expense
        assert Expense.query.get(eid) is None


def test_delete_ownership_check(client):
    token = fresh_token(client, "/register")
    client.post(
        "/register",
        data={
            "username": "owner2",
            "password": "pw",
            "confirm_password": "pw",
            "monthly_budget": "30000",
            "csrf_token": token,
        },
        follow_redirects=False,
    )
    token = fresh_token(client, "/settings")
    client.post(
        "/login",
        data={"username": "owner2", "password": "pw", "csrf_token": token},
        follow_redirects=False,
    )
    token = fresh_token(client, "/settings")
    client.post(
        "/add",
        data={
            "description": "Owned2",
            "amount": "100",
            "category": "Other",
            "csrf_token": token,
        },
        follow_redirects=False,
    )
    with app.app_context():
        from app import Expense
        exp = Expense.query.filter_by(description="Owned2").first()
        eid = exp.id

    # User 2 tries to delete User 1's expense
    # Log out first so /register is accessible
    client.get("/logout", follow_redirects=False)
    token = fresh_token(client, "/register")
    client.post(
        "/register",
        data={
            "username": "attacker2",
            "password": "pw",
            "confirm_password": "pw",
            "monthly_budget": "30000",
            "csrf_token": token,
        },
        follow_redirects=False,
    )
    token = fresh_token(client, "/settings")
    client.post(
        "/login",
        data={"username": "attacker2", "password": "pw", "csrf_token": token},
        follow_redirects=False,
    )
    token = fresh_token(client, "/settings")
    r = client.post(
        f"/delete/{eid}",
        data={"csrf_token": token},
        follow_redirects=False,
    )
    assert r.status_code in (302,), f"delete other user redirect: {r.status_code}"
    with app.app_context():
        from app import Expense
        assert Expense.query.get(eid) is not None, "ownership check failed"


# ── /settings ───────────────────────────────────────────────────────────

def test_settings_valid(client):
    token = fresh_token(client, "/register")
    client.post(
        "/register",
        data={
            "username": "mia",
            "password": "pw",
            "confirm_password": "pw",
            "monthly_budget": "30000",
            "csrf_token": token,
        },
        follow_redirects=False,
    )
    token = fresh_token(client, "/settings")
    client.post(
        "/login",
        data={"username": "mia", "password": "pw", "csrf_token": token},
        follow_redirects=False,
    )
    token = fresh_token(client, "/settings")
    r = client.post(
        "/settings",
        data={"monthly_budget": "50000", "csrf_token": token},
        follow_redirects=False,
    )
    assert r.status_code in (302,), f"settings valid: {r.status_code}"
    with app.app_context():
        u = User.query.filter_by(username="mia").first()
        assert u.monthly_budget == 50000


def test_settings_nan_rejected(client):
    token = fresh_token(client, "/register")
    client.post(
        "/register",
        data={
            "username": "nan_user",
            "password": "pw",
            "confirm_password": "pw",
            "monthly_budget": "30000",
            "csrf_token": token,
        },
        follow_redirects=False,
    )
    token = fresh_token(client, "/settings")
    client.post(
        "/login",
        data={"username": "nan_user", "password": "pw", "csrf_token": token},
        follow_redirects=False,
    )
    token = fresh_token(client, "/settings")
    r = client.post(
        "/settings",
        data={"monthly_budget": "nan", "csrf_token": token},
        follow_redirects=False,
    )
    assert r.status_code in (302,), f"settings nan redirect: {r.status_code}"
    with app.app_context():
        u = User.query.filter_by(username="nan_user").first()
        assert u.monthly_budget == 30000, "nan budget should not be saved"


# ── /api/meter ──────────────────────────────────────────────────────────

def test_api_meter(client):
    token = fresh_token(client, "/register")
    client.post(
        "/register",
        data={
            "username": "meter_user",
            "password": "pw",
            "confirm_password": "pw",
            "monthly_budget": "10000",
            "csrf_token": token,
        },
        follow_redirects=False,
    )
    token = fresh_token(client, "/settings")
    client.post(
        "/login",
        data={"username": "meter_user", "password": "pw", "csrf_token": token},
        follow_redirects=False,
    )
    token = fresh_token(client, "/settings")
    client.post(
        "/add",
        data={
            "description": "Meter test",
            "amount": "2000",
            "category": "Rations",
            "csrf_token": token,
        },
        follow_redirects=False,
    )
    r = client.get("/api/meter")
    assert r.status_code == 200, f"api/meter: {r.status_code}"
    data = r.get_json()
    assert data["budget"] == 10000
    assert data["spent"] == 2000
    assert data["remaining"] == 8000
    assert data["survival_pct"] == 80.0


# ── Error pages ───────────────────────────────────────────────────────────

def test_500_page_renders_cleanly(client):
    """render_template('500.html') must not raise UndefinedError.

    base.html previously referenced current_user (Flask-Login), which is never
    initialized on this app (session-based auth only). A 500 error must render
    the 500 page, not crash again on an undefined template variable.
    """
    from flask import render_template
    with app.test_request_context():
        html = render_template('500.html')
    assert "500" in html
    assert "server took damage" in html.lower()


# ── Stale session regression ──────────────────────────────────────────────

def test_stale_user_id_session(client):
    """A user_id in session that no longer exists must not crash protected routes."""
    # Log in as a real user first
    token = fresh_token(client, "/register")
    client.post(
        "/register",
        data={
            "username": "victim",
            "password": "pw",
            "confirm_password": "pw",
            "monthly_budget": "30000",
            "csrf_token": token,
        },
        follow_redirects=False,
    )
    token = fresh_token(client, "/settings")
    client.post(
        "/login",
        data={"username": "victim", "password": "pw", "csrf_token": token},
        follow_redirects=False,
    )

    # Clobber the session with a nonexistent user_id (user deleted server-side,
    # e.g. after a DB reset on Render while the session cookie survived)
    with client.session_transaction() as sess:
        sess["user_id"] = 999999

    for url in ("/dashboard", "/settings", "/api/meter"):
        r = client.get(url, follow_redirects=False)
        assert r.status_code == 302, f"{url} with stale session: {r.status_code}"
        assert r.headers["Location"].endswith("/login"), f"{url}: {r.headers.get('Location')}"

    # Session must be cleared so the client is not stuck in a redirect loop
    with client.session_transaction() as sess:
        assert "user_id" not in sess

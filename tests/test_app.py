"""Permanent test suite for SurviveTheMonth Flask app.

Uses Flask's test_client() with an in-memory SQLite database (shared via
StaticPool so all connections see the same data) and WTF_CSRF_ENABLED=True
so CSRF protection is exercised end-to-end.
"""
import os
import re
import sys
import io
import struct
import zlib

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


def _minimal_png():
    """Return bytes of a valid 1x1 red PNG (real magic bytes)."""
    width, height = 1, 1
    raw = b'\x00' + bytes([255, 0, 0])  # filter=none, RGB red pixel
    compressed = zlib.compress(raw, 6)

    def chunk(ctype, data):
        c = ctype + data
        crc = zlib.crc32(c) & 0xFFFFFFFF
        return struct.pack('>I', len(data)) + c + struct.pack('>I', crc)

    sig = b'\x89PNG\r\n\x1a\n'
    ihdr = struct.pack('>IIBBBBB', width, height, 8, 2, 0, 0, 0)
    return sig + chunk(b'IHDR', ihdr) + chunk(b'IDAT', compressed) + chunk(b'IEND', b'')


def org_invite_code(slug):
    """Return the invite_code for an organization identified by slug."""
    with app.app_context():
        from app import Organization
        org = Organization.query.filter_by(slug=slug).first()
        assert org is not None, f"organization {slug!r} not found"
        return org.invite_code


# ── Helpers for the org-aware registration flow ────────────────────────


def _clear_session(client):
    """Drop any existing session so a different user can register/log in."""
    with client.session_transaction() as sess:
        sess.clear()


def register_user(client, username, password="pw", budget="30000",
                  org_type="create", company_name=None, company_slug=None,
                  company_budget="100000", invite_code=None, email=None):
    """Register a user, optionally creating or joining an Organization."""
    _clear_session(client)
    token = fresh_token(client, "/register")
    data = {
        "username": username,
        "password": password,
        "confirm_password": password,
        "monthly_budget": budget,
        "org_type": org_type,
        "csrf_token": token,
        "email": email or f"{username}@example.com",
    }
    if org_type == "create":
        data["company_name"] = company_name or f"{username} Company"
        data["company_slug"] = company_slug or f"{username}-co"
        data["company_budget"] = company_budget
    else:
        data["invite_code"] = invite_code
    r = client.post("/register", data=data, follow_redirects=False)
    assert r.status_code in (302,), f"register {username}: {r.status_code}"


def login_user(client, username, password="pw"):
    """Log in a registered user (clears any stale session first)."""
    _clear_session(client)
    token = fresh_token(client, "/register")
    r = client.post(
        "/login",
        data={"username": username, "password": password, "csrf_token": token},
        follow_redirects=False,
    )
    assert r.status_code in (302,), f"login {username}: {r.status_code}"


def admin_of(client, username, company_name, slug, password="pw", budget="30000",
             company_budget="100000"):
    """Register + log in a user as admin of their own Organization."""
    register_user(
        client, username, password=password, budget=budget,
        org_type="create", company_name=company_name, company_slug=slug,
        company_budget=company_budget,
    )
    login_user(client, username, password)


def employee_of(client, username, invite_code, password="pw", budget="30000"):
    """Register + log in a user as an employee joining an existing Organization."""
    _clear_session(client)
    register_user(
        client, username, password=password, budget=budget,
        org_type="join", invite_code=invite_code,
    )
    login_user(client, username, password)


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
    # Register (creates a personal company, user is admin)
    register_user(client, "alice", budget="20000")

    # session.clear() on login invalidates the CSRF token; get a fresh one
    login_user(client, "alice")

    # /demo requires no auth
    r = client.get("/demo")
    assert r.status_code == 200, f"demo: {r.status_code}"

    # Logout
    r = client.get("/logout", follow_redirects=False)
    assert r.status_code in (302,), f"logout: {r.status_code}"


# ── Dashboard ───────────────────────────────────────────────────────────

def test_empty_dashboard(client):
    # Log in as a fresh user with no expenses
    admin_of(client, "bob", "Bob Co", "bob-co", password="pw", budget="30000")
    r = client.get("/dashboard")
    assert r.status_code == 200, f"empty dashboard: {r.status_code}"


def test_populated_dashboard(client):
    admin_of(client, "carol", "Carol Co", "carol-co", password="pw", budget="30000")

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
    admin_of(client, "dave", "Dave Co", "dave-co", password="pw", budget="30000")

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
    admin_of(client, "eve", "Eve Co", "eve-co", password="pw", budget="30000")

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
    admin_of(client, "frank", "Frank Co", "frank-co", password="pw", budget="30000")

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
    admin_of(client, "grace", "Grace Co", "grace-co", password="pw", budget="30000")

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
    admin_of(client, "heidi", "Heidi Co", "heidi-co", password="pw", budget="30000")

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
    admin_of(client, "ivan", "Ivan Co", "ivan-co", password="pw", budget="30000")

    r = client.post(
        "/add",
        data={"description": "No CSRF", "amount": "10", "category": "Other"},
        follow_redirects=False,
    )
    assert r.status_code == 400, f"missing CSRF should be 400, got {r.status_code}"


# ── /edit ───────────────────────────────────────────────────────────────

def test_edit_get_prefilled(client):
    admin_of(client, "judy", "Judy Co", "judy-co", password="pw", budget="30000")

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
    admin_of(client, "karl", "Karl Co", "karl-co", password="pw", budget="30000")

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
    # User 1 (admin of Acme) creates an expense
    admin_of(client, "owner", "Acme", "acme", password="pw", budget="30000")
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

    # User 2 (different company, Globex) tries to edit User 1's expense
    _clear_session(client)
    admin_of(client, "attacker", "Globex", "globex", password="pw", budget="30000")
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
    assert r.status_code in (302,), f"edit other company redirect: {r.status_code}"
    with app.app_context():
        from app import Expense
        exp = Expense.query.get(eid)
        assert exp.description == "Owned", "ownership check failed"


# ── /delete ─────────────────────────────────────────────────────────────

def test_delete_valid(client):
    admin_of(client, "leo", "Leo Co", "leo-co", password="pw", budget="30000")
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
    # User 1 (admin of Acme) creates an expense
    admin_of(client, "owner2", "Acme", "acme", password="pw", budget="30000")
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

    # User 2 (different company, Globex) tries to delete User 1's expense
    _clear_session(client)
    admin_of(client, "attacker2", "Globex", "globex", password="pw", budget="30000")
    token = fresh_token(client, "/settings")
    r = client.post(
        f"/delete/{eid}",
        data={"csrf_token": token},
        follow_redirects=False,
    )
    assert r.status_code in (302,), f"delete other company redirect: {r.status_code}"
    with app.app_context():
        from app import Expense
        assert Expense.query.get(eid) is not None, "ownership check failed"


# ── Lock: approved / rejected expenses cannot be edited or deleted ─────────

def test_edit_approved_expense_blocked(client):
    """An approved expense cannot be edited (GET or POST): warning + redirect to dashboard."""
    admin_of(client, "judy2", "Judgy Co", "judgy-co", password="pw", budget="30000")
    token = fresh_token(client, "/settings")
    client.post(
        "/add",
        data={
            "description": "To Approve",
            "amount": "500",
            "category": "Rations",
            "csrf_token": token,
        },
        follow_redirects=False,
    )
    with app.app_context():
        from app import Expense
        exp = Expense.query.filter_by(description="To Approve").first()
        assert exp is not None
        eid = exp.id
        exp.status = "approved"
        db.session.commit()

    token = fresh_token(client, "/settings")

    # GET the edit form
    r = client.get(f"/edit/{eid}", follow_redirects=False)
    assert r.status_code == 302, f"edit approved GET: {r.status_code}"
    assert r.headers["Location"].endswith("/dashboard"), r.headers.get("Location")

    # POST the edit form
    r = client.post(
        f"/edit/{eid}",
        data={
            "description": "Hacked Edit",
            "amount": "1",
            "category": "Other",
            "csrf_token": token,
        },
        follow_redirects=False,
    )
    assert r.status_code == 302, f"edit approved POST: {r.status_code}"
    assert r.headers["Location"].endswith("/dashboard"), r.headers.get("Location")

    # Expense untouched
    with app.app_context():
        from app import Expense
        exp = Expense.query.get(eid)
        assert exp.description == "To Approve"
        assert exp.amount == 500
        assert exp.status == "approved"


def test_delete_approved_expense_blocked(client):
    """An approved expense cannot be deleted: warning + redirect to dashboard."""
    admin_of(client, "leo2", "Leo2 Co", "leo2-co", password="pw", budget="30000")
    token = fresh_token(client, "/settings")
    client.post(
        "/add",
        data={
            "description": "To Delete Approved",
            "amount": "100",
            "category": "Other",
            "csrf_token": token,
        },
        follow_redirects=False,
    )
    with app.app_context():
        from app import Expense
        exp = Expense.query.filter_by(description="To Delete Approved").first()
        assert exp is not None
        eid = exp.id
        exp.status = "approved"
        db.session.commit()

    token = fresh_token(client, "/settings")
    r = client.post(
        f"/delete/{eid}",
        data={"csrf_token": token},
        follow_redirects=False,
    )
    assert r.status_code == 302, f"delete approved: {r.status_code}"
    assert r.headers["Location"].endswith("/dashboard"), r.headers.get("Location")

    with app.app_context():
        from app import Expense
        assert Expense.query.get(eid) is not None, "approved expense was deleted"


# ── /settings ───────────────────────────────────────────────────────────

def test_settings_valid(client):
    admin_of(client, "mia", "Mia Co", "mia-co", password="pw", budget="30000")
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
    admin_of(client, "nan_user", "Nan Co", "nan-co", password="pw", budget="30000")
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
    admin_of(client, "meter_user", "Meter Co", "meter-co", password="pw", budget="10000")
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
    admin_of(client, "victim", "Victim Co", "victim-co", password="pw", budget="30000")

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


# ── Multi-tenant isolation ──────────────────────────────────────────────

def test_company_cannot_access_another_company_expenses(client):
    """(a) Company A cannot view/edit/approve Company B's expenses."""
    # Alice is admin of Acme
    admin_of(client, "alice", "Acme", "acme", password="pw", budget="30000")
    token = fresh_token(client, "/settings")
    client.post(
        "/add",
        data={
            "description": "Acme Expense",
            "amount": "100",
            "category": "Rations",
            "csrf_token": token,
        },
        follow_redirects=False,
    )
    with app.app_context():
        from app import Expense
        acme_expense = Expense.query.filter_by(description="Acme Expense").first()
        assert acme_expense is not None

    # Bob is admin of Globex (different company)
    _clear_session(client)
    admin_of(client, "bob", "Globex", "globex", password="pw", budget="30000")
    token = fresh_token(client, "/settings")
    client.post(
        "/add",
        data={
            "description": "Globex Expense",
            "amount": "200",
            "category": "Shelter",
            "csrf_token": token,
        },
        follow_redirects=False,
    )
    with app.app_context():
        from app import Expense
        globex_expense = Expense.query.filter_by(description="Globex Expense").first()
        assert globex_expense is not None

    # Alice (Acme) must not be able to edit Bob's (Globex) expense
    login_user(client, "alice")
    r = client.get(f"/edit/{globex_expense.id}", follow_redirects=False)
    assert r.status_code in (302,), f"edit cross-company: {r.status_code}"
    r = client.post(
        f"/delete/{globex_expense.id}",
        data={"csrf_token": fresh_token(client, "/settings")},
        follow_redirects=False,
    )
    assert r.status_code in (302,), f"delete cross-company: {r.status_code}"

    # Globex expense untouched
    with app.app_context():
        from app import Expense
        assert Expense.query.get(globex_expense.id).description == "Globex Expense"

    # Alice's dashboard must not list Globex expenses
    r = client.get("/dashboard")
    assert "Globex Expense" not in r.data.decode()

    # Alice's admin panel must not list Globex expenses
    r = client.get("/admin")
    assert r.status_code == 200, f"admin: {r.status_code}"
    assert "Globex Expense" not in r.data.decode()


def test_employee_gets_403_on_admin(client):
    """(b) Employees get 403 on /admin."""
    # Alice creates Acme and is admin
    admin_of(client, "alice", "Acme", "acme", password="pw", budget="30000")
    # Bob joins Acme as an employee
    invite = org_invite_code("acme")
    employee_of(client, "bob", invite, password="pw", budget="30000")

    r = client.get("/admin", follow_redirects=False)
    assert r.status_code == 403, f"employee /admin: {r.status_code}"
    assert "Access Denied" in r.data.decode() or "admin" in r.data.decode().lower()


def test_admin_can_approve_reject_and_brand(client):
    """(c) Admins can approve/reject expenses and update company branding."""
    # Alice is admin of Acme
    admin_of(client, "alice", "Acme", "acme", password="pw", budget="30000")
    # Bob joins Acme as an employee and submits an expense
    invite = org_invite_code("acme")
    employee_of(client, "bob", invite, password="pw", budget="30000")
    token = fresh_token(client, "/settings")
    client.post(
        "/add",
        data={
            "description": "Pending Item",
            "amount": "500",
            "category": "Tools",
            "csrf_token": token,
        },
        follow_redirects=False,
    )
    with app.app_context():
        from app import Expense
        expense = Expense.query.filter_by(description="Pending Item").first()
        assert expense is not None
        assert expense.status == "pending"
        eid = expense.id

    # Alice logs in and views the admin panel
    login_user(client, "alice")
    r = client.get("/admin")
    assert r.status_code == 200, f"admin GET: {r.status_code}"
    html = r.data.decode()
    assert "Pending Item" in html
    assert "Pending" in html

    # Alice approves the expense
    token = fresh_token(client, "/admin")
    r = client.post(
        f"/admin/expense/{eid}/status",
        data={"status": "approved", "csrf_token": token},
        follow_redirects=False,
    )
    assert r.status_code in (302,), f"approve: {r.status_code}"
    with app.app_context():
        from app import Expense
        assert Expense.query.get(eid).status == "approved"

    # Alice rejects the expense
    token = fresh_token(client, "/admin")
    r = client.post(
        f"/admin/expense/{eid}/status",
        data={"status": "rejected", "csrf_token": token},
        follow_redirects=False,
    )
    assert r.status_code in (302,), f"reject: {r.status_code}"
    with app.app_context():
        from app import Expense
        assert Expense.query.get(eid).status == "rejected"

    # Alice updates company branding
    token = fresh_token(client, "/admin")
    r = client.post(
        "/admin",
        data={
            "company_name": "Acme Corp",
            "monthly_budget": "250000",
            "primary_color": "#ef4444",
            "csrf_token": token,
        },
        follow_redirects=False,
    )
    assert r.status_code in (302,), f"branding update: {r.status_code}"
    with app.app_context():
        from app import Organization
        org = Organization.query.filter_by(slug="acme").first()
        assert org.name == "Acme Corp"
        assert org.monthly_budget == 250000
        assert org.primary_color == "#ef4444"


def test_join_with_wrong_invite_code_rejected(client):
    """Joining with an incorrect invite code must fail and not log the user in."""
    admin_of(client, "alice", "Acme", "acme", password="pw", budget="30000")
    _clear_session(client)
    token = fresh_token(client, "/register")
    r = client.post(
        "/register",
        data={
            "username": "bob",
            "password": "pw",
            "confirm_password": "pw",
            "monthly_budget": "30000",
            "org_type": "join",
            "invite_code": "definitely-wrong-code",
            "csrf_token": token,
        },
        follow_redirects=False,
    )
    assert r.status_code == 200, f"register wrong invite: {r.status_code}"
    with client.session_transaction() as sess:
        assert "user_id" not in sess, "user should not be logged in with wrong invite code"


def test_rotate_invite_regenerates_code(client):
    """Rotating the invite code changes the organization's invite code."""
    admin_of(client, "alice", "Acme", "acme", password="pw", budget="30000")
    login_user(client, "alice")
    with app.app_context():
        from app import Organization
        before = Organization.query.filter_by(slug="acme").first().invite_code

    token = fresh_token(client, "/admin")
    r = client.post(
        "/admin/rotate-invite",
        data={"csrf_token": token},
        follow_redirects=False,
    )
    assert r.status_code in (302,), f"rotate: {r.status_code}"

    with app.app_context():
        from app import Organization
        after = Organization.query.filter_by(slug="acme").first().invite_code
    assert after is not None and after != before, "invite code should change on rotate"


# ── Receipt uploads ──────────────────────────────────────────

def test_receipt_upload_and_download(client):
    """Valid receipt upload stores the file and /receipt/<id> serves it inline."""
    png_bytes = _minimal_png()
    admin_of(client, "receipt_user", "Receipt Co", "receipt-co", password="pw", budget="30000")
    token = fresh_token(client, "/settings")
    r = client.post(
        "/add",
        data={
            "description": "With Receipt",
            "amount": "100",
            "category": "Rations",
            "receipt": (io.BytesIO(png_bytes), "receipt.png"),
            "csrf_token": token,
        },
        follow_redirects=False,
    )
    assert r.status_code in (302,), f"add with receipt: {r.status_code}"
    with app.app_context():
        from app import Expense
        exp = Expense.query.filter_by(description="With Receipt").first()
        assert exp is not None
        assert exp.receipt_data == png_bytes
        assert exp.receipt_filename == "receipt.png"
        assert exp.receipt_mimetype == "image/png"
        eid = exp.id

    r = client.get(f"/receipt/{eid}")
    assert r.status_code == 200, f"receipt download: {r.status_code}"
    assert r.headers["Content-Type"] == "image/png", r.headers.get("Content-Type")
    assert "inline" in r.headers.get("Content-Disposition", ""), r.headers.get("Content-Disposition")
    assert r.data == png_bytes
    assert r.headers.get("X-Content-Type-Options") == "nosniff"


def test_receipt_fake_png_rejected(client):
    """A .png file with non-PNG bytes is rejected by magic-bytes verification."""
    admin_of(client, "fakepng", "FakePNG Co", "fakepng-co", password="pw", budget="30000")
    token = fresh_token(client, "/settings")
    r = client.post(
        "/add",
        data={
            "description": "Fake PNG",
            "amount": "50",
            "category": "Other",
            "receipt": (io.BytesIO(b"not-a-real-png"), "receipt.png"),
            "csrf_token": token,
        },
        follow_redirects=False,
    )
    assert r.status_code in (302,), f"add fake png: {r.status_code}"
    with app.app_context():
        from app import Expense
        exp = Expense.query.filter_by(description="Fake PNG").first()
        assert exp is None, "non-PNG bytes in a .png file should be rejected"


def test_receipt_invalid_type_rejected(client):
    """Non-allowed receipt file type (.txt) is rejected with a danger flash."""
    admin_of(client, "badtype", "BadType Co", "badtype-co", password="pw", budget="30000")
    token = fresh_token(client, "/settings")
    r = client.post(
        "/add",
        data={
            "description": "Bad Receipt",
            "amount": "50",
            "category": "Other",
            "receipt": (io.BytesIO(b"not an image"), "evil.txt"),
            "csrf_token": token,
        },
        follow_redirects=False,
    )
    assert r.status_code in (302,), f"add bad type: {r.status_code}"
    with app.app_context():
        from app import Expense
        exp = Expense.query.filter_by(description="Bad Receipt").first()
        assert exp is None, "invalid file type should not create an expense"


def test_receipt_cross_company_blocked(client):
    """An employee of another org cannot view another company's receipt."""
    # Alice (Acme) uploads an expense with a receipt
    admin_of(client, "alice", "Acme", "acme", password="pw", budget="30000")
    token = fresh_token(client, "/settings")
    png_bytes = _minimal_png()
    client.post(
        "/add",
        data={
            "description": "Acme Receipt",
            "amount": "100",
            "category": "Rations",
            "receipt": (io.BytesIO(png_bytes), "acme.png"),
            "csrf_token": token,
        },
        follow_redirects=False,
    )
    with app.app_context():
        from app import Expense
        eid = Expense.query.filter_by(description="Acme Receipt").first().id

    # Bob (Globex) logs in
    _clear_session(client)
    admin_of(client, "bob", "Globex", "globex", password="pw", budget="30000")

    r = client.get(f"/receipt/{eid}", follow_redirects=False)
    assert r.status_code == 302, f"cross-company receipt: {r.status_code}"
    assert r.headers["Location"].endswith("/dashboard"), r.headers.get("Location")


# ── CSV export ───────────────────────────────────────────────

def test_admin_export_csv(client):
    """Admin can download the current-month CSV; an employee gets 403."""
    admin_of(client, "alice", "Acme", "acme", password="pw", budget="30000")
    # Bob joins Acme as an employee
    invite = org_invite_code("acme")
    employee_of(client, "bob", invite, password="pw", budget="30000")

    token = fresh_token(client, "/settings")
    client.post(
        "/add",
        data={
            "description": "Export Item",
            "amount": "500",
            "category": "Tools",
            "csrf_token": token,
        },
        follow_redirects=False,
    )

    # Employee (bob is logged in) gets 403
    r = client.get("/admin/export.csv", follow_redirects=False)
    assert r.status_code == 403, f"employee export: {r.status_code}"

    # Admin logs in and downloads CSV
    login_user(client, "alice")
    r = client.get("/admin/export.csv", follow_redirects=False)
    assert r.status_code == 200, f"admin export: {r.status_code}"
    assert r.headers["Content-Type"] == "text/csv", r.headers.get("Content-Type")
    body = r.data.decode()
    assert "Date,Employee,Description,Category,Amount,Status,Has Receipt" in body
    assert "Export Item" in body
    assert "bob" in body
    assert "Has Receipt" in body

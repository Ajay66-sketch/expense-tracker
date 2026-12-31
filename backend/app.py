from flask import (
    Flask,
    render_template,
    redirect,
    url_for,
    request,
    session,
    flash,
    jsonify,
    send_from_directory,
    send_file,
    make_response,
)
from flask_sqlalchemy import SQLAlchemy
from werkzeug.security import generate_password_hash, check_password_hash
from flask_wtf.csrf import CSRFProtect
from datetime import datetime, timezone
from functools import wraps
import os
import re
import math
import csv
import secrets
import io
from zoneinfo import ZoneInfo
from sqlalchemy import inspect, text

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
FRONTEND_DIR = os.path.abspath(os.path.join(BASE_DIR, '..', 'frontend'))

app = Flask(__name__,
    template_folder=FRONTEND_DIR,
    static_folder=os.path.join(FRONTEND_DIR, 'static'),
    static_url_path='/static')
# Templates and static assets live in frontend/ (repo root, not backend/), so
# they must be declared explicitly: gunicorn imports app:app from backend/ with
# root_path set to backend/, where neither templates/ nor static/ exist.
app.config['SECRET_KEY'] = os.environ.get('SECRET_KEY', 'jungle-survival-secret-key-change-in-production')
# Dev fallback kept intentionally so local runs don't crash when SECRET_KEY is unset.
# Set SECRET_KEY in production — the fallback is guessable and must not be deployed.
app.config['SESSION_COOKIE_HTTPONLY'] = True
app.config['SESSION_COOKIE_SAMESITE'] = 'Lax'
# Cap total request body size so oversized receipt uploads fail fast instead of
# buffering unbounded bodies in memory. Over this limit, werkzeug raises 413
# RequestEntityTooLarge, handled below with a flash + dashboard redirect.
app.config['MAX_CONTENT_LENGTH'] = 3 * 1024 * 1024  # 3 MB

# Use Postgres in production (DATABASE_URL env var), SQLite locally
database_url = os.environ.get('DATABASE_URL', 'sqlite:///surviveThemonth.db')
# Render gives 'postgres://' but SQLAlchemy needs 'postgresql://'
if database_url.startswith('postgres://'):
    database_url = database_url.replace('postgres://', 'postgresql://', 1)
app.config['SQLALCHEMY_DATABASE_URI'] = database_url
app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False

db = SQLAlchemy(app)

csrf = CSRFProtect(app)

# ── Timezone ─────────────────────────────────────────────────
# Expense.date is stored in UTC. Month bucketing (survival %, dashboard) uses IST
# (Asia/Kolkata) so month boundaries are accurate for ₹ users.
IST = ZoneInfo('Asia/Kolkata')


def ist_month_bounds():
    """Return (start_utc, end_utc) for the current IST calendar month.

    Expense.date is stored in UTC, so we convert the IST month boundaries
    to UTC and filter with a half-open range [start_utc, end_utc) instead of
    db.extract() — which is unreliable on SQLite with timezone-aware datetimes.

    Bounds are returned as *naive* UTC datetimes so the comparison works
    cleanly against Expense.date whether the PostgreSQL column is TIMESTAMPTZ
    or a naive TIMESTAMP (aware vs naive datetimes cannot be compared by some
    database drivers).
    """
    now_ist = datetime.now(IST)
    start_ist = now_ist.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    if start_ist.month == 12:
        end_ist = start_ist.replace(year=start_ist.year + 1, month=1)
    else:
        end_ist = start_ist.replace(month=start_ist.month + 1)
    start_utc = start_ist.astimezone(timezone.utc).replace(tzinfo=None)
    end_utc = end_ist.astimezone(timezone.utc).replace(tzinfo=None)
    return start_utc, end_utc


# ── Slug helpers ─────────────────────────────────────────────


def _slugify(name):
    """Turn a company name into a URL-safe slug."""
    slug = re.sub(r'[^a-z0-9]+', '-', (name or '').lower().strip()).strip('-')
    return slug or 'org'


def _unique_slug(base):
    """Return a slug not already used by another Organization."""
    slug = base
    counter = 1
    while Organization.query.filter_by(slug=slug).first():
        slug = f"{base}-{counter}"
        counter += 1
    return slug


# ── Favicon ────────────────────────────────────────────────
@app.route('/favicon.ico')
def favicon():
    return send_from_directory(
        app.static_folder,
        'favicon.ico',
        mimetype='image/vnd.microsoft.icon'
    )

CATEGORIES = ['Rations', 'Shelter', 'Tools', 'Medicine', 'Expedition', 'Signal', 'Supplies', 'Other']
DEFAULT_BUDGET = 30000
DEFAULT_ORG_BUDGET = 100000

DEMO_EXPENSES = [
    {'id': 1, 'description': 'Base Camp Groceries', 'amount': 4200, 'category': 'Rations', 'date': '2025-07-03'},
    {'id': 2, 'description': 'Rent & Utilities', 'amount': 9500, 'category': 'Shelter', 'date': '2025-07-01'},
    {'id': 3, 'description': 'Machete & Gear', 'amount': 1800, 'category': 'Tools', 'date': '2025-07-05'},
    {'id': 4, 'description': 'Medical Kit Restock', 'amount': 650, 'category': 'Medicine', 'date': '2025-07-07'},
    {'id': 5, 'description': 'Fuel & Transit', 'amount': 2100, 'category': 'Expedition', 'date': '2025-07-08'},
]

# ── Models ───────────────────────────────────────────────────


class Organization(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(120), nullable=False)
    slug = db.Column(db.String(120), unique=True, nullable=False, index=True)
    invite_code = db.Column(db.String(32), unique=True, nullable=True)
    monthly_budget = db.Column(db.Float, default=DEFAULT_ORG_BUDGET, nullable=False)
    primary_color = db.Column(db.String(20), default='#22c55e', nullable=False)
    logo_url = db.Column(db.String(300), nullable=True)
    created_at = db.Column(db.DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))
    users = db.relationship('User', backref='organization', lazy=True, cascade='all, delete-orphan')
    expenses = db.relationship('Expense', backref='organization', lazy=True, cascade='all, delete-orphan')


class User(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(80), unique=True, nullable=False)
    password_hash = db.Column(db.String(200), nullable=False)
    monthly_budget = db.Column(db.Float, default=DEFAULT_BUDGET)
    org_id = db.Column(db.Integer, db.ForeignKey('organization.id'), nullable=True)
    role = db.Column(db.String(20), default='employee', nullable=False)  # 'admin' or 'employee'
    email = db.Column(db.String(120), nullable=True)
    expenses = db.relationship('Expense', backref='user', lazy=True, cascade='all, delete-orphan')

    def set_password(self, password):
        self.password_hash = generate_password_hash(password)

    def check_password(self, password):
        return check_password_hash(self.password_hash, password)

    def survival_pct(self):
        start_utc, end_utc = ist_month_bounds()
        month_expenses = Expense.query.filter(
            Expense.user_id == self.id,
            Expense.org_id == self.org_id,
            Expense.date >= start_utc,
            Expense.date < end_utc
        ).all()
        total_spent = sum(e.amount or 0 for e in month_expenses)
        budget = self.monthly_budget or DEFAULT_BUDGET
        if budget <= 0:
            return 0
        spent_pct = (total_spent / budget) * 100
        survival = max(0, 100 - spent_pct)
        return round(survival, 1)

    def current_month_spent(self):
        start_utc, end_utc = ist_month_bounds()
        month_expenses = Expense.query.filter(
            Expense.user_id == self.id,
            Expense.org_id == self.org_id,
            Expense.date >= start_utc,
            Expense.date < end_utc
        ).all()
        return sum(e.amount or 0 for e in month_expenses)


class Expense(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    description = db.Column(db.String(200), nullable=False)
    amount = db.Column(db.Float, nullable=False)
    category = db.Column(db.String(50), nullable=False, default='Other')
    date = db.Column(db.DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    org_id = db.Column(db.Integer, db.ForeignKey('organization.id'), nullable=True)
    status = db.Column(db.String(20), default='pending', nullable=False)  # pending, approved, rejected
    # ── Phase 2: DB-backed receipts ──────────────────────────
    receipt_data = db.Column(db.LargeBinary, nullable=True)
    receipt_filename = db.Column(db.String(200), nullable=True)
    receipt_mimetype = db.Column(db.String(100), nullable=True)


# ── Auth helpers ─────────────────────────────────────────────


def login_required(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        user_id = session.get('user_id')
        if not user_id:
            flash('You need to log in first.', 'warning')
            return redirect(url_for('login'))
        # Stale session: user_id present but the user no longer exists (e.g.
        # the DB was reset on Render while the cookie survived). Clear it and
        # send the survivor back to login instead of crashing on a None user.
        if db.session.get(User, user_id) is None:
            session.clear()
            flash('Your session is no longer valid. Please log in again.', 'warning')
            return redirect(url_for('login'))
        return f(*args, **kwargs)
    return decorated


def admin_required(f):
    """Restrict a route to users whose role is 'admin' within their org."""
    @wraps(f)
    def decorated(*args, **kwargs):
        user_id = session.get('user_id')
        if not user_id:
            flash('You need to log in first.', 'warning')
            return redirect(url_for('login'))
        if db.session.get(User, user_id) is None:
            session.clear()
            flash('Your session is no longer valid. Please log in again.', 'warning')
            return redirect(url_for('login'))
        user = db.session.get(User, user_id)
        if user.role != 'admin':
            flash('Admins only. Employee access denied.', 'danger')
            return render_template('403.html'), 403
        return f(*args, **kwargs)
    return decorated


# ── Routes ───────────────────────────────────────────────────


@app.route('/')
def index():
    return render_template('landing.html')


@app.route('/login', methods=['GET', 'POST'])
def login():
    if 'user_id' in session:
        return redirect(url_for('dashboard'))
    if request.method == 'POST':
        username = request.form.get('username', '').strip()
        password = request.form.get('password', '')
        user = User.query.filter_by(username=username).first()
        if user and user.check_password(password):
            session.clear()
            session['user_id'] = user.id
            flash(f'Welcome back, {user.username}! The jungle awaits.', 'success')
            return redirect(url_for('dashboard'))
        flash('Invalid credentials. Try again, survivor.', 'danger')
    return render_template('login.html')


@app.route('/register', methods=['GET', 'POST'])
def register():
    if 'user_id' in session:
        return redirect(url_for('dashboard'))
    if request.method == 'POST':
        username = request.form.get('username', '').strip()
        password = request.form.get('password', '')
        confirm = request.form.get('confirm_password', '')
        budget_str = request.form.get('monthly_budget', '').strip()
        org_type = request.form.get('org_type', 'create')

        if not username or not password:
            flash('Username and password are required.', 'danger')
            return render_template('register.html')
        if password != confirm:
            flash('Passwords do not match.', 'danger')
            return render_template('register.html')
        if User.query.filter_by(username=username).first():
            flash('Username already taken. Choose another.', 'danger')
            return render_template('register.html')

        budget = DEFAULT_BUDGET
        if budget_str:
            try:
                budget = float(budget_str)
                if not math.isfinite(budget) or budget <= 0:
                    raise ValueError
            except ValueError:
                flash('Invalid budget amount.', 'danger')
                return render_template('register.html')

        email = request.form.get('email', '').strip() or None

        # ── Company / org selection ──────────────────────────
        org = None
        role = 'employee'
        if org_type == 'create':
            company_name = request.form.get('company_name', '').strip()
            company_slug = request.form.get('company_slug', '').strip()
            company_budget_str = request.form.get('company_budget', '').strip()
            if not company_name:
                flash('Company name is required to create a new company.', 'danger')
                return render_template('register.html')
            slug = company_slug or _slugify(company_name)
            slug = _unique_slug(slug)
            org_budget = DEFAULT_ORG_BUDGET
            if company_budget_str:
                try:
                    org_budget = float(company_budget_str)
                    if not math.isfinite(org_budget) or org_budget <= 0:
                        raise ValueError
                except ValueError:
                    flash('Invalid company budget amount.', 'danger')
                    return render_template('register.html')
            org = Organization(
                name=company_name,
                slug=slug,
                invite_code=secrets.token_urlsafe(8),
                monthly_budget=org_budget,
            )
            db.session.add(org)
            db.session.flush()  # assign org.id before creating the user
            role = 'admin'
        elif org_type == 'join':
            invite_code = request.form.get('invite_code', '').strip()
            if not invite_code:
                flash('Invite code is required to join a company.', 'danger')
                return render_template('register.html')
            org = Organization.query.filter_by(invite_code=invite_code).first()
            if not org:
                flash('Invalid invite code.', 'danger')
                return render_template('register.html')
            role = 'employee'
        else:
            flash('Invalid company choice.', 'danger')
            return render_template('register.html')

        user = User(username=username, monthly_budget=budget, org_id=org.id, role=role, email=email)
        user.set_password(password)
        db.session.add(user)
        db.session.commit()
        session['user_id'] = user.id
        flash(f'Welcome to the jungle, {username}! Survive the month.', 'success')
        return redirect(url_for('dashboard'))
    return render_template('register.html')


@app.route('/demo')
def demo():
    total_spent = sum(e['amount'] for e in DEMO_EXPENSES)
    budget = DEFAULT_BUDGET
    survival_pct = max(0, round(100 - (total_spent / budget * 100), 1))
    return render_template('demo.html',
                           expenses=DEMO_EXPENSES,
                           total_spent=total_spent,
                           budget=budget,
                           survival_pct=survival_pct,
                           categories=CATEGORIES)


@app.route('/dashboard')
@login_required
def dashboard():
    user_id = session['user_id']
    user = db.session.get(User, user_id)
    if user is None:
        session.clear()
        flash('Your session is no longer valid. Please log in again.', 'warning')
        return redirect(url_for('login'))
    org = user.organization
    now = datetime.now(IST)
    start_utc, end_utc = ist_month_bounds()
    expenses = Expense.query.filter(
        Expense.user_id == user.id,
        Expense.org_id == user.org_id,
        Expense.date >= start_utc,
        Expense.date < end_utc
    ).order_by(Expense.date.desc()).all()
    total_spent = sum(e.amount or 0 for e in expenses)
    survival_pct = user.survival_pct()
    budget = user.monthly_budget or DEFAULT_BUDGET
    return render_template('dashboard.html',
                           user=user,
                           org=org,
                           expenses=expenses,
                           total_spent=total_spent,
                           survival_pct=survival_pct,
                           categories=CATEGORIES,
                           now=now,
                           budget=budget)


@app.route('/add', methods=['POST'])
@login_required
def add_expense():
    user_id = session['user_id']
    user = db.session.get(User, user_id)
    if user is None:
        session.clear()
        flash('Your session is no longer valid. Please log in again.', 'warning')
        return redirect(url_for('login'))
    description = request.form.get('description', '').strip()
    amount_str = request.form.get('amount', '').strip()
    category = request.form.get('category', 'Other')

    if not description or not amount_str:
        flash('Description and amount are required.', 'danger')
        return redirect(url_for('dashboard'))
    if len(description) > 200:
        flash('Description is too long (max 200 characters).', 'danger')
        return redirect(url_for('dashboard'))
    try:
        amount = float(amount_str)
        if not math.isfinite(amount) or amount <= 0:
            raise ValueError
    except ValueError:
        flash('Invalid amount entered.', 'danger')
        return redirect(url_for('dashboard'))

    if category not in CATEGORIES:
        category = 'Other'

    # ── Phase 2: optional receipt upload ─────────────────────
    receipt_data = receipt_filename = receipt_mimetype = None
    receipt = request.files.get('receipt')
    if receipt and receipt.filename:
        filename = receipt.filename
        ext = filename.rsplit('.', 1)[1].lower() if '.' in filename else ''
        if ext not in ('png', 'jpg', 'jpeg', 'pdf'):
            flash('Invalid receipt file type. Only PNG, JPG, JPEG and PDF are allowed.', 'danger')
            return redirect(url_for('dashboard'))
        file_data = receipt.read()
        if len(file_data) > 2 * 1024 * 1024:
            flash('Receipt file too large (max 2 MB).', 'danger')
            return redirect(url_for('dashboard'))
        # Verify actual file contents via magic bytes instead of trusting the
        # browser-supplied mimetype / extension.
        verified_mimetype = _detect_receipt_mimetype(file_data)
        if verified_mimetype is None:
            flash('Invalid receipt file. Contents must be a PNG, JPG, JPEG, or PDF.', 'danger')
            return redirect(url_for('dashboard'))
        receipt_data = file_data
        receipt_filename = filename
        receipt_mimetype = verified_mimetype

    expense = Expense(
        description=description,
        amount=amount,
        category=category,
        user_id=user.id,
        org_id=user.org_id,
        receipt_data=receipt_data,
        receipt_filename=receipt_filename,
        receipt_mimetype=receipt_mimetype,
    )
    db.session.add(expense)
    db.session.commit()
    flash(f'Expense logged: {description} (₹{amount:,.0f})', 'success')
    return redirect(url_for('dashboard'))


@app.route('/delete/<int:expense_id>', methods=['POST'])
@login_required
def delete_expense(expense_id):
    user_id = session['user_id']
    user = db.session.get(User, user_id)
    if user is None:
        session.clear()
        flash('Your session is no longer valid. Please log in again.', 'warning')
        return redirect(url_for('login'))
    expense = Expense.query.filter_by(
        id=expense_id,
        user_id=user.id,
        org_id=user.org_id
    ).first()
    if not expense:
        flash('Expense not found.', 'danger')
        return redirect(url_for('dashboard'))
    if expense.status != 'pending':
        flash(f'Expense is {expense.status} and cannot be deleted.', 'warning')
        return redirect(url_for('dashboard'))
    db.session.delete(expense)
    db.session.commit()
    flash('Expense removed from the log.', 'success')
    return redirect(url_for('dashboard'))


@app.route('/edit/<int:expense_id>', methods=['GET', 'POST'])
@login_required
def edit_expense(expense_id):
    user_id = session['user_id']
    user = db.session.get(User, user_id)
    if user is None:
        session.clear()
        flash('Your session is no longer valid. Please log in again.', 'warning')
        return redirect(url_for('login'))
    expense = Expense.query.filter_by(
        id=expense_id,
        user_id=user.id,
        org_id=user.org_id
    ).first()
    if not expense:
        flash('Expense not found.', 'danger')
        return redirect(url_for('dashboard'))
    if expense.status != 'pending':
        flash(f'Expense is {expense.status} and cannot be edited.', 'warning')
        return redirect(url_for('dashboard'))
    if request.method == 'POST':
        description = request.form.get('description', '').strip()
        amount_str = request.form.get('amount', '').strip()
        category = request.form.get('category', 'Other')

        if not description or not amount_str:
            flash('Description and amount are required.', 'danger')
            return render_template('edit.html', expense=expense, categories=CATEGORIES)
        if len(description) > 200:
            flash('Description is too long (max 200 characters).', 'danger')
            return render_template('edit.html', expense=expense, categories=CATEGORIES)
        try:
            amount = float(amount_str)
            if not math.isfinite(amount) or amount <= 0:
                raise ValueError
        except ValueError:
            flash('Invalid amount entered.', 'danger')
            return render_template('edit.html', expense=expense, categories=CATEGORIES)

        if category not in CATEGORIES:
            category = 'Other'

        expense.description = description
        expense.amount = amount
        expense.category = category
        db.session.commit()
        flash(f'Expense updated: {description} (₹{amount:,.0f})', 'success')
        return redirect(url_for('dashboard'))
    return render_template('edit.html', expense=expense, categories=CATEGORIES)


@app.route('/settings', methods=['GET', 'POST'])
@login_required
def settings():
    user_id = session['user_id']
    user = db.session.get(User, user_id)
    if user is None:
        session.clear()
        flash('Your session is no longer valid. Please log in again.', 'warning')
        return redirect(url_for('login'))
    if request.method == 'POST':
        budget_str = request.form.get('monthly_budget', '').strip()
        try:
            budget = float(budget_str)
            if not math.isfinite(budget) or budget <= 0:
                raise ValueError
            user.monthly_budget = budget
            db.session.commit()
            flash('Budget updated. Survive harder.', 'success')
        except ValueError:
            flash('Invalid budget amount.', 'danger')
        return redirect(url_for('settings'))
    return render_template('settings.html', user=user)


@app.route('/admin', methods=['GET', 'POST'])
@login_required
@admin_required
def admin():
    user_id = session['user_id']
    user = db.session.get(User, user_id)
    if user is None:
        session.clear()
        flash('Your session is no longer valid. Please log in again.', 'warning')
        return redirect(url_for('login'))
    org = user.organization

    if request.method == 'POST':
        company_name = request.form.get('company_name', '').strip()
        budget_str = request.form.get('monthly_budget', '').strip()
        primary_color = request.form.get('primary_color', '').strip()
        if not company_name:
            flash('Company name is required.', 'danger')
            return redirect(url_for('admin'))
        try:
            org_budget = float(budget_str)
            if not math.isfinite(org_budget) or org_budget <= 0:
                raise ValueError
        except (ValueError, TypeError):
            flash('Invalid company budget amount.', 'danger')
            return redirect(url_for('admin'))
        if primary_color and not re.match(r'^#(?:[0-9a-fA-F]{3}){1,2}$', primary_color):
            flash('Invalid color format (use hex, e.g. #22c55e).', 'danger')
            return redirect(url_for('admin'))
        org.name = company_name
        org.monthly_budget = org_budget
        if primary_color:
            org.primary_color = primary_color
        db.session.commit()
        flash('Company settings updated.', 'success')
        return redirect(url_for('admin'))

    start_utc, end_utc = ist_month_bounds()
    expenses = Expense.query.filter(
        Expense.org_id == org.id,
        Expense.date >= start_utc,
        Expense.date < end_utc
    ).order_by(Expense.date.desc()).all()
    total_approved = sum(e.amount or 0 for e in expenses if e.status == 'approved')
    total_pending = sum(e.amount or 0 for e in expenses if e.status == 'pending')
    total_rejected = sum(e.amount or 0 for e in expenses if e.status == 'rejected')
    budget = org.monthly_budget or DEFAULT_ORG_BUDGET
    return render_template('admin.html',
                           user=user,
                           org=org,
                           expenses=expenses,
                           total_approved=total_approved,
                           total_pending=total_pending,
                           total_rejected=total_rejected,
                           budget=budget,
                           categories=CATEGORIES)


@app.route('/admin/expense/<int:expense_id>/status', methods=['POST'])
@login_required
@admin_required
def admin_expense_status(expense_id):
    user_id = session['user_id']
    user = db.session.get(User, user_id)
    if user is None:
        session.clear()
        flash('Your session is no longer valid. Please log in again.', 'warning')
        return redirect(url_for('login'))
    expense = Expense.query.filter_by(
        id=expense_id,
        org_id=user.org_id
    ).first()
    if not expense:
        flash('Expense not found.', 'danger')
        return redirect(url_for('admin'))
    new_status = request.form.get('status')
    if new_status not in ('pending', 'approved', 'rejected'):
        flash('Invalid status.', 'danger')
        return redirect(url_for('admin'))
    expense.status = new_status
    db.session.commit()
    flash(f'Expense "{expense.description}" marked {new_status}.', 'success')
    return redirect(url_for('admin'))


@app.route('/receipt/<int:expense_id>')
@login_required
def receipt(expense_id):
    """Serve a stored receipt inline, strictly scoped to the user's org.

    Employees can only download their own receipts; admins can view any
    receipt in their organization.
    """
    user_id = session['user_id']
    user = db.session.get(User, user_id)
    if user is None:
        session.clear()
        flash('Your session is no longer valid. Please log in again.', 'warning')
        return redirect(url_for('login'))

    query = Expense.query.filter_by(id=expense_id, org_id=user.org_id)
    if user.role != 'admin':
        query = query.filter_by(user_id=user.id)
    expense = query.first()
    if not expense or not expense.receipt_data:
        flash('Receipt not found.', 'danger')
        return redirect(url_for('dashboard'))

    response = send_file(
        io.BytesIO(expense.receipt_data),
        mimetype=expense.receipt_mimetype or 'application/octet-stream',
        download_name=expense.receipt_filename or 'receipt',
        as_attachment=False,
    )
    response.headers['X-Content-Type-Options'] = 'nosniff'
    return response


@app.route('/admin/rotate-invite', methods=['POST'])
@login_required
@admin_required
def admin_rotate_invite():
    """Regenerate the organization's invite code."""
    user_id = session['user_id']
    user = db.session.get(User, user_id)
    if user is None:
        session.clear()
        flash('Your session is no longer valid. Please log in again.', 'warning')
        return redirect(url_for('login'))
    org = user.organization
    if org is None:
        flash('You are not part of an organization.', 'danger')
        return redirect(url_for('admin'))
    org.invite_code = secrets.token_urlsafe(8)
    db.session.commit()
    flash('Invite code rotated.', 'success')
    return redirect(url_for('admin'))


def _detect_receipt_mimetype(data):
    """Return a safe mimetype based on file magic bytes, or None.

    We verify the actual file contents instead of trusting the browser-supplied
    mimetype or extension, so a renamed or masqueraded file cannot slip through.
    """
    if data.startswith(b'\x89PNG'):
        return 'image/png'
    if data.startswith(b'\xff\xd8\xff'):
        return 'image/jpeg'
    if data.startswith(b'%PDF'):
        return 'application/pdf'
    return None


def _csv_cell(value):
    """Neutralize CSV formula injection.

    Spreadsheets (Excel, LibreOffice, Sheets) treat cells starting with =, +,
    - or @ as formulas. Prefixing with ' forces text interpretation — the
    apostrophe is not displayed, and the value is otherwise unchanged.
    """
    if isinstance(value, str) and value[:1] in ('=', '+', '-', '@'):
        return "'" + value
    return value


@app.route('/admin/export.csv')
@login_required
@admin_required
def admin_export():
    """Downloadable CSV of the company's expenses.

    Defaults to the current IST month; pass ?scope=all for all-time.
    Columns: Date,Employee,Description,Category,Amount,Status,Has Receipt.
    """
    user_id = session['user_id']
    user = db.session.get(User, user_id)
    if user is None:
        session.clear()
        flash('Your session is no longer valid. Please log in again.', 'warning')
        return redirect(url_for('login'))
    org = user.organization

    scope = request.args.get('scope', 'month')
    start_utc, end_utc = ist_month_bounds()
    query = Expense.query.filter_by(org_id=org.id)
    if scope != 'all':
        query = query.filter(Expense.date >= start_utc, Expense.date < end_utc)
    expenses = query.order_by(Expense.date.desc()).all()

    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(['Date', 'Employee', 'Description', 'Category', 'Amount', 'Status', 'Has Receipt'])
    for e in expenses:
        writer.writerow([_csv_cell(c) for c in (
            e.date.strftime('%Y-%m-%d') if e.date else '',
            e.user.username if e.user else '—',
            e.description,
            e.category or 'Other',
            f"{e.amount or 0:.2f}",
            e.status,
            'Yes' if e.receipt_data else 'No',
        )])

    response = make_response(output.getvalue())
    response.headers['Content-Type'] = 'text/csv'
    response.headers['Content-Disposition'] = 'attachment; filename=export.csv'
    return response


@app.route('/logout')
@login_required
def logout():
    session.clear()
    flash('You have left the jungle. See you next month.', 'info')
    return redirect(url_for('login'))


@app.route('/api/meter')
@login_required
def api_meter():
    user_id = session['user_id']
    user = db.session.get(User, user_id)
    if user is None:
        session.clear()
        return redirect(url_for('login'))
    pct = user.survival_pct()
    spent = user.current_month_spent()
    return jsonify({
        'survival_pct': pct,
        'spent': spent,
        'budget': user.monthly_budget,
        'remaining': user.monthly_budget - spent
    })


@app.errorhandler(500)
def internal_server_error(e):
    """Log the full traceback and render the 500 page instead of leaking it."""
    app.logger.exception('Unhandled server error: %s', e)
    return render_template('500.html'), 500


@app.errorhandler(413)
def request_entity_too_large(e):
    """Oversized request (e.g. receipt over MAX_CONTENT_LENGTH): flash danger
    and return to the dashboard instead of a plain 413 HTML page."""
    flash('Upload too large — files must be under 3 MB.', 'danger')
    return redirect(url_for('dashboard'))


def _ensure_schema():
    """Idempotently add missing B2B / Phase 2 columns to existing tables.

    `db.create_all()` only creates missing tables — it never alters existing
    ones. When deploying to an existing PostgreSQL/SQLite database (e.g. a
    Render reset that keeps the DB, or an older existing instance), newly added
    columns such as org_id, role, status and the Phase 2 receipt columns would
    be absent and cause 500s. This helper inspects the actual tables and runs
    ALTER TABLE for each missing column, so it is safe to run on every import.
    """
    inspector = inspect(db.engine)
    dialect = db.engine.dialect.name
    blob_type = 'BYTEA' if dialect == 'postgresql' else 'BLOB'

    targets = {
        'organization': [
            ('invite_code', 'VARCHAR(32)'),
        ],
        'user': [
            ('org_id', 'INTEGER'),
            ('role', "VARCHAR(20) DEFAULT 'employee'"),
            ('email', 'VARCHAR(120)'),
        ],
        'expense': [
            ('org_id', 'INTEGER'),
            ('status', "VARCHAR(20) DEFAULT 'pending'"),
            ('receipt_data', blob_type),
            ('receipt_filename', 'VARCHAR(200)'),
            ('receipt_mimetype', 'VARCHAR(100)'),
        ],
    }

    for table, columns in targets.items():
        if not inspector.has_table(table):
            continue
        existing = {col['name'] for col in inspector.get_columns(table)}
        for col_name, col_type in columns:
            if col_name not in existing:
                with db.engine.begin() as conn:
                    conn.execute(
                        text(f'ALTER TABLE "{table}" ADD COLUMN {col_name} {col_type}')
                    )

    # Backfill invite_code for any existing organizations missing one.
    orgs = Organization.query.filter(
        (Organization.invite_code == None) | (Organization.invite_code == '')
    ).all()
    for org in orgs:
        org.invite_code = secrets.token_urlsafe(8)
    if orgs:
        db.session.commit()


with app.app_context():
    db.create_all()
    _ensure_schema()


if __name__ == '__main__':
    app.run(debug=False)

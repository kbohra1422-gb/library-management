from functools import wraps
from flask import Flask, render_template, request, redirect, url_for, flash, Response, jsonify, session, send_file, abort
import sqlite3
import csv
import io
import json
import os
import secrets
import uuid
import urllib.request
from datetime import datetime, date, timedelta
from werkzeug.utils import secure_filename
from werkzeug.security import generate_password_hash, check_password_hash
from seed_catalog import CATEGORY_META, CATEGORY_BY_SLUG, CATEGORY_BY_NAME, CURATED_BOOKS

app = Flask(__name__)
app.secret_key = os.environ.get("LIBRARY_SECRET_KEY", "library_secret_key_super_secure")
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
app.config["MAX_CONTENT_LENGTH"] = 16 * 1024 * 1024  # 16 MB upload cap

UPLOAD_FOLDER = os.path.join("static", "uploads", "pdfs")
COVER_UPLOAD_FOLDER = os.path.join("static", "uploads", "books")
ALLOWED_EXTENSIONS = {"pdf"}
ALLOWED_IMAGE_EXTENSIONS = {"jpg", "jpeg", "png", "webp"}
app.config["UPLOAD_FOLDER"] = UPLOAD_FOLDER
app.config["COVER_UPLOAD_FOLDER"] = COVER_UPLOAD_FOLDER

# Borrowing policy constants
BORROW_LIMITS = {
    "Student": 3,
    "Faculty": 5,
    "Staff": 4,
    "External": 2
}
MAX_RENEWALS = 2
DAILY_FINE_RATE = 5.0

# Database file location
DATABASE = "library.db"


def get_db_connection():
    conn = sqlite3.connect(DATABASE)
    conn.row_factory = sqlite3.Row
    return conn


def log_activity(action, details="", username=None, conn=None):
    """Record an audit log entry for security and administrative traceability."""
    actor = username or session.get("username") or "System"
    owns_conn = conn is None
    if owns_conn:
        conn = get_db_connection()
    try:
        conn.execute(
            "INSERT INTO audit_logs (username, action, details) VALUES (?, ?, ?)",
            (actor, action, details)
        )
        if owns_conn:
            conn.commit()
    except sqlite3.Error:
        pass
    finally:
        if owns_conn:
            conn.close()


def init_db():
    conn = get_db_connection()
    conn.execute("""
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT UNIQUE NOT NULL,
            email TEXT UNIQUE NOT NULL,
            password_hash TEXT NOT NULL,
            full_name TEXT,
            role TEXT DEFAULT 'Admin',
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS books (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            title TEXT NOT NULL,
            author TEXT NOT NULL,
            category TEXT NOT NULL,
            status TEXT DEFAULT 'Available',
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            isbn TEXT,
            cover_url TEXT,
            total_copies INTEGER DEFAULT 1,
            available_copies INTEGER DEFAULT 1
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS members (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            email TEXT UNIQUE,
            phone TEXT,
            member_type TEXT DEFAULT 'Student',
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS borrow_records (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            book_id INTEGER NOT NULL,
            member_id INTEGER NOT NULL,
            issue_date DATE DEFAULT (date('now')),
            due_date DATE NOT NULL,
            return_date DATE,
            fine_amount REAL DEFAULT 0.0,
            fine_status TEXT DEFAULT 'None',
            renew_count INTEGER DEFAULT 0,
            status TEXT DEFAULT 'Issued',
            FOREIGN KEY (book_id) REFERENCES books(id),
            FOREIGN KEY (member_id) REFERENCES members(id)
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS reservations (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            book_id INTEGER NOT NULL,
            member_id INTEGER NOT NULL,
            request_date TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            status TEXT DEFAULT 'Pending',
            FOREIGN KEY (book_id) REFERENCES books(id),
            FOREIGN KEY (member_id) REFERENCES members(id)
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS reviews (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            book_id INTEGER NOT NULL,
            reviewer_name TEXT NOT NULL,
            rating INTEGER NOT NULL,
            comment TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (book_id) REFERENCES books(id)
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS audit_logs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT NOT NULL,
            action TEXT NOT NULL,
            details TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS favorites (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            book_id INTEGER NOT NULL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(user_id, book_id),
            FOREIGN KEY (user_id) REFERENCES users(id),
            FOREIGN KEY (book_id) REFERENCES books(id)
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS categories (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT UNIQUE NOT NULL,
            slug TEXT UNIQUE NOT NULL,
            icon TEXT DEFAULT '📚',
            description TEXT,
            gradient TEXT DEFAULT 'linear-gradient(135deg, #2563eb 0%, #1d4ed8 100%)',
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS authors (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT UNIQUE NOT NULL,
            bio TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS purchase_records (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            book_id INTEGER NOT NULL,
            copies_purchased INTEGER NOT NULL DEFAULT 1,
            purchase_price REAL DEFAULT 0.0,
            purchase_date DATE DEFAULT (date('now')),
            supplier_name TEXT,
            notes TEXT,
            added_by TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (book_id) REFERENCES books(id)
        )
    """)

    cursor = conn.cursor()
    cursor.execute("PRAGMA table_info(books)")
    existing_cols = [row[1] for row in cursor.fetchall()]
    if "isbn" not in existing_cols:
        cursor.execute("ALTER TABLE books ADD COLUMN isbn TEXT")
    if "cover_url" not in existing_cols:
        cursor.execute("ALTER TABLE books ADD COLUMN cover_url TEXT")
    if "total_copies" not in existing_cols:
        cursor.execute("ALTER TABLE books ADD COLUMN total_copies INTEGER DEFAULT 1")
    if "available_copies" not in existing_cols:
        cursor.execute("ALTER TABLE books ADD COLUMN available_copies INTEGER DEFAULT 1")
    if "pdf_url" not in existing_cols:
        cursor.execute("ALTER TABLE books ADD COLUMN pdf_url TEXT")
    if "subcategory" not in existing_cols:
        cursor.execute("ALTER TABLE books ADD COLUMN subcategory TEXT")
    if "description" not in existing_cols:
        cursor.execute("ALTER TABLE books ADD COLUMN description TEXT")
    if "publication_year" not in existing_cols:
        cursor.execute("ALTER TABLE books ADD COLUMN publication_year INTEGER")
    if "is_featured" not in existing_cols:
        cursor.execute("ALTER TABLE books ADD COLUMN is_featured INTEGER DEFAULT 0")
    if "popularity_score" not in existing_cols:
        cursor.execute("ALTER TABLE books ADD COLUMN popularity_score INTEGER DEFAULT 0")
    if "publisher" not in existing_cols:
        cursor.execute("ALTER TABLE books ADD COLUMN publisher TEXT")
    if "summary" not in existing_cols:
        cursor.execute("ALTER TABLE books ADD COLUMN summary TEXT")

    cursor.execute("PRAGMA table_info(borrow_records)")
    borrow_cols = [row[1] for row in cursor.fetchall()]
    if "fine_status" not in borrow_cols:
        cursor.execute("ALTER TABLE borrow_records ADD COLUMN fine_status TEXT DEFAULT 'None'")
    if "renew_count" not in borrow_cols:
        cursor.execute("ALTER TABLE borrow_records ADD COLUMN renew_count INTEGER DEFAULT 0")

    # Seed Default Demo Accounts if users table is empty
    cursor.execute("SELECT COUNT(*) FROM users")
    if cursor.fetchone()[0] == 0:
        admin_hash = generate_password_hash("admin123")
        student_hash = generate_password_hash("student123")
        cursor.execute("""
            INSERT INTO users (username, email, password_hash, full_name, role)
            VALUES (?, ?, ?, ?, ?)
        """, ("admin", "admin@library.local", admin_hash, "System Administrator", "Admin"))
        cursor.execute("""
            INSERT INTO users (username, email, password_hash, full_name, role)
            VALUES (?, ?, ?, ?, ?)
        """, ("student", "student@library.local", student_hash, "Rahul Student", "Student"))
        cursor.execute("""
            INSERT OR IGNORE INTO members (name, email, member_type)
            VALUES (?, ?, ?)
        """, ("Rahul Student", "student@library.local", "Student"))

    seed_curated_catalog(conn)

    os.makedirs(app.config["UPLOAD_FOLDER"], exist_ok=True)
    os.makedirs(app.config["COVER_UPLOAD_FOLDER"], exist_ok=True)
    os.makedirs(os.path.join("static", "covers"), exist_ok=True)
    conn.commit()
    conn.close()


def _slugify(text):
    clean = "".join(ch.lower() if ch.isalnum() else "-" for ch in text.strip())
    while "--" in clean:
        clean = clean.replace("--", "-")
    return clean.strip("-") or "general"


def sync_category_and_author(conn, category_name, author_name):
    """Ensure category and author entries exist in their normalized lookup tables."""
    if category_name:
        meta = CATEGORY_BY_NAME.get(category_name, {})
        conn.execute(
            """
            INSERT OR IGNORE INTO categories (name, slug, icon, description, gradient)
            VALUES (?, ?, ?, ?, ?)
            """,
            (
                category_name,
                meta.get("slug") or _slugify(category_name),
                meta.get("icon", "📚"),
                meta.get("description", f"Explore curated titles in {category_name}."),
                meta.get("gradient", "linear-gradient(135deg, #2563eb 0%, #1d4ed8 100%)")
            )
        )
    if author_name:
        conn.execute("INSERT OR IGNORE INTO authors (name) VALUES (?)", (author_name,))


def seed_curated_catalog(conn):
    """Idempotently normalize existing books and seed curated digital library titles without duplicates."""
    conn.execute("UPDATE books SET title = TRIM(title), author = TRIM(author), category = TRIM(category)")
    conn.execute(
        "UPDATE books SET title = 'Think and Grow Rich', author = 'Napoleon Hill' WHERE LOWER(TRIM(title)) = 'think and grow' AND LOWER(TRIM(author)) LIKE '%napoleon hill%'"
    )

    for cat in CATEGORY_META:
        conn.execute(
            """
            INSERT OR IGNORE INTO categories (name, slug, icon, description, gradient)
            VALUES (?, ?, ?, ?, ?)
            """,
            (cat["name"], cat["slug"], cat["icon"], cat["description"], cat["gradient"])
        )

    for b in CURATED_BOOKS:
        existing = conn.execute(
            "SELECT id FROM books WHERE LOWER(TRIM(title)) = LOWER(?) OR (isbn IS NOT NULL AND isbn != '' AND isbn = ?)",
            (b["title"], b.get("isbn", ""))
        ).fetchone()

        if existing:
            conn.execute(
                """
                UPDATE books
                SET author = ?,
                    category = ?,
                    subcategory = COALESCE(NULLIF(subcategory, ''), ?),
                    publisher = COALESCE(NULLIF(publisher, ''), ?),
                    description = COALESCE(NULLIF(description, ''), ?),
                    summary = COALESCE(NULLIF(summary, ''), ?),
                    publication_year = COALESCE(publication_year, ?),
                    isbn = COALESCE(NULLIF(isbn, ''), ?),
                    cover_url = COALESCE(NULLIF(cover_url, ''), ?),
                    is_featured = CASE WHEN is_featured = 1 THEN 1 ELSE ? END,
                    popularity_score = CASE WHEN popularity_score > 0 THEN popularity_score ELSE ? END
                WHERE id = ?
                """,
                (
                    b["author"],
                    b["category"],
                    b["subcategory"],
                    b.get("publisher"),
                    b["description"],
                    b.get("summary"),
                    b["publication_year"],
                    b["isbn"],
                    b["cover_url"],
                    b["is_featured"],
                    b["popularity_score"],
                    existing["id"]
                )
            )
        else:
            conn.execute(
                """
                INSERT INTO books (
                    title, author, category, subcategory, publisher, description, summary, publication_year,
                    status, isbn, cover_url, total_copies, available_copies, is_featured, popularity_score
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    b["title"],
                    b["author"],
                    b["category"],
                    b["subcategory"],
                    b.get("publisher"),
                    b["description"],
                    b.get("summary"),
                    b["publication_year"],
                    b.get("status", "Available"),
                    b["isbn"],
                    b["cover_url"],
                    b.get("total_copies", 3),
                    b.get("available_copies", 3),
                    b.get("is_featured", 0),
                    b.get("popularity_score", 80)
                )
            )
        sync_category_and_author(conn, b["category"], b["author"])

    for row in conn.execute("SELECT DISTINCT category, author FROM books").fetchall():
        sync_category_and_author(conn, row["category"], row["author"])


def get_user_favorite_ids(conn, user_id=None):
    uid = user_id or session.get("user_id")
    if not uid:
        return set()
    rows = conn.execute("SELECT book_id FROM favorites WHERE user_id = ?", (uid,)).fetchall()
    return {r["book_id"] for r in rows}


def generate_csrf_token():
    """Generate and persist a per-session CSRF token."""
    if "_csrf_token" not in session:
        session["_csrf_token"] = secrets.token_hex(32)
    return session["_csrf_token"]


@app.before_request
def validate_csrf_token():
    """Verify CSRF tokens on state-changing POST requests when enabled."""
    if request.method == "POST" and app.config.get("WTF_CSRF_ENABLED", True):
        token = session.get("_csrf_token")
        submitted = request.form.get("csrf_token") or request.headers.get("X-CSRF-Token")
        if not token or not submitted or not secrets.compare_digest(token, submitted):
            abort(400, description="Invalid or missing CSRF token. Please refresh and try again.")


@app.context_processor
def inject_user():
    """Injects current_user dictionary and csrf_token helper into all Jinja2 templates."""
    base_ctx = {"csrf_token": generate_csrf_token}
    if "user_id" in session:
        base_ctx["current_user"] = {
            "id": session.get("user_id"),
            "username": session.get("username"),
            "email": session.get("email"),
            "full_name": session.get("full_name"),
            "role": session.get("role", "Member"),
            "is_staff": session.get("role") in ["Admin", "Librarian"]
        }
    else:
        base_ctx["current_user"] = None
    return base_ctx


def is_staff():
    return session.get("role") in ["Admin", "Librarian"]


def login_required(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if "user_id" not in session:
            flash("Please sign in to access your library account.", "warning")
            return redirect(url_for("login_page", next=request.url))
        return f(*args, **kwargs)
    return decorated_function


def admin_required(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if "user_id" not in session:
            flash("Please log in with admin privileges.", "warning")
            return redirect(url_for("login_page", next=request.url))
        if not is_staff():
            flash("Access restricted: Administrator or Librarian role required.", "danger")
            return redirect(url_for("home_page"))
        return f(*args, **kwargs)
    return decorated_function


@app.route("/")
def index():
    """Initial landing: direct guests to login, or logged-in users to home."""
    if "user_id" in session:
        return redirect(url_for("home_page"))
    return redirect(url_for("login_page"))


@app.route("/home")
@login_required
def home_page():
    """Modern Digital Library Home Page with 11 curated book shelves."""
    conn = get_db_connection()

    total_books = conn.execute("SELECT COUNT(*) FROM books").fetchone()[0]
    available_books = conn.execute("SELECT COUNT(*) FROM books WHERE COALESCE(available_copies, 1) > 0 AND status = 'Available'").fetchone()[0]
    borrowed_books = conn.execute("SELECT COUNT(*) FROM books WHERE status = 'Borrowed' OR COALESCE(available_copies, 1) = 0").fetchone()[0]
    total_categories = conn.execute("SELECT COUNT(DISTINCT category) FROM books").fetchone()[0]
    total_members = conn.execute("SELECT COUNT(*) FROM members").fetchone()[0]
    total_reservations = conn.execute("SELECT COUNT(*) FROM reservations WHERE status IN ('Pending', 'Ready')").fetchone()[0]
    total_ebooks = conn.execute("SELECT COUNT(*) FROM books WHERE pdf_url IS NOT NULL AND pdf_url != ''").fetchone()[0]

    today_str = date.today().isoformat()
    overdue_total = conn.execute(
        "SELECT COUNT(*) FROM borrow_records WHERE status = 'Issued' AND due_date < ?",
        (today_str,)
    ).fetchone()[0]
    ready_reservations_total = conn.execute(
        "SELECT COUNT(*) FROM reservations WHERE status = 'Ready'"
    ).fetchone()[0]

    # Home Sections 1-3: Featured, Recently Added, Popular
    featured_books = conn.execute(
        "SELECT * FROM books WHERE is_featured = 1 ORDER BY popularity_score DESC, id DESC LIMIT 5"
    ).fetchall()
    if not featured_books:
        featured_books = conn.execute("SELECT * FROM books ORDER BY id DESC LIMIT 5").fetchall()

    recent_books = conn.execute("SELECT * FROM books ORDER BY id DESC LIMIT 5").fetchall()
    popular_books = conn.execute(
        "SELECT * FROM books ORDER BY popularity_score DESC, id DESC LIMIT 5"
    ).fetchall()

    # Home Sections 4-11: Category-wise shelves (all 8 requested categories)
    category_shelves = []
    for cat in CATEGORY_META:
        cat_books = conn.execute(
            "SELECT * FROM books WHERE category = ? ORDER BY popularity_score DESC, id DESC LIMIT 5",
            (cat["name"],)
        ).fetchall()
        cat_count = conn.execute(
            "SELECT COUNT(*) FROM books WHERE category = ?",
            (cat["name"],)
        ).fetchone()[0]
        category_shelves.append({
            "name": cat["name"],
            "slug": cat["slug"],
            "icon": cat["icon"],
            "gradient": cat["gradient"],
            "description": cat["description"],
            "count": cat_count,
            "books": cat_books
        })

    # Categories list
    categories = conn.execute("SELECT DISTINCT category FROM books ORDER BY category").fetchall()

    # Recent Reviews (up to 4)
    recent_reviews = conn.execute("""
        SELECT r.reviewer_name, r.rating, r.comment, r.created_at, b.title as book_title, b.id as book_id
        FROM reviews r
        JOIN books b ON r.book_id = b.id
        ORDER BY r.id DESC LIMIT 4
    """).fetchall()

    # User active borrows, ready holds, & favorites
    user_borrows = []
    user_overdue_count = 0
    user_ready_holds = []
    favorite_ids = get_user_favorite_ids(conn)
    if "user_id" in session:
        user_email = session.get("email")
        member_row = conn.execute("SELECT id FROM members WHERE email = ?", (user_email,)).fetchone()
        if member_row:
            member_id = member_row["id"]
            user_borrows = conn.execute("""
                SELECT br.*, b.title as book_title, b.author as book_author
                FROM borrow_records br
                JOIN books b ON br.book_id = b.id
                WHERE br.member_id = ? AND br.status = 'Issued'
                ORDER BY br.id DESC
            """, (member_id,)).fetchall()
            user_overdue_count = sum(1 for ub in user_borrows if ub["due_date"] < today_str)
            user_ready_holds = conn.execute("""
                SELECT res.*, b.title as book_title
                FROM reservations res
                JOIN books b ON res.book_id = b.id
                WHERE res.member_id = ? AND res.status = 'Ready'
            """, (member_id,)).fetchall()

    conn.close()

    stats = {
        "total": total_books,
        "available": available_books,
        "borrowed": borrowed_books,
        "categories": total_categories,
        "members": total_members,
        "reservations": total_reservations,
        "ebooks": total_ebooks,
        "overdue": overdue_total,
        "ready_holds": ready_reservations_total,
        "favorites": len(favorite_ids)
    }

    return render_template(
        "home.html",
        stats=stats,
        featured_books=featured_books,
        recent_books=recent_books,
        popular_books=popular_books,
        category_shelves=category_shelves,
        category_meta=CATEGORY_META,
        categories=[c["category"] for c in categories],
        recent_reviews=recent_reviews,
        user_borrows=user_borrows,
        user_overdue_count=user_overdue_count,
        user_ready_holds=user_ready_holds,
        favorite_ids=favorite_ids,
        today_date=today_str,
        active_page="home"
    )


@app.route("/categories")
@login_required
def categories_directory():
    """Dedicated Directory of all Book Genres & Categories from SQLite."""
    conn = get_db_connection()
    db_cats = conn.execute("SELECT * FROM categories ORDER BY id ASC").fetchall()
    cards = []
    for cat in db_cats:
        count = conn.execute("SELECT COUNT(*) FROM books WHERE category = ?", (cat["name"],)).fetchone()[0]
        avail = conn.execute(
            "SELECT COUNT(*) FROM books WHERE category = ? AND status = 'Available'",
            (cat["name"],)
        ).fetchone()[0]
        meta = CATEGORY_BY_NAME.get(cat["name"], {})
        cards.append({
            "name": cat["name"],
            "slug": cat["slug"],
            "icon": cat["icon"] or "📚",
            "description": cat["description"] or f"Explore curated titles in {cat['name']}.",
            "gradient": cat["gradient"] or "linear-gradient(135deg, #2563eb 0%, #1d4ed8 100%)",
            "subcategories": meta.get("subcategories", []),
            "count": count,
            "available": avail
        })
    conn.close()
    return render_template("categories.html", categories=cards, active_page="categories")


@app.route("/category/<slug>")
@login_required
def category_page(slug):
    """Dedicated Category Page showing banner, stats, search/filters, and genre books."""
    conn = get_db_connection()
    cat_row = conn.execute("SELECT * FROM categories WHERE slug = ?", (slug,)).fetchone()
    cat_info = CATEGORY_BY_SLUG.get(slug)

    if cat_row:
        cat_info = {
            "name": cat_row["name"],
            "slug": cat_row["slug"],
            "icon": cat_row["icon"] or "📚",
            "description": cat_row["description"] or f"Explore all curated titles in {cat_row['name']}.",
            "gradient": cat_row["gradient"] or "linear-gradient(135deg, #2563eb 0%, #1d4ed8 100%)",
            "subcategories": CATEGORY_BY_NAME.get(cat_row["name"], {}).get("subcategories", [])
        }
    elif not cat_info:
        all_cats = conn.execute("SELECT DISTINCT category FROM books").fetchall()
        matched_name = next((c["category"] for c in all_cats if _slugify(c["category"]) == slug.lower()), None)
        if not matched_name:
            conn.close()
            flash("Category not found.", "warning")
            return redirect(url_for("categories_directory"))
        cat_info = {
            "name": matched_name,
            "slug": slug,
            "icon": "📚",
            "description": f"Explore all curated titles in {matched_name}.",
            "gradient": "linear-gradient(135deg, #2563eb 0%, #1d4ed8 100%)",
            "subcategories": []
        }

    search_query = request.args.get("q", "").strip()
    subcategory_filter = request.args.get("subcategory", "").strip()
    author_filter = request.args.get("author", "").strip()
    status_filter = request.args.get("status", "").strip()
    year_filter = request.args.get("year", "").strip()
    sort_by = request.args.get("sort", "popular").strip()

    where_clause = " WHERE category = ?"
    params = [cat_info["name"]]

    if search_query:
        where_clause += " AND (title LIKE ? OR author LIKE ? OR isbn LIKE ? OR COALESCE(subcategory, '') LIKE ? OR COALESCE(description, '') LIKE ?)"
        w = f"%{search_query}%"
        params.extend([w, w, w, w, w])

    if subcategory_filter:
        where_clause += " AND subcategory = ?"
        params.append(subcategory_filter)

    if author_filter:
        where_clause += " AND author = ?"
        params.append(author_filter)

    if status_filter:
        where_clause += " AND status = ?"
        params.append(status_filter)

    if year_filter:
        try:
            where_clause += " AND publication_year = ?"
            params.append(int(year_filter))
        except ValueError:
            pass

    order_clause = " ORDER BY popularity_score DESC, id DESC"
    if sort_by == "newest":
        order_clause = " ORDER BY id DESC"
    elif sort_by == "title_asc":
        order_clause = " ORDER BY title ASC"
    elif sort_by == "year_desc":
        order_clause = " ORDER BY COALESCE(publication_year, 0) DESC"

    books = conn.execute(f"SELECT * FROM books{where_clause}{order_clause}", params).fetchall()
    total_in_cat = conn.execute("SELECT COUNT(*) FROM books WHERE category = ?", (cat_info["name"],)).fetchone()[0]
    avail_in_cat = conn.execute(
        "SELECT COUNT(*) FROM books WHERE category = ? AND status = 'Available'",
        (cat_info["name"],)
    ).fetchone()[0]
    subcats = [r[0] for r in conn.execute(
        "SELECT DISTINCT subcategory FROM books WHERE category = ? AND subcategory IS NOT NULL AND subcategory != '' ORDER BY subcategory",
        (cat_info["name"],)
    ).fetchall()]
    authors = [r[0] for r in conn.execute(
        "SELECT DISTINCT author FROM books WHERE category = ? ORDER BY author ASC",
        (cat_info["name"],)
    ).fetchall()]
    years = [r[0] for r in conn.execute(
        "SELECT DISTINCT publication_year FROM books WHERE category = ? AND publication_year IS NOT NULL ORDER BY publication_year DESC",
        (cat_info["name"],)
    ).fetchall()]
    favorite_ids = get_user_favorite_ids(conn)
    all_db_cats = conn.execute("SELECT name, slug, icon FROM categories ORDER BY id ASC").fetchall()
    conn.close()

    return render_template(
        "category.html",
        cat=cat_info,
        books=books,
        total_in_cat=total_in_cat,
        avail_in_cat=avail_in_cat,
        subcategories=subcats,
        authors=authors,
        years=years,
        search_query=search_query,
        selected_subcategory=subcategory_filter,
        selected_author=author_filter,
        selected_status=status_filter,
        selected_year=year_filter,
        selected_sort=sort_by,
        favorite_ids=favorite_ids,
        all_categories=all_db_cats,
        active_page="categories"
    )


@app.route("/book/<int:book_id>")
@login_required
def book_detail_page(book_id):
    """Detailed book view with full description, summary, publisher, cover, borrow/return, and similar books."""
    conn = get_db_connection()
    book = conn.execute("SELECT * FROM books WHERE id = ?", (book_id,)).fetchone()
    if not book:
        conn.close()
        flash("Book not found.", "danger")
        return redirect(url_for("books_catalog"))

    reviews = conn.execute("SELECT * FROM reviews WHERE book_id = ? ORDER BY id DESC", (book_id,)).fetchall()
    avg_row = conn.execute("SELECT AVG(rating) as avg_rating, COUNT(*) as count FROM reviews WHERE book_id = ?", (book_id,)).fetchone()
    related_books = conn.execute(
        "SELECT * FROM books WHERE category = ? AND id != ? ORDER BY popularity_score DESC LIMIT 4",
        (book["category"], book_id)
    ).fetchall()
    favorite_ids = get_user_favorite_ids(conn)

    active_user_loan = None
    user_email = session.get("email")
    if user_email:
        active_user_loan = conn.execute(
            """
            SELECT br.*
            FROM borrow_records br
            JOIN members m ON br.member_id = m.id
            WHERE br.book_id = ? AND m.email = ? AND br.status = 'Issued'
            ORDER BY br.id DESC LIMIT 1
            """,
            (book_id, user_email)
        ).fetchone()

    cat_row = conn.execute("SELECT * FROM categories WHERE name = ?", (book["category"],)).fetchone()
    conn.close()

    return render_template(
        "book_detail.html",
        book=book,
        reviews=reviews,
        avg_rating=round(avg_row["avg_rating"], 1) if avg_row["avg_rating"] else None,
        review_count=avg_row["count"],
        related_books=related_books,
        favorite_ids=favorite_ids,
        active_user_loan=active_user_loan,
        category_meta=cat_row or CATEGORY_BY_NAME.get(book["category"]),
        active_page="books"
    )


@app.route("/favorites")
@login_required
def favorites_page():
    """Displays the logged-in user's favorited books."""
    search_query = request.args.get("q", "").strip()
    category_filter = request.args.get("category", "").strip()
    conn = get_db_connection()

    sql = """
        SELECT b.*
        FROM favorites f
        JOIN books b ON f.book_id = b.id
        WHERE f.user_id = ?
    """
    params = [session["user_id"]]

    if search_query:
        sql += " AND (b.title LIKE ? OR b.author LIKE ? OR b.category LIKE ? OR COALESCE(b.isbn, '') LIKE ?)"
        w = f"%{search_query}%"
        params.extend([w, w, w, w])

    if category_filter:
        sql += " AND b.category = ?"
        params.append(category_filter)

    sql += " ORDER BY f.id DESC"
    books = conn.execute(sql, params).fetchall()
    favorite_ids = get_user_favorite_ids(conn)
    categories = [r[0] for r in conn.execute("SELECT DISTINCT category FROM books ORDER BY category").fetchall()]
    conn.close()

    return render_template(
        "favorites.html",
        books=books,
        favorite_ids=favorite_ids,
        categories=categories,
        search_query=search_query,
        selected_category=category_filter,
        active_page="favorites"
    )


@app.route("/favorites/toggle/<int:book_id>", methods=["POST"])
@login_required
def toggle_favorite(book_id):
    """Toggle a book in the user's Favorites list (supports form redirect & JSON fetch)."""
    conn = get_db_connection()
    book = conn.execute("SELECT id, title FROM books WHERE id = ?", (book_id,)).fetchone()
    if not book:
        conn.close()
        if request.headers.get("X-Requested-With") == "XMLHttpRequest":
            return jsonify({"success": False, "message": "Book not found"}), 404
        flash("Book not found.", "danger")
        return redirect(url_for("books_catalog"))

    existing = conn.execute(
        "SELECT id FROM favorites WHERE user_id = ? AND book_id = ?",
        (session["user_id"], book_id)
    ).fetchone()

    if existing:
        conn.execute("DELETE FROM favorites WHERE id = ?", (existing["id"],))
        favorited = False
        msg = f'Removed "{book["title"]}" from Favorites.'
    else:
        conn.execute(
            "INSERT INTO favorites (user_id, book_id) VALUES (?, ?)",
            (session["user_id"], book_id)
        )
        favorited = True
        msg = f'Added "{book["title"]}" to Favorites!'

    conn.commit()
    fav_count = conn.execute("SELECT COUNT(*) FROM favorites WHERE user_id = ?", (session["user_id"],)).fetchone()[0]
    conn.close()

    if request.headers.get("X-Requested-With") == "XMLHttpRequest" or "application/json" in request.headers.get("Accept", ""):
        return jsonify({"success": True, "favorited": favorited, "count": fav_count, "message": msg})

    flash(msg, "info" if not favorited else "success")
    ref = request.referrer
    if ref and ref.startswith(request.host_url):
        return redirect(ref)
    return redirect(url_for("books_catalog"))


@app.route("/borrow/self/<int:book_id>", methods=["POST"])
@login_required
def self_borrow_book(book_id):
    """Allow a logged-in patron or staff member to borrow an available book directly from catalog cards."""
    conn = get_db_connection()
    book = conn.execute("SELECT * FROM books WHERE id = ?", (book_id,)).fetchone()
    if not book:
        conn.close()
        flash("Book not found.", "danger")
        return redirect(url_for("books_catalog"))

    member = _get_or_create_member_for_user(conn)
    if not member:
        conn.close()
        flash("Please ensure your profile has a valid email address before borrowing.", "warning")
        return redirect(url_for("profile_page"))

    due_date = (date.today() + timedelta(days=14)).isoformat()
    ok, msg = _perform_issue(conn, book, member, due_date)
    if ok:
        conn.commit()
        flash(msg, "success")
    else:
        flash(msg, "warning")
    conn.close()

    ref = request.referrer
    if ref and ref.startswith(request.host_url):
        return redirect(ref)
    return redirect(url_for("books_catalog"))


@app.route("/borrow/return-self/<int:id>", methods=["POST"])
@login_required
def return_self_book(id):
    """Allow a logged-in user to return their own borrowed book from Book Details, Home, or Profile."""
    conn = get_db_connection()
    record = conn.execute(
        """
        SELECT br.*, m.email as member_email
        FROM borrow_records br
        JOIN members m ON br.member_id = m.id
        WHERE br.id = ?
        """,
        (id,)
    ).fetchone()

    if not record or record["status"] != "Issued":
        conn.close()
        flash("Active borrow record not found.", "danger")
        return redirect(url_for("books_catalog"))

    if not is_staff() and record["member_email"] != session.get("email"):
        conn.close()
        flash("Access denied: you can only return your own borrowed books.", "danger")
        return redirect(url_for("home_page"))

    fine, alert_msg = _perform_return(conn, record)
    conn.commit()
    conn.close()
    if alert_msg:
        flash(alert_msg, "info")
    if fine > 0:
        flash(f"Book returned! Late fine calculated: ₹{fine:.2f} (Unpaid)", "warning")
    else:
        flash("Book returned successfully! Thank you.", "success")

    ref = request.referrer
    if ref and ref.startswith(request.host_url):
        return redirect(ref)
    return redirect(url_for("book_detail_page", book_id=record["book_id"]))


@app.route("/books")
@app.route("/catalog")
@login_required
def books_catalog():
    """Full Books Catalog with Advanced Search, Multi-Filters, Sorting, and Pagination."""
    search_query = request.args.get("q", "").strip()
    category_filter = request.args.get("category", "").strip()
    subcategory_filter = request.args.get("subcategory", "").strip()
    author_filter = request.args.get("author", "").strip()
    status_filter = request.args.get("status", "").strip()
    year_filter = request.args.get("year", "").strip()
    sort_by = request.args.get("sort", "newest").strip()
    view_mode = request.args.get("view", "").strip()
    page = max(1, request.args.get("page", 1, type=int))
    per_page = 12

    conn = get_db_connection()

    where_clause = " WHERE 1=1"
    params = []

    if search_query:
        where_clause += " AND (title LIKE ? OR author LIKE ? OR category LIKE ? OR COALESCE(subcategory, '') LIKE ? OR COALESCE(isbn, '') LIKE ? OR COALESCE(description, '') LIKE ?)"
        wildcard = f"%{search_query}%"
        params.extend([wildcard, wildcard, wildcard, wildcard, wildcard, wildcard])

    if category_filter:
        where_clause += " AND category = ?"
        params.append(category_filter)

    if subcategory_filter:
        where_clause += " AND subcategory = ?"
        params.append(subcategory_filter)

    if author_filter:
        where_clause += " AND author = ?"
        params.append(author_filter)

    if status_filter:
        where_clause += " AND status = ?"
        params.append(status_filter)

    if year_filter:
        try:
            where_clause += " AND publication_year = ?"
            params.append(int(year_filter))
        except ValueError:
            pass

    order_clause = " ORDER BY id DESC"
    if sort_by == "oldest":
        order_clause = " ORDER BY id ASC"
    elif sort_by == "popular":
        order_clause = " ORDER BY popularity_score DESC, id DESC"
    elif sort_by == "featured":
        order_clause = " ORDER BY is_featured DESC, popularity_score DESC, id DESC"
    elif sort_by == "title_asc":
        order_clause = " ORDER BY title ASC"
    elif sort_by == "title_desc":
        order_clause = " ORDER BY title DESC"
    elif sort_by == "author_asc":
        order_clause = " ORDER BY author ASC"
    elif sort_by == "category_asc":
        order_clause = " ORDER BY category ASC"
    elif sort_by == "year_desc":
        order_clause = " ORDER BY COALESCE(publication_year, 0) DESC"
    elif sort_by == "year_asc":
        order_clause = " ORDER BY COALESCE(publication_year, 9999) ASC"

    filtered_count = conn.execute(f"SELECT COUNT(*) FROM books{where_clause}", params).fetchone()[0]
    total_pages = max(1, (filtered_count + per_page - 1) // per_page)
    page = min(page, total_pages)
    offset = (page - 1) * per_page

    books = conn.execute(
        f"SELECT * FROM books{where_clause}{order_clause} LIMIT ? OFFSET ?",
        params + [per_page, offset]
    ).fetchall()

    categories = conn.execute("SELECT DISTINCT category FROM books ORDER BY category").fetchall()
    subcategories = conn.execute(
        "SELECT DISTINCT subcategory FROM books WHERE subcategory IS NOT NULL AND subcategory != '' ORDER BY subcategory"
    ).fetchall()
    authors = conn.execute("SELECT DISTINCT author FROM books ORDER BY author ASC").fetchall()
    years = conn.execute(
        "SELECT DISTINCT publication_year FROM books WHERE publication_year IS NOT NULL ORDER BY publication_year DESC"
    ).fetchall()
    favorite_ids = get_user_favorite_ids(conn)

    total_books = conn.execute("SELECT COUNT(*) FROM books").fetchone()[0]
    available_books = conn.execute("SELECT COUNT(*) FROM books WHERE status = 'Available'").fetchone()[0]
    borrowed_books = conn.execute("SELECT COUNT(*) FROM books WHERE status = 'Borrowed'").fetchone()[0]
    categories_count = conn.execute("SELECT COUNT(DISTINCT category) FROM books").fetchone()[0]

    conn.close()

    stats = {
        "total": total_books,
        "available": available_books,
        "borrowed": borrowed_books,
        "categories": categories_count
    }

    return render_template(
        "index.html",
        books=books,
        categories=[c["category"] for c in categories],
        subcategories=[s["subcategory"] for s in subcategories],
        authors=[a["author"] for a in authors],
        years=[y["publication_year"] for y in years],
        category_meta=CATEGORY_META,
        favorite_ids=favorite_ids,
        stats=stats,
        search_query=search_query,
        selected_category=category_filter,
        selected_subcategory=subcategory_filter,
        selected_author=author_filter,
        selected_status=status_filter,
        selected_year=year_filter,
        selected_sort=sort_by,
        view_mode=view_mode,
        page=page,
        total_pages=total_pages,
        filtered_count=filtered_count,
        active_page="books"
    )


@app.route("/api/isbn/<isbn>")
@login_required
def api_fetch_isbn(isbn):
    clean_isbn = isbn.strip().replace("-", "").replace(" ", "")
    try:
        url = f"https://openlibrary.org/api/books?bibkeys=ISBN:{clean_isbn}&format=json&jscmd=data"
        req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0'})
        with urllib.request.urlopen(req, timeout=5) as response:
            data = json.loads(response.read().decode())
            key = f"ISBN:{clean_isbn}"
            if key in data:
                info = data[key]
                title = info.get("title", "")
                authors = ", ".join([a.get("name", "") for a in info.get("authors", [])])
                cover = info.get("cover", {}).get("medium", "") or info.get("cover", {}).get("large", "")
                subjects = info.get("subjects", [])
                category = subjects[0].get("name") if subjects else "General"
                publish_date = info.get("publish_date", "")
                return jsonify({
                    "success": True,
                    "title": title,
                    "author": authors,
                    "category": category,
                    "cover_url": cover,
                    "publish_date": publish_date
                })
    except Exception:
        pass
    return jsonify({"success": False, "message": "ISBN details not found"}), 404


def handle_pdf_upload(req, default_url=None):
    pdf_url = req.form.get("pdf_url", "").strip()
    if "pdf_file" in req.files:
        file = req.files["pdf_file"]
        if file and file.filename != "":
            filename = secure_filename(file.filename)
            if filename.lower().endswith(".pdf"):
                unique_name = f"{uuid.uuid4().hex[:8]}_{filename}"
                os.makedirs(app.config["UPLOAD_FOLDER"], exist_ok=True)
                save_path = os.path.join(app.config["UPLOAD_FOLDER"], unique_name)
                file.save(save_path)
                return f"/static/uploads/pdfs/{unique_name}"
    return pdf_url if pdf_url else default_url


def handle_cover_upload(req, default_url=None):
    """Save uploaded book cover image into static/uploads/books/ or return provided cover_url."""
    cover_url = req.form.get("cover_url", "").strip()
    if "cover_file" in req.files:
        file = req.files["cover_file"]
        if file and file.filename != "":
            filename = secure_filename(file.filename)
            ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
            if ext in ALLOWED_IMAGE_EXTENSIONS:
                unique_name = f"{uuid.uuid4().hex[:8]}_{filename}"
                os.makedirs(app.config["COVER_UPLOAD_FOLDER"], exist_ok=True)
                save_path = os.path.join(app.config["COVER_UPLOAD_FOLDER"], unique_name)
                file.save(save_path)
                return f"/static/uploads/books/{unique_name}"
    return cover_url if cover_url else default_url


@app.route("/add", methods=["POST"])
@admin_required
def add_book():
    title = request.form.get("title", "").strip()
    author = request.form.get("author", "").strip()
    category = request.form.get("category", "").strip()
    subcategory = request.form.get("subcategory", "").strip()
    publisher = request.form.get("publisher", "").strip()
    description = request.form.get("description", "").strip()
    summary = request.form.get("summary", "").strip()
    status = request.form.get("status", "Available").strip()
    isbn = request.form.get("isbn", "").strip()
    cover_url = handle_cover_upload(request)
    is_featured = 1 if request.form.get("is_featured") else 0
    pdf_url = handle_pdf_upload(request)

    pub_year = None
    raw_year = request.form.get("publication_year", "").strip()
    if raw_year:
        try:
            pub_year = int(raw_year)
        except ValueError:
            pub_year = None

    try:
        total_copies = max(1, int(request.form.get("total_copies", 1)))
    except (ValueError, TypeError):
        total_copies = 1

    available_copies = total_copies if status == "Available" else 0
    computed_status = "Available" if available_copies > 0 else "Borrowed"

    if title and author and category:
        conn = get_db_connection()
        duplicate = conn.execute(
            "SELECT id FROM books WHERE (LOWER(TRIM(title)) = LOWER(?) AND LOWER(TRIM(author)) = LOWER(?)) OR (? != '' AND isbn = ?)",
            (title, author, isbn, isbn)
        ).fetchone()
        if duplicate:
            conn.close()
            flash(f'"{title}" by {author} (or matching ISBN) already exists in the catalog (duplicate prevented).', "warning")
            return redirect(url_for("books_catalog"))

        conn.execute(
            """
            INSERT INTO books (
                title, author, category, subcategory, publisher, description, summary, publication_year,
                status, isbn, cover_url, total_copies, available_copies, pdf_url, is_featured, popularity_score
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                title, author, category, subcategory or None, publisher or None,
                description or None, summary or None, pub_year,
                computed_status, isbn if isbn else None, cover_url if cover_url else None,
                total_copies, available_copies, pdf_url, is_featured, 85 if is_featured else 70
            )
        )
        sync_category_and_author(conn, category, author)
        log_activity("BOOK_ADD", f'Added "{title}" ({total_copies} copies)', conn=conn)
        conn.commit()
        conn.close()
        flash(f'Book "{title}" ({total_copies} copies) added successfully!', "success")
    else:
        flash("Please fill in all required fields.", "danger")

    return redirect(url_for("books_catalog"))


@app.route("/books/import", methods=["POST"])
@admin_required
def import_books_csv():
    """Bulk import books from a CSV file (duplicate-safe)."""
    csv_file = request.files.get("csv_file")
    if not csv_file or not csv_file.filename:
        flash("Please select a CSV file to import.", "danger")
        return redirect(url_for("books_catalog"))

    if not csv_file.filename.lower().endswith(".csv"):
        flash("Only .csv files are supported for bulk import.", "danger")
        return redirect(url_for("books_catalog"))

    try:
        content = csv_file.read().decode("utf-8-sig")
        reader = csv.DictReader(io.StringIO(content))
        if not reader.fieldnames:
            flash("CSV file appears empty.", "danger")
            return redirect(url_for("books_catalog"))

        norm_fieldnames = [f.strip().lower() for f in reader.fieldnames]
        if not {"title", "author", "category"}.issubset(set(norm_fieldnames)):
            flash("CSV must include at least 'title', 'author', and 'category' columns.", "danger")
            return redirect(url_for("books_catalog"))

        conn = get_db_connection()
        imported_count = 0
        skipped_count = 0
        for raw_row in reader:
            row = {k.strip().lower(): (v.strip() if v else "") for k, v in raw_row.items() if k}
            title = row.get("title", "")
            author = row.get("author", "")
            category = row.get("category", "")
            subcategory = row.get("subcategory", "") or None
            description = row.get("description", "") or None
            isbn = row.get("isbn", "") or None
            cover_url = row.get("cover_url", "") or None
            pdf_url = row.get("pdf_url", "") or None
            try:
                pub_year = int(row.get("publication_year", "")) if row.get("publication_year") else None
            except ValueError:
                pub_year = None
            try:
                total_copies = max(1, int(row.get("total_copies", 1) or 1))
            except ValueError:
                total_copies = 1

            if title and author and category:
                exists = conn.execute(
                    "SELECT id FROM books WHERE LOWER(TRIM(title)) = LOWER(?) AND LOWER(TRIM(author)) = LOWER(?)",
                    (title, author)
                ).fetchone()
                if exists:
                    skipped_count += 1
                    continue
                conn.execute(
                    """
                    INSERT INTO books (title, author, category, subcategory, description, publication_year, status, isbn, cover_url, total_copies, available_copies, pdf_url)
                    VALUES (?, ?, ?, ?, ?, ?, 'Available', ?, ?, ?, ?, ?)
                    """,
                    (title, author, category, subcategory, description, pub_year, isbn, cover_url, total_copies, total_copies, pdf_url)
                )
                imported_count += 1
            else:
                skipped_count += 1

        log_activity("BOOK_BULK_IMPORT", f"Imported {imported_count} books ({skipped_count} skipped)", conn=conn)
        conn.commit()
        conn.close()
        flash(f"Bulk import complete: {imported_count} books added ({skipped_count} skipped).", "success")
    except Exception as exc:
        flash(f"Failed to parse CSV file: {exc}", "danger")

    return redirect(url_for("books_catalog"))


@app.route("/edit/<int:id>", methods=["GET", "POST"])
@admin_required
def edit_book(id):
    conn = get_db_connection()
    book = conn.execute("SELECT * FROM books WHERE id = ?", (id,)).fetchone()

    if not book:
        conn.close()
        flash("Book not found!", "danger")
        return redirect(url_for("books_catalog"))

    if request.method == "POST":
        title = request.form.get("title", "").strip()
        author = request.form.get("author", "").strip()
        category = request.form.get("category", "").strip()
        subcategory = request.form.get("subcategory", "").strip()
        publisher = request.form.get("publisher", "").strip()
        description = request.form.get("description", "").strip()
        summary = request.form.get("summary", "").strip()
        status = request.form.get("status", "Available").strip()
        isbn = request.form.get("isbn", "").strip()
        cover_url = handle_cover_upload(request, book["cover_url"])
        is_featured = 1 if request.form.get("is_featured") else 0
        pdf_url = handle_pdf_upload(request, book["pdf_url"])

        pub_year = None
        raw_year = request.form.get("publication_year", "").strip()
        if raw_year:
            try:
                pub_year = int(raw_year)
            except ValueError:
                pub_year = book["publication_year"]

        try:
            total_copies = max(1, int(request.form.get("total_copies", book["total_copies"] or 1)))
        except (ValueError, TypeError):
            total_copies = book["total_copies"] or 1

        active_issued = conn.execute(
            "SELECT COUNT(*) FROM borrow_records WHERE book_id = ? AND status = 'Issued'",
            (id,)
        ).fetchone()[0]

        if "available_copies" in request.form and request.form.get("available_copies", "").strip() != "":
            try:
                req_avail = int(request.form.get("available_copies"))
                new_avail = max(0, min(total_copies - active_issued, req_avail))
            except (ValueError, TypeError):
                new_avail = max(0, total_copies - active_issued)
        else:
            curr_avail = book["available_copies"] if book["available_copies"] is not None else 1
            diff = total_copies - (book["total_copies"] or 1)
            new_avail = max(0, min(total_copies - active_issued, curr_avail + diff))

        computed_status = "Borrowed" if new_avail == 0 else ("Borrowed" if status == "Borrowed" and active_issued >= total_copies else "Available")

        if title and author and category:
            conn.execute(
                """
                UPDATE books
                SET title = ?, author = ?, category = ?, subcategory = ?, publisher = ?,
                    description = ?, summary = ?, publication_year = ?,
                    status = ?, isbn = ?, cover_url = ?, total_copies = ?, available_copies = ?, pdf_url = ?, is_featured = ?
                WHERE id = ?
                """,
                (
                    title, author, category, subcategory or None, publisher or None,
                    description or None, summary or None, pub_year,
                    computed_status, isbn if isbn else None, cover_url if cover_url else None,
                    total_copies, new_avail, pdf_url, is_featured, id
                )
            )
            sync_category_and_author(conn, category, author)
            log_activity("BOOK_EDIT", f'Updated "{title}" (Total: {total_copies}, Avail: {new_avail})', conn=conn)
            conn.commit()
            conn.close()
            flash(f'Book "{title}" updated successfully!', "success")
            return redirect(url_for("books_catalog"))
        else:
            flash("All fields are required.", "danger")

    conn.close()
    return render_template("edit.html", book=book, category_meta=CATEGORY_META)


@app.route("/reader/<int:book_id>")
@login_required
def e_book_reader(book_id):
    conn = get_db_connection()
    book = conn.execute("SELECT * FROM books WHERE id = ?", (book_id,)).fetchone()
    conn.close()

    if not book or not book["pdf_url"]:
        flash("E-Book PDF not available for this title.", "warning")
        return redirect(url_for("books_catalog"))

    return render_template("reader.html", book=book)


@app.route("/toggle/<int:id>")
@admin_required
def toggle_status(id):
    conn = get_db_connection()
    book = conn.execute("SELECT * FROM books WHERE id = ?", (id,)).fetchone()

    if book:
        tot = book["total_copies"] or 1
        avail = book["available_copies"] if book["available_copies"] is not None else (1 if book["status"] == "Available" else 0)

        if avail > 0:
            new_avail = avail - 1
        else:
            new_avail = min(tot, avail + 1)

        new_status = "Available" if new_avail > 0 else "Borrowed"
        conn.execute("UPDATE books SET status = ?, available_copies = ? WHERE id = ?", (new_status, new_avail, id))
        log_activity("BOOK_TOGGLE", f'"{book["title"]}" copies: {new_avail}/{tot} ({new_status})', conn=conn)
        conn.commit()
        flash(f'Status for "{book["title"]}" updated ({new_avail}/{tot} available).', "info")

    conn.close()
    return redirect(url_for("books_catalog"))


@app.route("/delete/<int:id>")
@admin_required
def delete_book(id):
    conn = get_db_connection()
    book = conn.execute("SELECT * FROM books WHERE id = ?", (id,)).fetchone()

    if book:
        active_loans = conn.execute(
            "SELECT COUNT(*) FROM borrow_records WHERE book_id = ? AND status = 'Issued'",
            (id,)
        ).fetchone()[0]
        if active_loans > 0:
            conn.close()
            flash(f'Cannot delete "{book["title"]}" because {active_loans} copy/copies are currently issued.', "danger")
            return redirect(url_for("books_catalog"))

        conn.execute("DELETE FROM purchase_records WHERE book_id = ?", (id,))
        conn.execute("DELETE FROM favorites WHERE book_id = ?", (id,))
        conn.execute("DELETE FROM reviews WHERE book_id = ?", (id,))
        conn.execute("DELETE FROM reservations WHERE book_id = ?", (id,))
        conn.execute("DELETE FROM borrow_records WHERE book_id = ?", (id,))
        conn.execute("DELETE FROM books WHERE id = ?", (id,))
        log_activity("BOOK_DELETE", f'Deleted book "{book["title"]}" (ID #{id})', conn=conn)
        conn.commit()
        flash(f'Book "{book["title"]}" deleted successfully!', "warning")

    conn.close()
    return redirect(url_for("books_catalog"))


@app.route("/admin")
@admin_required
def admin_dashboard():
    """Dedicated Admin Dashboard for Purchased Books, Inventory, Categories, Authors, and Borrow Logs."""
    conn = get_db_connection()

    total_books = conn.execute("SELECT COUNT(*) FROM books").fetchone()[0]
    available_books = conn.execute("SELECT COUNT(*) FROM books WHERE status = 'Available'").fetchone()[0]
    borrowed_books = conn.execute("SELECT COUNT(*) FROM books WHERE status = 'Borrowed'").fetchone()[0]
    total_copies_sum = conn.execute("SELECT COALESCE(SUM(COALESCE(total_copies, 1)), 0) FROM books").fetchone()[0]
    avail_copies_sum = conn.execute("SELECT COALESCE(SUM(COALESCE(available_copies, 1)), 0) FROM books").fetchone()[0]
    total_categories = conn.execute("SELECT COUNT(DISTINCT category) FROM books").fetchone()[0]
    total_authors = conn.execute("SELECT COUNT(DISTINCT author) FROM books").fetchone()[0]
    active_loans_count = conn.execute("SELECT COUNT(*) FROM borrow_records WHERE status = 'Issued'").fetchone()[0]
    returned_loans_count = conn.execute("SELECT COUNT(*) FROM borrow_records WHERE status = 'Returned'").fetchone()[0]
    total_purchase_spend = conn.execute("SELECT COALESCE(SUM(copies_purchased * purchase_price), 0) FROM purchase_records").fetchone()[0] or 0.0

    books = conn.execute("SELECT * FROM books ORDER BY id DESC LIMIT 30").fetchall()
    categories = conn.execute(
        """
        SELECT c.*, COUNT(b.id) as book_count
        FROM categories c
        LEFT JOIN books b ON b.category = c.name
        GROUP BY c.id
        ORDER BY c.id ASC
        """
    ).fetchall()
    authors = conn.execute(
        """
        SELECT a.id, a.name, COUNT(b.id) as book_count
        FROM authors a
        LEFT JOIN books b ON b.author = a.name
        GROUP BY a.id
        ORDER BY a.name ASC
        """
    ).fetchall()
    purchases = conn.execute(
        """
        SELECT p.*, b.title as book_title, b.author as book_author, b.isbn as book_isbn
        FROM purchase_records p
        JOIN books b ON p.book_id = b.id
        ORDER BY p.id DESC LIMIT 25
        """
    ).fetchall()
    borrow_logs = conn.execute(
        """
        SELECT r.*, b.title as book_title, m.name as member_name
        FROM borrow_records r
        JOIN books b ON r.book_id = b.id
        JOIN members m ON r.member_id = m.id
        ORDER BY r.id DESC LIMIT 25
        """
    ).fetchall()

    conn.close()

    stats = {
        "total_books": total_books,
        "available_books": available_books,
        "borrowed_books": borrowed_books,
        "total_copies": total_copies_sum,
        "avail_copies": avail_copies_sum,
        "borrowed_copies": max(0, total_copies_sum - avail_copies_sum),
        "categories": total_categories,
        "authors": total_authors,
        "active_loans": active_loans_count,
        "returned_loans": returned_loans_count,
        "purchase_spend": total_purchase_spend
    }

    return render_template(
        "admin_dashboard.html",
        stats=stats,
        books=books,
        categories=categories,
        authors=authors,
        purchases=purchases,
        borrow_logs=borrow_logs,
        category_meta=CATEGORY_META,
        today_date=date.today().isoformat(),
        active_page="admin"
    )


@app.route("/admin/purchase", methods=["POST"])
@admin_required
def admin_add_purchased_book():
    """Record newly purchased library books with cover upload, pricing, supplier, and duplicate ISBN protection."""
    title = request.form.get("title", "").strip()
    author = request.form.get("author", "").strip()
    category = request.form.get("category", "").strip()
    subcategory = request.form.get("subcategory", "").strip()
    publisher = request.form.get("publisher", "").strip()
    description = request.form.get("description", "").strip()
    summary = request.form.get("summary", "").strip()
    isbn = request.form.get("isbn", "").strip()
    supplier_name = request.form.get("supplier_name", "").strip()
    purchase_date = request.form.get("purchase_date", "").strip() or date.today().isoformat()
    notes = request.form.get("notes", "").strip()
    is_featured = 1 if request.form.get("is_featured") else 0
    add_copies_if_exists = bool(request.form.get("add_copies_if_exists"))

    cover_url = handle_cover_upload(request)
    pdf_url = handle_pdf_upload(request)

    pub_year = None
    raw_year = request.form.get("publication_year", "").strip()
    if raw_year:
        try:
            pub_year = int(raw_year)
        except ValueError:
            pub_year = None

    try:
        copies_purchased = max(1, int(request.form.get("copies_purchased", 1)))
    except (ValueError, TypeError):
        copies_purchased = 1

    try:
        purchase_price = max(0.0, float(request.form.get("purchase_price", 0) or 0))
    except (ValueError, TypeError):
        purchase_price = 0.0

    if not (title and author and category):
        flash("Title, Author, and Category are required to record a purchased book.", "danger")
        return redirect(url_for("admin_dashboard"))

    conn = get_db_connection()
    existing = None
    if isbn:
        existing = conn.execute("SELECT * FROM books WHERE isbn = ?", (isbn,)).fetchone()
    if not existing:
        existing = conn.execute(
            "SELECT * FROM books WHERE LOWER(TRIM(title)) = LOWER(?) AND LOWER(TRIM(author)) = LOWER(?)",
            (title, author)
        ).fetchone()

    if existing:
        if not add_copies_if_exists:
            conn.close()
            flash(
                f'Duplicate ISBN/title detected for "{existing["title"]}". Enable "Add copies if book already exists" to increase its stock.',
                "warning"
            )
            return redirect(url_for("admin_dashboard"))

        new_total = (existing["total_copies"] or 0) + copies_purchased
        new_avail = (existing["available_copies"] if existing["available_copies"] is not None else 0) + copies_purchased
        conn.execute(
            """
            UPDATE books
            SET total_copies = ?, available_copies = ?, status = 'Available',
                cover_url = COALESCE(NULLIF(?, ''), cover_url),
                publisher = COALESCE(NULLIF(?, ''), publisher),
                description = COALESCE(NULLIF(?, ''), description),
                summary = COALESCE(NULLIF(?, ''), summary)
            WHERE id = ?
            """,
            (new_total, new_avail, cover_url or "", publisher, description, summary, existing["id"])
        )
        book_id = existing["id"]
        action_msg = f'Added {copies_purchased} purchased copies to existing "{existing["title"]}" (Total: {new_total}).'
    else:
        cursor = conn.cursor()
        cursor.execute(
            """
            INSERT INTO books (
                title, author, category, subcategory, publisher, description, summary, publication_year,
                status, isbn, cover_url, total_copies, available_copies, pdf_url, is_featured, popularity_score
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'Available', ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                title, author, category, subcategory or None, publisher or None,
                description or None, summary or None, pub_year,
                isbn or None, cover_url or None, copies_purchased, copies_purchased,
                pdf_url, is_featured, 85 if is_featured else 75
            )
        )
        book_id = cursor.lastrowid
        action_msg = f'Purchased & added "{title}" ({copies_purchased} copies) to catalog!'

    conn.execute(
        """
        INSERT INTO purchase_records (book_id, copies_purchased, purchase_price, purchase_date, supplier_name, notes, added_by)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (book_id, copies_purchased, purchase_price, purchase_date, supplier_name or None, notes or None, session.get("username"))
    )
    sync_category_and_author(conn, category, author)
    log_activity("BOOK_PURCHASE", f'Recorded purchase of {copies_purchased}x "{title}" @ ₹{purchase_price:.2f}', conn=conn)
    conn.commit()
    conn.close()

    flash(action_msg, "success")
    return redirect(url_for("admin_dashboard"))


@app.route("/admin/categories/add", methods=["POST"])
@admin_required
def admin_add_category():
    """Create a new book category in SQLite."""
    name = request.form.get("name", "").strip()
    icon = request.form.get("icon", "📚").strip() or "📚"
    description = request.form.get("description", "").strip()
    if not name:
        flash("Category name is required.", "danger")
        return redirect(url_for("admin_dashboard"))

    slug = _slugify(name)
    conn = get_db_connection()
    try:
        conn.execute(
            "INSERT INTO categories (name, slug, icon, description) VALUES (?, ?, ?, ?)",
            (name, slug, icon, description or f"Explore curated titles in {name}.")
        )
        log_activity("CATEGORY_ADD", f'Added category "{name}"', conn=conn)
        conn.commit()
        flash(f'Category "{name}" added successfully!', "success")
    except sqlite3.IntegrityError:
        flash(f'Category "{name}" already exists.', "warning")
    finally:
        conn.close()
    return redirect(url_for("admin_dashboard"))


@app.route("/admin/authors/rename", methods=["POST"])
@admin_required
def admin_rename_author():
    """Rename/consolidate an author name across authors and books tables."""
    author_id = request.form.get("author_id")
    new_name = request.form.get("new_name", "").strip()
    if not author_id or not new_name:
        flash("Author ID and new name are required.", "danger")
        return redirect(url_for("admin_dashboard"))

    conn = get_db_connection()
    author_row = conn.execute("SELECT * FROM authors WHERE id = ?", (author_id,)).fetchone()
    if author_row:
        old_name = author_row["name"]
        try:
            conn.execute("UPDATE authors SET name = ? WHERE id = ?", (new_name, author_id))
            conn.execute("UPDATE books SET author = ? WHERE author = ?", (new_name, old_name))
            log_activity("AUTHOR_RENAME", f'Renamed author "{old_name}" -> "{new_name}"', conn=conn)
            conn.commit()
            flash(f'Author updated from "{old_name}" to "{new_name}".', "success")
        except sqlite3.IntegrityError:
            # Merge into existing target author name
            conn.execute("UPDATE books SET author = ? WHERE author = ?", (new_name, old_name))
            conn.execute("DELETE FROM authors WHERE id = ?", (author_id,))
            conn.commit()
            flash(f'Merged author "{old_name}" into "{new_name}".', "info")
    conn.close()
    return redirect(url_for("admin_dashboard"))


@app.route("/export/csv")
@login_required
def export_csv():
    search_query = request.args.get("q", "").strip()
    category_filter = request.args.get("category", "").strip()
    status_filter = request.args.get("status", "").strip()

    conn = get_db_connection()
    query = "SELECT id, title, author, category, isbn, total_copies, available_copies, status, created_at FROM books WHERE 1=1"
    params = []

    if search_query:
        query += " AND (title LIKE ? OR author LIKE ? OR category LIKE ? OR isbn LIKE ?)"
        wildcard = f"%{search_query}%"
        params.extend([wildcard, wildcard, wildcard, wildcard])

    if category_filter:
        query += " AND category = ?"
        params.append(category_filter)

    if status_filter:
        query += " AND status = ?"
        params.append(status_filter)

    query += " ORDER BY id DESC"

    books = conn.execute(query, params).fetchall()
    conn.close()

    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(["ID", "Title", "Author", "Category", "ISBN", "Total Copies", "Available Copies", "Status", "Date Added"])

    for book in books:
        writer.writerow([
            book["id"],
            book["title"],
            book["author"],
            book["category"],
            book["isbn"] or "",
            book["total_copies"] or 1,
            book["available_copies"] if book["available_copies"] is not None else 1,
            book["status"],
            book["created_at"]
        ])

    output.seek(0)
    return Response(
        output.getvalue(),
        mimetype="text/csv",
        headers={"Content-Disposition": "attachment; filename=library_books.csv"}
    )


@app.route("/members")
@admin_required
def members_page():
    search_query = request.args.get("q", "").strip()
    conn = get_db_connection()
    query = "SELECT * FROM members WHERE 1=1"
    params = []
    if search_query:
        query += " AND (name LIKE ? OR email LIKE ? OR phone LIKE ? OR member_type LIKE ?)"
        wildcard = f"%{search_query}%"
        params.extend([wildcard, wildcard, wildcard, wildcard])
    query += " ORDER BY id DESC"
    members = conn.execute(query, params).fetchall()

    total_members = conn.execute("SELECT COUNT(*) FROM members").fetchone()[0]
    students_count = conn.execute("SELECT COUNT(*) FROM members WHERE member_type = 'Student'").fetchone()[0]
    faculty_count = conn.execute("SELECT COUNT(*) FROM members WHERE member_type = 'Faculty'").fetchone()[0]
    conn.close()

    return render_template(
        "members.html",
        members=members,
        search_query=search_query,
        stats={"total": total_members, "students": students_count, "faculty": faculty_count}
    )


@app.route("/members/add", methods=["POST"])
@admin_required
def add_member():
    name = request.form.get("name", "").strip()
    email = request.form.get("email", "").strip().lower()
    phone = request.form.get("phone", "").strip()
    member_type = request.form.get("member_type", "Student").strip()

    if name:
        conn = get_db_connection()
        try:
            conn.execute(
                "INSERT INTO members (name, email, phone, member_type) VALUES (?, ?, ?, ?)",
                (name, email if email else None, phone, member_type)
            )
            log_activity("MEMBER_ADD", f'Registered member "{name}" ({member_type})', conn=conn)
            conn.commit()
            flash(f'Member "{name}" registered successfully!', "success")
        except sqlite3.IntegrityError:
            flash("Email already registered for another member.", "danger")
        finally:
            conn.close()
    else:
        flash("Member name is required.", "danger")

    return redirect(url_for("members_page"))


@app.route("/members/edit/<int:id>", methods=["POST"])
@admin_required
def edit_member(id):
    name = request.form.get("name", "").strip()
    email = request.form.get("email", "").strip().lower()
    phone = request.form.get("phone", "").strip()
    member_type = request.form.get("member_type", "Student").strip()

    if name:
        conn = get_db_connection()
        try:
            conn.execute(
                "UPDATE members SET name=?, email=?, phone=?, member_type=? WHERE id=?",
                (name, email if email else None, phone, member_type, id)
            )
            log_activity("MEMBER_EDIT", f'Updated member #{id} "{name}"', conn=conn)
            conn.commit()
            flash("Member record updated successfully!", "success")
        except sqlite3.IntegrityError:
            flash("Email already in use by another member.", "danger")
        finally:
            conn.close()

    return redirect(url_for("members_page"))


@app.route("/members/delete/<int:id>")
@admin_required
def delete_member(id):
    conn = get_db_connection()
    member = conn.execute("SELECT * FROM members WHERE id = ?", (id,)).fetchone()
    if member:
        active_loans = conn.execute(
            "SELECT COUNT(*) FROM borrow_records WHERE member_id = ? AND status = 'Issued'",
            (id,)
        ).fetchone()[0]
        if active_loans > 0:
            conn.close()
            flash(f'Cannot delete "{member["name"]}" because they have {active_loans} active borrowed book(s).', "danger")
            return redirect(url_for("members_page"))

        conn.execute("DELETE FROM reservations WHERE member_id = ?", (id,))
        conn.execute("DELETE FROM borrow_records WHERE member_id = ?", (id,))
        conn.execute("DELETE FROM members WHERE id = ?", (id,))
        log_activity("MEMBER_DELETE", f'Deleted member "{member["name"]}" (ID #{id})', conn=conn)
        conn.commit()
        flash(f'Member "{member["name"]}" deleted.', "warning")
    conn.close()
    return redirect(url_for("members_page"))


@app.route("/borrow")
@admin_required
def borrow_page():
    search_query = request.args.get("q", "").strip()
    conn = get_db_connection()

    query = """
        SELECT r.id, r.book_id, r.member_id, r.issue_date, r.due_date, r.return_date,
               r.fine_amount, COALESCE(r.fine_status, 'None') as fine_status,
               COALESCE(r.renew_count, 0) as renew_count, r.status,
               b.title as book_title, b.author as book_author,
               m.name as member_name, m.email as member_email
        FROM borrow_records r
        JOIN books b ON r.book_id = b.id
        JOIN members m ON r.member_id = m.id
        WHERE 1=1
    """
    params = []
    if search_query:
        query += " AND (b.title LIKE ? OR m.name LIKE ? OR r.status LIKE ?)"
        wildcard = f"%{search_query}%"
        params.extend([wildcard, wildcard, wildcard])
    query += " ORDER BY r.id DESC"

    records = conn.execute(query, params).fetchall()

    today_str = date.today().isoformat()
    enriched_records = []
    for r in records:
        r_dict = dict(r)
        if r_dict["status"] == "Issued" and r_dict["due_date"] < today_str:
            due_dt = datetime.strptime(r_dict["due_date"], "%Y-%m-%d").date()
            overdue_days = (date.today() - due_dt).days
            r_dict["calculated_fine"] = max(0.0, overdue_days * DAILY_FINE_RATE)
            r_dict["overdue_days"] = overdue_days
        else:
            r_dict["calculated_fine"] = r_dict["fine_amount"] or 0.0
            r_dict["overdue_days"] = 0
        enriched_records.append(r_dict)

    available_books = conn.execute(
        """
        SELECT id, title, author,
               COALESCE(total_copies, 1) as total_copies,
               COALESCE(available_copies, CASE WHEN status = 'Available' THEN 1 ELSE 0 END) as available_copies
        FROM books
        WHERE COALESCE(available_copies, CASE WHEN status = 'Available' THEN 1 ELSE 0 END) > 0
        ORDER BY title ASC
        """
    ).fetchall()
    members = conn.execute("SELECT id, name, member_type FROM members ORDER BY name").fetchall()

    issued_count = conn.execute("SELECT COUNT(*) FROM borrow_records WHERE status = 'Issued'").fetchone()[0]
    paid_fines = conn.execute(
        "SELECT COALESCE(SUM(fine_amount), 0) FROM borrow_records WHERE fine_status = 'Paid'"
    ).fetchone()[0] or 0.0
    unpaid_fines = conn.execute(
        "SELECT COALESCE(SUM(fine_amount), 0) FROM borrow_records WHERE fine_amount > 0 AND COALESCE(fine_status, 'Unpaid') = 'Unpaid'"
    ).fetchone()[0] or 0.0
    overdue_count = conn.execute(
        "SELECT COUNT(*) FROM borrow_records WHERE status = 'Issued' AND due_date < ?",
        (today_str,)
    ).fetchone()[0]

    conn.close()

    return render_template(
        "borrow.html",
        records=enriched_records,
        available_books=available_books,
        members=members,
        search_query=search_query,
        stats={
            "issued": issued_count,
            "total_fines": paid_fines,
            "unpaid_fines": unpaid_fines,
            "overdue": overdue_count
        },
        max_renewals=MAX_RENEWALS,
        today_date=today_str,
        default_due_date=(date.today() + timedelta(days=14)).isoformat()
    )


def _perform_issue(conn, book, member, due_date):
    """Shared helper to validate borrowing limits and decrement multi-copy stock."""
    avail = book["available_copies"] if book["available_copies"] is not None else (1 if book["status"] == "Available" else 0)
    if avail <= 0:
        return False, f'No available copies left for "{book["title"]}".'

    # Prevent duplicate active borrow of the exact same title by the same member
    duplicate = conn.execute(
        "SELECT id FROM borrow_records WHERE book_id = ? AND member_id = ? AND status = 'Issued'",
        (book["id"], member["id"])
    ).fetchone()
    if duplicate:
        return False, f'{member["name"]} already has an active loan for "{book["title"]}".'

    # Enforce per-role borrowing limit
    limit = BORROW_LIMITS.get(member["member_type"], 3)
    active_count = conn.execute(
        "SELECT COUNT(*) FROM borrow_records WHERE member_id = ? AND status = 'Issued'",
        (member["id"],)
    ).fetchone()[0]
    if active_count >= limit:
        return False, f'{member["name"]} has reached the borrowing limit ({limit} books for {member["member_type"]}).'

    new_avail = avail - 1
    new_status = "Available" if new_avail > 0 else "Borrowed"

    conn.execute(
        """
        INSERT INTO borrow_records (book_id, member_id, issue_date, due_date, status, fine_status, renew_count)
        VALUES (?, ?, date('now'), ?, 'Issued', 'None', 0)
        """,
        (book["id"], member["id"], due_date)
    )
    conn.execute(
        "UPDATE books SET available_copies = ?, status = ? WHERE id = ?",
        (new_avail, new_status, book["id"])
    )
    # Mark any matching Pending/Ready reservation for this member & book as Fulfilled
    conn.execute(
        """
        UPDATE reservations SET status = 'Fulfilled'
        WHERE book_id = ? AND member_id = ? AND status IN ('Pending', 'Ready')
        """,
        (book["id"], member["id"])
    )
    log_activity("BOOK_ISSUE", f'Issued "{book["title"]}" to {member["name"]} (Remaining copies: {new_avail})', conn=conn)
    return True, f'Book "{book["title"]}" issued to {member["name"]} ({new_avail} copy/copies remaining).'


@app.route("/borrow/issue", methods=["POST"])
@admin_required
def issue_book():
    book_id = request.form.get("book_id")
    member_id = request.form.get("member_id")
    due_date = request.form.get("due_date")

    if not due_date:
        due_date = (date.today() + timedelta(days=14)).isoformat()

    if book_id and member_id:
        conn = get_db_connection()
        book = conn.execute("SELECT * FROM books WHERE id = ?", (book_id,)).fetchone()
        member = conn.execute("SELECT * FROM members WHERE id = ?", (member_id,)).fetchone()

        if book and member:
            ok, msg = _perform_issue(conn, book, member, due_date)
            if ok:
                conn.commit()
                flash(msg, "success")
            else:
                flash(msg, "danger")
        else:
            flash("Invalid book or member selection.", "danger")
        conn.close()
    else:
        flash("Please select both a book and a member.", "danger")

    return redirect(url_for("borrow_page"))


def _perform_return(conn, record):
    """Shared helper to return an issued loan, compute fine, restore copy count, and promote reservation."""
    due_dt = datetime.strptime(record["due_date"], "%Y-%m-%d").date()
    today_dt = date.today()
    fine = 0.0
    if today_dt > due_dt:
        overdue_days = (today_dt - due_dt).days
        fine = overdue_days * DAILY_FINE_RATE

    fine_status = "Unpaid" if fine > 0 else "None"
    conn.execute(
        """
        UPDATE borrow_records
        SET status = 'Returned', return_date = date('now'), fine_amount = ?, fine_status = ?
        WHERE id = ?
        """,
        (fine, fine_status, record["id"])
    )

    alert_msg = None
    book = conn.execute("SELECT * FROM books WHERE id = ?", (record["book_id"],)).fetchone()
    if book:
        tot = book["total_copies"] or 1
        curr_avail = book["available_copies"] if book["available_copies"] is not None else 0
        new_avail = min(tot, curr_avail + 1)
        new_status = "Available" if new_avail > 0 else "Borrowed"
        conn.execute(
            "UPDATE books SET available_copies = ?, status = ? WHERE id = ?",
            (new_avail, new_status, book["id"])
        )

        next_res = conn.execute(
            """
            SELECT res.id, m.name as member_name
            FROM reservations res
            JOIN members m ON res.member_id = m.id
            WHERE res.book_id = ? AND res.status = 'Pending'
            ORDER BY res.id ASC LIMIT 1
            """,
            (book["id"],)
        ).fetchone()
        if next_res:
            conn.execute("UPDATE reservations SET status = 'Ready' WHERE id = ?", (next_res["id"],))
            alert_msg = f'Reservation Alert: "{book["title"]}" is now Ready for pickup by {next_res["member_name"]}!'

    log_activity("BOOK_RETURN", f'Returned loan #{record["id"]} (Fine: ₹{fine:.2f})', conn=conn)
    return fine, alert_msg


@app.route("/borrow/return/<int:id>")
@admin_required
def return_book(id):
    conn = get_db_connection()
    record = conn.execute("SELECT * FROM borrow_records WHERE id = ?", (id,)).fetchone()

    if record and record["status"] == "Issued":
        fine, alert_msg = _perform_return(conn, record)
        conn.commit()
        if alert_msg:
            flash(alert_msg, "info")
        if fine > 0:
            flash(f"Book returned! Late fine calculated: ₹{fine:.2f} (Unpaid)", "warning")
        else:
            flash("Book returned on time! No fine incurred.", "success")
    else:
        flash("Record not found or already returned.", "danger")

    conn.close()
    return redirect(url_for("borrow_page"))


@app.route("/borrow/renew/<int:id>", methods=["POST"])
@login_required
def renew_book(id):
    """Extend loan due date by 7 days (up to MAX_RENEWALS) if not overdue and not reserved."""
    conn = get_db_connection()
    record = conn.execute(
        """
        SELECT br.*, m.email as member_email, b.title as book_title
        FROM borrow_records br
        JOIN members m ON br.member_id = m.id
        JOIN books b ON br.book_id = b.id
        WHERE br.id = ?
        """,
        (id,)
    ).fetchone()

    redirect_target = url_for("borrow_page") if is_staff() else url_for("profile_page")

    if not record or record["status"] != "Issued":
        conn.close()
        flash("Active borrow record not found.", "danger")
        return redirect(redirect_target)

    if not is_staff() and record["member_email"] != session.get("email"):
        conn.close()
        flash("Access denied for this loan record.", "danger")
        return redirect(url_for("home_page"))

    renew_count = record["renew_count"] or 0
    if renew_count >= MAX_RENEWALS:
        conn.close()
        flash(f"Maximum renewal limit ({MAX_RENEWALS}) reached for this loan.", "warning")
        return redirect(redirect_target)

    today_str = date.today().isoformat()
    if record["due_date"] < today_str:
        conn.close()
        flash("Overdue books cannot be renewed. Please return the book first.", "danger")
        return redirect(redirect_target)

    pending_res = conn.execute(
        "SELECT id FROM reservations WHERE book_id = ? AND status = 'Pending'",
        (record["book_id"],)
    ).fetchone()
    if pending_res:
        conn.close()
        flash("Cannot renew: another patron has an active hold on this book.", "warning")
        return redirect(redirect_target)

    new_due = (datetime.strptime(record["due_date"], "%Y-%m-%d").date() + timedelta(days=7)).isoformat()
    conn.execute(
        "UPDATE borrow_records SET due_date = ?, renew_count = ? WHERE id = ?",
        (new_due, renew_count + 1, id)
    )
    log_activity("BOOK_RENEW", f'Renewed "{record["book_title"]}" (Loan #{id}) until {new_due}', conn=conn)
    conn.commit()
    conn.close()
    flash(f'Loan renewed! New due date for "{record["book_title"]}": {new_due}.', "success")
    return redirect(redirect_target)


@app.route("/borrow/fine/<int:id>", methods=["POST"])
@admin_required
def settle_fine(id):
    """Mark an overdue fine as Paid or Waived."""
    action = request.form.get("fine_action", "pay")
    conn = get_db_connection()
    record = conn.execute("SELECT * FROM borrow_records WHERE id = ?", (id,)).fetchone()
    if record and (record["fine_amount"] or 0) > 0:
        new_status = "Waived" if action == "waive" else "Paid"
        conn.execute("UPDATE borrow_records SET fine_status = ? WHERE id = ?", (new_status, id))
        log_activity("FINE_SETTLED", f'Loan #{id} fine ₹{record["fine_amount"]:.2f} marked as {new_status}', conn=conn)
        conn.commit()
        flash(f'Fine of ₹{record["fine_amount"]:.2f} marked as {new_status}.', "success")
    else:
        flash("No payable fine found for this record.", "warning")
    conn.close()
    return redirect(url_for("borrow_page"))


@app.route("/analytics")
@admin_required
def analytics_page():
    conn = get_db_connection()

    # Category statistics
    cat_rows = conn.execute("SELECT category, COUNT(*) as count FROM books GROUP BY category ORDER BY count DESC").fetchall()
    categories = [r["category"] for r in cat_rows]
    category_counts = [r["count"] for r in cat_rows]

    # Status distribution
    total_avail = conn.execute("SELECT COUNT(*) FROM books WHERE status = 'Available'").fetchone()[0]
    total_borrowed = conn.execute("SELECT COUNT(*) FROM books WHERE status = 'Borrowed'").fetchone()[0]

    # Member type distribution
    mem_rows = conn.execute("SELECT member_type, COUNT(*) as count FROM members GROUP BY member_type").fetchall()
    member_types = [r["member_type"] for r in mem_rows]
    member_counts = [r["count"] for r in mem_rows]

    conn.close()

    return render_template(
        "analytics.html",
        categories_json=json.dumps(categories),
        cat_counts_json=json.dumps(category_counts),
        status_json=json.dumps({"Available": total_avail, "Borrowed": total_borrowed}),
        members_json=json.dumps({"labels": member_types, "data": member_counts})
    )


@app.route("/borrow/receipt/<int:id>")
@login_required
def borrow_receipt(id):
    conn = get_db_connection()
    record = conn.execute("""
        SELECT r.id, r.book_id, r.member_id, r.issue_date, r.due_date, r.return_date, r.fine_amount,
               COALESCE(r.fine_status, 'None') as fine_status, r.status,
               b.title as book_title, b.author as book_author, b.category as book_category, b.isbn,
               m.name as member_name, m.email as member_email, m.phone as member_phone, m.member_type
        FROM borrow_records r
        JOIN books b ON r.book_id = b.id
        JOIN members m ON r.member_id = m.id
        WHERE r.id = ?
    """, (id,)).fetchone()
    conn.close()

    if not record:
        flash("Borrow record not found.", "danger")
        return redirect(url_for("home_page"))

    if not is_staff() and record["member_email"] != session.get("email"):
        flash("Access denied: You can only view your own loan receipts.", "danger")
        return redirect(url_for("home_page"))

    return render_template("receipt.html", record=record)


def _get_or_create_member_for_user(conn):
    """Resolve or auto-create a member record matching the logged-in user."""
    email = session.get("email")
    member = conn.execute("SELECT * FROM members WHERE email = ?", (email,)).fetchone()
    if not member and email:
        role = session.get("role", "Student")
        member_type = role if role in ["Student", "Faculty", "Staff"] else "Student"
        cursor = conn.cursor()
        cursor.execute(
            "INSERT INTO members (name, email, member_type) VALUES (?, ?, ?)",
            (session.get("full_name") or session.get("username"), email, member_type)
        )
        conn.commit()
        member = conn.execute("SELECT * FROM members WHERE id = ?", (cursor.lastrowid,)).fetchone()
    return member


@app.route("/reservations")
@login_required
def reservations_page():
    conn = get_db_connection()
    if is_staff():
        reservations = conn.execute("""
            SELECT res.id, res.book_id, res.member_id, res.request_date, res.status,
                   b.title as book_title, b.author as book_author, b.status as book_status,
                   COALESCE(b.available_copies, 1) as available_copies,
                   m.name as member_name, m.email as member_email
            FROM reservations res
            JOIN books b ON res.book_id = b.id
            JOIN members m ON res.member_id = m.id
            ORDER BY res.id DESC
        """).fetchall()
        members = conn.execute("SELECT id, name FROM members ORDER BY name").fetchall()
    else:
        current_member = _get_or_create_member_for_user(conn)
        member_id = current_member["id"] if current_member else -1
        reservations = conn.execute("""
            SELECT res.id, res.book_id, res.member_id, res.request_date, res.status,
                   b.title as book_title, b.author as book_author, b.status as book_status,
                   COALESCE(b.available_copies, 1) as available_copies,
                   m.name as member_name, m.email as member_email
            FROM reservations res
            JOIN books b ON res.book_id = b.id
            JOIN members m ON res.member_id = m.id
            WHERE res.member_id = ?
            ORDER BY res.id DESC
        """, (member_id,)).fetchall()
        members = [current_member] if current_member else []

    borrowed_books = conn.execute(
        "SELECT id, title, author FROM books WHERE status = 'Borrowed' OR COALESCE(available_copies, 1) = 0"
    ).fetchall()
    conn.close()

    return render_template(
        "reservations.html",
        reservations=reservations,
        borrowed_books=borrowed_books,
        members=members
    )


@app.route("/reservations/create", methods=["POST"])
@login_required
def create_reservation():
    book_id = request.form.get("book_id")
    member_id = request.form.get("member_id")

    conn = get_db_connection()
    if not is_staff():
        member_row = _get_or_create_member_for_user(conn)
        member_id = str(member_row["id"]) if member_row else None

    if book_id and member_id:
        existing = conn.execute(
            "SELECT id FROM reservations WHERE book_id = ? AND member_id = ? AND status IN ('Pending', 'Ready')",
            (book_id, member_id)
        ).fetchone()
        if existing:
            flash("An active reservation already exists for this book and member.", "warning")
        else:
            conn.execute(
                "INSERT INTO reservations (book_id, member_id, status) VALUES (?, ?, 'Pending')",
                (book_id, member_id)
            )
            log_activity("RESERVATION_CREATE", f"Book #{book_id} reserved for Member #{member_id}", conn=conn)
            conn.commit()
            flash("Reservation request placed successfully!", "success")
    else:
        flash("Please select both a book and a member.", "danger")

    conn.close()
    return redirect(url_for("reservations_page"))


@app.route("/reservations/cancel/<int:id>")
@login_required
def cancel_reservation(id):
    conn = get_db_connection()
    res = conn.execute(
        """
        SELECT res.*, m.email as member_email
        FROM reservations res
        JOIN members m ON res.member_id = m.id
        WHERE res.id = ?
        """,
        (id,)
    ).fetchone()

    if not res:
        conn.close()
        flash("Reservation not found.", "danger")
        return redirect(url_for("reservations_page"))

    if not is_staff() and res["member_email"] != session.get("email"):
        conn.close()
        flash("Access denied: You can only cancel your own reservations.", "danger")
        return redirect(url_for("reservations_page"))

    conn.execute("UPDATE reservations SET status = 'Cancelled' WHERE id = ?", (id,))
    log_activity("RESERVATION_CANCEL", f"Cancelled reservation #{id}", conn=conn)
    conn.commit()
    conn.close()
    flash("Reservation request cancelled.", "warning")
    return redirect(url_for("reservations_page"))


@app.route("/reservations/issue/<int:id>", methods=["POST"])
@admin_required
def fulfill_reservation(id):
    """Convert a Ready/Pending reservation directly into a book loan."""
    conn = get_db_connection()
    res = conn.execute("SELECT * FROM reservations WHERE id = ?", (id,)).fetchone()
    if not res or res["status"] not in ("Pending", "Ready"):
        conn.close()
        flash("Reservation is not active.", "warning")
        return redirect(url_for("reservations_page"))

    book = conn.execute("SELECT * FROM books WHERE id = ?", (res["book_id"],)).fetchone()
    member = conn.execute("SELECT * FROM members WHERE id = ?", (res["member_id"],)).fetchone()
    if not book or not member:
        conn.close()
        flash("Book or member not found.", "danger")
        return redirect(url_for("reservations_page"))

    due_date = (date.today() + timedelta(days=14)).isoformat()
    ok, msg = _perform_issue(conn, book, member, due_date)
    if ok:
        conn.commit()
        flash(msg, "success")
    else:
        flash(msg, "danger")
    conn.close()
    return redirect(url_for("reservations_page"))


@app.route("/reviews/<int:book_id>", methods=["GET", "POST"])
@login_required
def book_reviews(book_id):
    conn = get_db_connection()
    book = conn.execute("SELECT * FROM books WHERE id = ?", (book_id,)).fetchone()

    if not book:
        conn.close()
        flash("Book not found!", "danger")
        return redirect(url_for("books_catalog"))

    if request.method == "POST":
        reviewer_name = request.form.get("reviewer_name", "").strip()
        rating = request.form.get("rating", 5)
        comment = request.form.get("comment", "").strip()

        try:
            rating_val = max(1, min(5, int(rating)))
        except (ValueError, TypeError):
            rating_val = 5

        if reviewer_name:
            conn.execute(
                "INSERT INTO reviews (book_id, reviewer_name, rating, comment) VALUES (?, ?, ?, ?)",
                (book_id, reviewer_name, rating_val, comment)
            )
            conn.commit()
            flash("Thank you for your book review & rating!", "success")
        else:
            flash("Reviewer name is required.", "danger")

    reviews = conn.execute("SELECT * FROM reviews WHERE book_id = ? ORDER BY id DESC", (book_id,)).fetchall()
    avg_rating_row = conn.execute("SELECT AVG(rating) as avg_rating, COUNT(*) as count FROM reviews WHERE book_id = ?", (book_id,)).fetchone()
    conn.close()

    avg_rating = round(avg_rating_row["avg_rating"], 1) if avg_rating_row["avg_rating"] else None
    review_count = avg_rating_row["count"]

    return render_template(
        "reviews.html",
        book=book,
        reviews=reviews,
        avg_rating=avg_rating,
        review_count=review_count
    )


@app.route("/login", methods=["GET", "POST"])
def login_page():
    if "user_id" in session:
        return redirect(url_for("home_page"))

    if request.method == "POST":
        identifier = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        remember = request.form.get("remember")
        next_url = request.form.get("next") or request.args.get("next")

        conn = get_db_connection()
        user = conn.execute(
            "SELECT * FROM users WHERE username = ? OR email = ?",
            (identifier, identifier)
        ).fetchone()

        if user and check_password_hash(user["password_hash"], password):
            session["user_id"] = user["id"]
            session["username"] = user["username"]
            session["email"] = user["email"]
            session["full_name"] = user["full_name"] or user["username"]
            session["role"] = user["role"]
            if remember:
                session.permanent = True

            log_activity("LOGIN", f'User "{user["username"]}" signed in', username=user["username"], conn=conn)
            conn.commit()
            conn.close()

            flash(f"Welcome back, {session['full_name']}! You have logged in successfully.", "success")
            if next_url and next_url.startswith("/") and not next_url.startswith("//"):
                return redirect(next_url)
            return redirect(url_for("home_page"))
        else:
            log_activity("LOGIN_FAILED", f'Failed sign-in attempt for "{identifier}"', username=identifier or "Guest", conn=conn)
            conn.commit()
            conn.close()
            flash("Invalid username/email or password. Please try again.", "danger")
            return render_template("login.html", prefill_user=identifier)

    return render_template("login.html")


@app.route("/register", methods=["GET", "POST"])
def register_page():
    if "user_id" in session:
        return redirect(url_for("home_page"))

    if request.method == "POST":
        full_name = request.form.get("full_name", "").strip()
        username = request.form.get("username", "").strip()
        email = request.form.get("email", "").strip().lower()
        requested_role = request.form.get("role", "Student").strip()
        # Security: prevent privilege escalation on public self-registration
        role = requested_role if requested_role in ("Student", "Faculty") else "Student"
        password = request.form.get("password", "")
        confirm_password = request.form.get("confirm_password", "")

        prefill_data = {
            "full_name": full_name,
            "username": username,
            "email": email,
            "role": role
        }

        if not full_name or not username or not email or not password:
            flash("All fields are required.", "danger")
            return render_template("register.html", prefill_data=prefill_data)

        if password != confirm_password:
            flash("Passwords do not match.", "danger")
            return render_template("register.html", prefill_data=prefill_data)

        if len(password) < 6:
            flash("Password must be at least 6 characters long.", "danger")
            return render_template("register.html", prefill_data=prefill_data)

        conn = get_db_connection()
        existing_user = conn.execute(
            "SELECT id FROM users WHERE username = ? OR email = ?",
            (username, email)
        ).fetchone()

        if existing_user:
            conn.close()
            flash("Username or Email already registered. Please sign in or use different details.", "danger")
            return render_template("register.html", prefill_data=prefill_data)

        pw_hash = generate_password_hash(password)
        cursor = conn.cursor()
        cursor.execute(
            "INSERT INTO users (username, email, password_hash, full_name, role) VALUES (?, ?, ?, ?, ?)",
            (username, email, pw_hash, full_name, role)
        )
        new_user_id = cursor.lastrowid

        # Also register in members table
        member_exists = conn.execute("SELECT id FROM members WHERE email = ?", (email,)).fetchone()
        if not member_exists:
            conn.execute(
                "INSERT INTO members (name, email, member_type) VALUES (?, ?, ?)",
                (full_name, email, role)
            )

        log_activity("REGISTER", f'New {role} account registered: "{username}"', username=username, conn=conn)
        conn.commit()
        conn.close()

        # Log in automatically upon registration
        session["user_id"] = new_user_id
        session["username"] = username
        session["email"] = email
        session["full_name"] = full_name
        session["role"] = role

        flash(f"Account created successfully! Welcome to LibManager, {full_name}.", "success")
        return redirect(url_for("home_page"))

    return render_template("register.html")


@app.route("/logout")
def logout():
    if "username" in session:
        log_activity("LOGOUT", f'User "{session["username"]}" logged out')
    session.clear()
    flash("You have been logged out successfully.", "info")
    return redirect(url_for("login_page"))


@app.route("/profile", methods=["GET", "POST"])
@login_required
def profile_page():
    conn = get_db_connection()
    user = conn.execute("SELECT * FROM users WHERE id = ?", (session["user_id"],)).fetchone()

    if not user:
        conn.close()
        session.clear()
        flash("User session expired. Please log in again.", "warning")
        return redirect(url_for("login_page"))

    if request.method == "POST":
        action = request.form.get("action")

        if action == "update_info":
            new_name = request.form.get("full_name", "").strip()
            new_email = request.form.get("email", "").strip().lower()
            old_email = user["email"]

            if new_name and new_email:
                try:
                    conn.execute(
                        "UPDATE users SET full_name = ?, email = ? WHERE id = ?",
                        (new_name, new_email, session["user_id"])
                    )
                    conn.execute(
                        "UPDATE members SET name = ?, email = ? WHERE email = ?",
                        (new_name, new_email, old_email)
                    )
                    log_activity("PROFILE_UPDATE", f'Updated profile info for "{user["username"]}"', conn=conn)
                    conn.commit()
                    session["full_name"] = new_name
                    session["email"] = new_email
                    flash("Profile information updated successfully!", "success")
                except sqlite3.IntegrityError:
                    flash("Email address is already in use by another account.", "danger")
            else:
                flash("Full name and email are required.", "danger")

        elif action == "change_password":
            current_pw = request.form.get("current_password", "")
            new_pw = request.form.get("new_password", "")
            confirm_new_pw = request.form.get("confirm_new_password", "")

            if not check_password_hash(user["password_hash"], current_pw):
                flash("Current password is incorrect.", "danger")
            elif new_pw != confirm_new_pw:
                flash("New passwords do not match.", "danger")
            elif len(new_pw) < 6:
                flash("New password must be at least 6 characters.", "danger")
            else:
                new_hash = generate_password_hash(new_pw)
                conn.execute(
                    "UPDATE users SET password_hash = ? WHERE id = ?",
                    (new_hash, session["user_id"])
                )
                log_activity("PASSWORD_CHANGE", f'Password changed for "{user["username"]}"', conn=conn)
                conn.commit()
                flash("Password changed successfully!", "success")

        user = conn.execute("SELECT * FROM users WHERE id = ?", (session["user_id"],)).fetchone()

    # Find borrowing records & reservations for this user
    borrows = []
    member_row = conn.execute("SELECT id FROM members WHERE email = ?", (user["email"],)).fetchone()
    if member_row:
        borrows = conn.execute("""
            SELECT br.*, b.title as book_title, COALESCE(br.renew_count, 0) as renew_count
            FROM borrow_records br
            JOIN books b ON br.book_id = b.id
            WHERE br.member_id = ?
            ORDER BY br.id DESC
        """, (member_row["id"],)).fetchall()

    conn.close()

    return render_template(
        "profile.html",
        user=user,
        borrows=borrows,
        max_renewals=MAX_RENEWALS,
        today_date=date.today().isoformat(),
        active_page="profile"
    )


@app.route("/audit-logs")
@admin_required
def audit_logs_page():
    """Administrative activity & security audit log viewer."""
    action_filter = request.args.get("action", "").strip()
    search_query = request.args.get("q", "").strip()
    conn = get_db_connection()

    sql = "SELECT * FROM audit_logs WHERE 1=1"
    params = []
    if action_filter:
        sql += " AND action = ?"
        params.append(action_filter)
    if search_query:
        sql += " AND (username LIKE ? OR details LIKE ? OR action LIKE ?)"
        pattern = f"%{search_query}%"
        params.extend([pattern, pattern, pattern])
    sql += " ORDER BY id DESC LIMIT 200"

    logs = conn.execute(sql, params).fetchall()
    actions = conn.execute("SELECT DISTINCT action FROM audit_logs ORDER BY action ASC").fetchall()
    conn.close()

    return render_template(
        "audit_logs.html",
        logs=logs,
        actions=[a["action"] for a in actions],
        selected_action=action_filter,
        search_query=search_query,
        active_page="audit_logs"
    )


@app.route("/admin/backup")
@admin_required
def admin_backup_db():
    """Download a consistent SQLite backup of the library database."""
    if not os.path.exists(DATABASE):
        flash("Database file not found.", "danger")
        return redirect(url_for("audit_logs_page"))

    log_activity("DB_BACKUP", "Downloaded database backup")
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    return send_file(
        os.path.abspath(DATABASE),
        as_attachment=True,
        download_name=f"library_backup_{timestamp}.db"
    )


@app.route("/help")
@login_required
def help_page():
    return render_template("help.html", active_page="help")


@app.route("/about")
@login_required
def about_page():
    return render_template("about.html", active_page="about")


# ==========================================================
# RESTful JSON API Endpoints
# ==========================================================

@app.route("/api/v1/stats", methods=["GET"])
def api_stats():
    """Returns library summary statistics in JSON format."""
    conn = get_db_connection()
    total_books = conn.execute("SELECT COUNT(*) FROM books").fetchone()[0]
    available_books = conn.execute("SELECT COUNT(*) FROM books WHERE status = 'Available'").fetchone()[0]
    borrowed_books = conn.execute("SELECT COUNT(*) FROM books WHERE status = 'Borrowed'").fetchone()[0]
    total_members = conn.execute("SELECT COUNT(*) FROM members").fetchone()[0]
    pending_reservations = conn.execute("SELECT COUNT(*) FROM reservations WHERE status = 'Pending'").fetchone()[0]
    total_ebooks = conn.execute("SELECT COUNT(*) FROM books WHERE pdf_url IS NOT NULL AND pdf_url != ''").fetchone()[0]
    conn.close()

    return jsonify({
        "status": "success",
        "data": {
            "total_books": total_books,
            "available_books": available_books,
            "borrowed_books": borrowed_books,
            "total_members": total_members,
            "pending_reservations": pending_reservations,
            "total_ebooks": total_ebooks
        }
    })


@app.route("/api/v1/books", methods=["GET"])
def api_books_list():
    """Returns filtered books list in JSON format."""
    query = request.args.get("q", "").strip()
    category = request.args.get("category", "").strip()
    status = request.args.get("status", "").strip()
    limit = request.args.get("limit", 50, type=int)

    sql = "SELECT * FROM books WHERE 1=1"
    params = []

    if query:
        sql += " AND (title LIKE ? OR author LIKE ? OR isbn LIKE ?)"
        pattern = f"%{query}%"
        params.extend([pattern, pattern, pattern])

    if category:
        sql += " AND category = ?"
        params.append(category)

    if status:
        sql += " AND status = ?"
        params.append(status)

    sql += " ORDER BY id DESC LIMIT ?"
    params.append(min(limit, 200))

    conn = get_db_connection()
    rows = conn.execute(sql, params).fetchall()
    conn.close()

    books_list = [dict(row) for row in rows]
    return jsonify({
        "status": "success",
        "count": len(books_list),
        "data": books_list
    })


@app.route("/api/v1/books/<int:book_id>", methods=["GET"])
def api_book_detail(book_id):
    """Returns a specific book record with review summary in JSON format."""
    conn = get_db_connection()
    book = conn.execute("SELECT * FROM books WHERE id = ?", (book_id,)).fetchone()
    if not book:
        conn.close()
        return jsonify({"status": "error", "message": "Book not found"}), 404

    reviews = conn.execute("SELECT * FROM reviews WHERE book_id = ? ORDER BY id DESC", (book_id,)).fetchall()
    avg_rating_row = conn.execute("SELECT AVG(rating) as avg_rating, COUNT(*) as count FROM reviews WHERE book_id = ?", (book_id,)).fetchone()
    conn.close()

    book_dict = dict(book)
    book_dict["reviews"] = [dict(r) for r in reviews]
    book_dict["avg_rating"] = round(avg_rating_row["avg_rating"], 1) if avg_rating_row["avg_rating"] else None
    book_dict["review_count"] = avg_rating_row["count"]

    return jsonify({
        "status": "success",
        "data": book_dict
    })


@app.route("/api/v1/members", methods=["GET"])
@admin_required
def api_members_list():
    """Returns library members in JSON format (Staff only)."""
    search = request.args.get("q", "").strip()
    conn = get_db_connection()
    if search:
        pattern = f"%{search}%"
        members = conn.execute(
            "SELECT * FROM members WHERE name LIKE ? OR email LIKE ? ORDER BY name ASC",
            (pattern, pattern)
        ).fetchall()
    else:
        members = conn.execute("SELECT * FROM members ORDER BY name ASC").fetchall()
    conn.close()

    return jsonify({
        "status": "success",
        "count": len(members),
        "data": [dict(m) for m in members]
    })


if __name__ == "__main__":
    init_db()
    app.run(debug=True)

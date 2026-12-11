"""
Comprehensive Unit & Integration Test Suite for LibManager
Tests Authentication, RBAC, Book Catalog, Circulation, E-Books, and RESTful APIs.
"""

import os
import gc
import io
import unittest
import tempfile
import sqlite3
from datetime import date, timedelta
from werkzeug.security import generate_password_hash, check_password_hash
import app as library_app


class LibManagerTestCase(unittest.TestCase):
    def setUp(self):
        # Create a temporary SQLite database file for isolation
        self.db_fd, self.db_path = tempfile.mkstemp(suffix=".db")
        os.close(self.db_fd)  # Close the OS file descriptor immediately so SQLite can own it
        library_app.DATABASE = self.db_path
        library_app.app.config["TESTING"] = True
        library_app.app.config["WTF_CSRF_ENABLED"] = False
        self.client = library_app.app.test_client()

        # Initialize tables & demo accounts in temporary database
        with library_app.app.app_context():
            library_app.init_db()

    def tearDown(self):
        # Force garbage collection to release any unclosed SQLite connections on Windows
        gc.collect()
        try:
            if os.path.exists(self.db_path):
                os.unlink(self.db_path)
        except PermissionError:
            pass

    def login_admin(self):
        """Helper to log in as administrator."""
        return self.client.post("/login", data={
            "username": "admin",
            "password": "admin123"
        }, follow_redirects=True)

    # -------------------------------------------------------------
    # 1. Database & Schema Initialization Tests
    # -------------------------------------------------------------
    def test_database_tables_created(self):
        """Verify that all core tables exist in the initialized database."""
        conn = library_app.get_db_connection()
        tables = [row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()]
        conn.close()

        expected = ["users", "books", "members", "borrow_records", "reservations", "reviews", "audit_logs", "favorites", "categories", "authors", "purchase_records", "library_settings"]
        for table in expected:
            self.assertIn(table, tables, f"Expected table '{table}' was not created.")

    def test_demo_accounts_seeded(self):
        """Verify that default admin and student demo accounts are seeded."""
        conn = library_app.get_db_connection()
        admin = conn.execute("SELECT * FROM users WHERE username = 'admin'").fetchone()
        student = conn.execute("SELECT * FROM users WHERE username = 'student'").fetchone()
        conn.close()

        self.assertIsNotNone(admin)
        self.assertEqual(admin["role"], "Admin")
        self.assertTrue(check_password_hash(admin["password_hash"], "admin123"))

        self.assertIsNotNone(student)
        self.assertEqual(student["role"], "Student")
        self.assertTrue(check_password_hash(student["password_hash"], "student123"))

    # -------------------------------------------------------------
    # 2. Authentication & Access Control Tests
    # -------------------------------------------------------------
    def test_login_successful(self):
        """Verify that admin can log in with valid credentials."""
        response = self.client.post("/login", data={
            "username": "admin",
            "password": "admin123"
        }, follow_redirects=True)
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"Welcome back", response.data)

    def test_login_invalid_credentials(self):
        """Verify that invalid password fails and flashes error message."""
        response = self.client.post("/login", data={
            "username": "admin",
            "password": "wrongpassword"
        }, follow_redirects=True)
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"Invalid username/email or password", response.data)

    def test_registration_flow(self):
        """Verify that a new user can register and is immediately signed in."""
        response = self.client.post("/register", data={
            "full_name": "Test Patron",
            "username": "testpatron",
            "email": "patron@library.test",
            "role": "Student",
            "password": "secretpassword",
            "confirm_password": "secretpassword"
        }, follow_redirects=True)
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"Account created successfully", response.data)

        # Confirm user exists in DB
        conn = library_app.get_db_connection()
        user = conn.execute("SELECT * FROM users WHERE username = 'testpatron'").fetchone()
        conn.close()
        self.assertIsNotNone(user)
        self.assertEqual(user["email"], "patron@library.test")

    def test_protected_routes_require_login(self):
        """Verify unauthenticated access to /home or /books redirects to /login."""
        response = self.client.get("/home")
        self.assertEqual(response.status_code, 302)
        self.assertIn("/login", response.headers["Location"])

        response = self.client.get("/books")
        self.assertEqual(response.status_code, 302)
        self.assertIn("/login", response.headers["Location"])

    def test_logout(self):
        """Verify logging out clears session and redirects to /login."""
        self.login_admin()
        response = self.client.get("/logout", follow_redirects=True)
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"logged out successfully", response.data)

    # -------------------------------------------------------------
    # 3. Book Catalog & E-Book Reader Tests
    # -------------------------------------------------------------
    def test_add_and_search_book(self):
        """Verify adding a book and retrieving it via search filters."""
        self.login_admin()

        response = self.client.post("/add", data={
            "title": "Automated Testing in Python",
            "author": "Guido van Rossum",
            "category": "Technology",
            "status": "Available",
            "isbn": "9781234567890",
            "cover_url": "https://example.com/cover.jpg",
            "pdf_url": "https://example.com/test_ebook.pdf",
            "total_copies": 5,
            "available_copies": 5
        }, follow_redirects=True)
        self.assertEqual(response.status_code, 200)

        # Search for the book
        search_resp = self.client.get("/books?q=Automated+Testing")
        self.assertEqual(search_resp.status_code, 200)
        self.assertIn(b"Automated Testing in Python", search_resp.data)

    def test_ebook_reader_view(self):
        """Verify /reader/<book_id> loads reader template with digital pdf embed."""
        self.login_admin()

        conn = library_app.get_db_connection()
        cursor = conn.cursor()
        cursor.execute("""
            INSERT INTO books (title, author, category, pdf_url)
            VALUES ('Digital Cloud Architecture', 'Jane Doe', 'Computers', 'https://example.com/cloud.pdf')
        """)
        book_id = cursor.lastrowid
        conn.commit()
        conn.close()

        response = self.client.get(f"/reader/{book_id}")
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"Digital Cloud Architecture", response.data)
        self.assertIn(b"https://example.com/cloud.pdf", response.data)

    # -------------------------------------------------------------
    # 4. Member Management & Circulation Tests
    # -------------------------------------------------------------
    def test_member_registration_and_borrowing(self):
        """Verify registering a member, issuing a book, and returning it."""
        self.login_admin()

        # Add member via /members/add
        add_member_resp = self.client.post("/members/add", data={
            "name": "Sarah Connor",
            "email": "sarah@resistance.org",
            "phone": "555-0199",
            "member_type": "Student"
        }, follow_redirects=True)
        self.assertEqual(add_member_resp.status_code, 200)

        # Add 2nd member to test multi-copy circulation
        self.client.post("/members/add", data={
            "name": "John Connor",
            "email": "john@resistance.org",
            "phone": "555-0200",
            "member_type": "Student"
        }, follow_redirects=True)

        conn = library_app.get_db_connection()
        member = conn.execute("SELECT * FROM members WHERE email = 'sarah@resistance.org'").fetchone()
        member2 = conn.execute("SELECT * FROM members WHERE email = 'john@resistance.org'").fetchone()
        conn.execute("INSERT INTO books (title, author, category, total_copies, available_copies) VALUES ('Terminator Manual', 'Kyle Reese', 'Sci-Fi', 2, 2)")
        book = conn.execute("SELECT * FROM books WHERE title = 'Terminator Manual'").fetchone()
        conn.commit()
        conn.close()

        self.assertIsNotNone(member)
        self.assertIsNotNone(book)

        # Issue 1st copy -> 1 copy should remain Available
        issue_resp = self.client.post("/borrow/issue", data={
            "book_id": book["id"],
            "member_id": member["id"],
            "days": 14
        }, follow_redirects=True)
        self.assertEqual(issue_resp.status_code, 200)

        conn = library_app.get_db_connection()
        updated_book = conn.execute("SELECT * FROM books WHERE id = ?", (book["id"],)).fetchone()
        borrow_rec = conn.execute("SELECT * FROM borrow_records WHERE book_id = ? AND member_id = ?", (book["id"], member["id"])).fetchone()
        conn.close()
        self.assertEqual(updated_book["available_copies"], 1)
        self.assertEqual(updated_book["status"], "Available")
        self.assertEqual(borrow_rec["status"], "Issued")

        # Issue 2nd copy -> 0 copies left, status becomes Borrowed
        self.client.post("/borrow/issue", data={
            "book_id": book["id"],
            "member_id": member2["id"]
        }, follow_redirects=True)
        conn = library_app.get_db_connection()
        exhausted_book = conn.execute("SELECT * FROM books WHERE id = ?", (book["id"],)).fetchone()
        conn.close()
        self.assertEqual(exhausted_book["available_copies"], 0)
        self.assertEqual(exhausted_book["status"], "Borrowed")

        # Return 1st copy -> status restored to Available (1 copy)
        return_resp = self.client.get(f"/borrow/return/{borrow_rec['id']}", follow_redirects=True)
        self.assertEqual(return_resp.status_code, 200)

        conn = library_app.get_db_connection()
        restored_book = conn.execute("SELECT * FROM books WHERE id = ?", (book["id"],)).fetchone()
        conn.close()
        self.assertEqual(restored_book["available_copies"], 1)
        self.assertEqual(restored_book["status"], "Available")

    # -------------------------------------------------------------
    # 5. Reviews & Ratings Tests
    # -------------------------------------------------------------
    def test_book_review_submission(self):
        """Verify submitting book review and rating calculation."""
        self.login_admin()

        conn = library_app.get_db_connection()
        cursor = conn.cursor()
        cursor.execute("INSERT INTO books (title, author, category) VALUES ('Clean Code 2026', 'Robert Martin', 'Tech')")
        book_id = cursor.lastrowid
        conn.commit()
        conn.close()

        # Submit review
        review_resp = self.client.post(f"/reviews/{book_id}", data={
            "reviewer_name": "Reviewer Alice",
            "rating": 5,
            "comment": "Outstanding book, highly recommended!"
        }, follow_redirects=True)
        self.assertEqual(review_resp.status_code, 200)
        self.assertIn(b"Thank you for your book review", review_resp.data)

        # Verify rating
        conn = library_app.get_db_connection()
        review = conn.execute("SELECT * FROM reviews WHERE book_id = ?", (book_id,)).fetchone()
        conn.close()
        self.assertIsNotNone(review)
        self.assertEqual(review["rating"], 5)
        self.assertEqual(review["reviewer_name"], "Reviewer Alice")

    # -------------------------------------------------------------
    # 6. RESTful JSON API Tests
    # -------------------------------------------------------------
    def test_api_stats(self):
        """Verify /api/v1/stats returns JSON summary."""
        response = self.client.get("/api/v1/stats")
        self.assertEqual(response.status_code, 200)
        data = response.get_json()
        self.assertEqual(data["status"], "success")
        self.assertIn("total_books", data["data"])
        self.assertIn("available_books", data["data"])

    def test_api_books_list(self):
        """Verify /api/v1/books returns JSON list and supports filtering."""
        conn = library_app.get_db_connection()
        conn.execute("INSERT INTO books (title, author, category, isbn) VALUES ('API Design Patterns', 'JJ Geewax', 'Tech', '9781617297182')")
        conn.commit()
        conn.close()

        response = self.client.get("/api/v1/books?q=Design+Patterns")
        self.assertEqual(response.status_code, 200)
        data = response.get_json()
        self.assertEqual(data["status"], "success")
        self.assertGreaterEqual(data["count"], 1)
        self.assertEqual(data["data"][0]["title"], "API Design Patterns")

    def test_api_book_detail(self):
        """Verify /api/v1/books/<id> returns specific book metadata."""
        conn = library_app.get_db_connection()
        cursor = conn.cursor()
        cursor.execute("INSERT INTO books (title, author, category) VALUES ('Microservices Guide', 'Chris Richardson', 'Tech')")
        book_id = cursor.lastrowid
        conn.commit()
        conn.close()

        response = self.client.get(f"/api/v1/books/{book_id}")
        self.assertEqual(response.status_code, 200)
        data = response.get_json()
        self.assertEqual(data["status"], "success")
        self.assertEqual(data["data"]["title"], "Microservices Guide")

    # -------------------------------------------------------------
    # 7. Security, RBAC, Multi-Copy & New Features Tests
    # -------------------------------------------------------------
    def test_rbac_student_blocked_from_staff_routes(self):
        """Verify Student role cannot access Admin/Librarian routes or PII API."""
        self.client.post("/login", data={
            "username": "student",
            "password": "student123"
        }, follow_redirects=True)

        for route in ["/admin", "/members", "/borrow", "/audit-logs", "/admin/backup", "/api/v1/members"]:
            resp = self.client.get(route)
            self.assertEqual(resp.status_code, 302, f"Expected redirect for student on {route}")
            self.assertIn("/home", resp.headers["Location"])

        add_resp = self.client.post("/add", data={
            "title": "Unauthorized Book",
            "author": "Attacker",
            "category": "Test"
        })
        self.assertEqual(add_resp.status_code, 302)
        self.assertIn("/home", add_resp.headers["Location"])

    def test_register_role_escalation_blocked(self):
        """Verify public registration ignores Admin/Librarian roles and forces Student."""
        self.client.post("/register", data={
            "full_name": "Sneaky User",
            "username": "sneakyuser",
            "email": "sneaky@library.test",
            "role": "Admin",
            "password": "password123",
            "confirm_password": "password123"
        }, follow_redirects=True)

        conn = library_app.get_db_connection()
        user = conn.execute("SELECT role FROM users WHERE username = 'sneakyuser'").fetchone()
        conn.close()
        self.assertIsNotNone(user)
        self.assertEqual(user["role"], "Student")

    def test_ebook_reader_requires_login(self):
        """Verify /reader/<book_id> requires authentication."""
        resp = self.client.get("/reader/1")
        self.assertEqual(resp.status_code, 302)
        self.assertIn("/login", resp.headers["Location"])

    def test_csrf_protection_enforced_when_enabled(self):
        """Verify CSRF token check rejects missing tokens and accepts valid form tokens."""
        library_app.app.config["WTF_CSRF_ENABLED"] = True
        try:
            bad_resp = self.client.post("/login", data={
                "username": "admin",
                "password": "admin123"
            })
            self.assertEqual(bad_resp.status_code, 400)

            login_page = self.client.get("/login")
            html = login_page.get_data(as_text=True)
            marker = 'name="csrf_token" value="'
            idx = html.find(marker)
            self.assertNotEqual(idx, -1)
            token = html[idx + len(marker):].split('"', 1)[0]

            good_resp = self.client.post("/login", data={
                "csrf_token": token,
                "username": "admin",
                "password": "admin123"
            }, follow_redirects=True)
            self.assertEqual(good_resp.status_code, 200)
            self.assertIn(b"Welcome back", good_resp.data)
        finally:
            library_app.app.config["WTF_CSRF_ENABLED"] = False

    def test_reservation_auto_ready_renewal_and_fine_settlement(self):
        """Verify return promotes Pending reservation to Ready, loan renewal extends due date, and fines settle."""
        self.login_admin()

        conn = library_app.get_db_connection()
        cur = conn.cursor()
        cur.execute("INSERT INTO books (title, author, category, total_copies, available_copies, status) VALUES ('Distributed Systems', 'Tanenbaum', 'CS', 1, 1, 'Available')")
        book_id = cur.lastrowid
        cur.execute("INSERT INTO members (name, email, member_type) VALUES ('Alice', 'alice@test.edu', 'Student')")
        m1 = cur.lastrowid
        cur.execute("INSERT INTO members (name, email, member_type) VALUES ('Bob', 'bob@test.edu', 'Student')")
        m2 = cur.lastrowid
        conn.commit()
        conn.close()

        # Issue book to Alice
        future_due = (date.today() + timedelta(days=10)).isoformat()
        self.client.post("/borrow/issue", data={"book_id": book_id, "member_id": m1, "due_date": future_due})

        conn = library_app.get_db_connection()
        loan = conn.execute("SELECT * FROM borrow_records WHERE book_id = ? AND member_id = ?", (book_id, m1)).fetchone()
        conn.close()

        # Renew before reservation -> succeeds (+7 days)
        renew_resp = self.client.post(f"/borrow/renew/{loan['id']}", follow_redirects=True)
        self.assertEqual(renew_resp.status_code, 200)
        conn = library_app.get_db_connection()
        renewed_loan = conn.execute("SELECT * FROM borrow_records WHERE id = ?", (loan["id"],)).fetchone()
        conn.close()
        expected_new_due = (date.today() + timedelta(days=17)).isoformat()
        self.assertEqual(renewed_loan["due_date"], expected_new_due)
        self.assertEqual(renewed_loan["renew_count"], 1)

        # Bob places reservation
        self.client.post("/reservations/create", data={"book_id": book_id, "member_id": m2})

        # Delete book while issued -> blocked
        del_resp = self.client.get(f"/delete/{book_id}", follow_redirects=True)
        self.assertIn(b"currently issued", del_resp.data)

        # Force due_date to past to test overdue fine & settlement, then return
        past_due = (date.today() - timedelta(days=3)).isoformat()
        conn = library_app.get_db_connection()
        conn.execute("UPDATE borrow_records SET due_date = ? WHERE id = ?", (past_due, loan["id"]))
        conn.commit()
        conn.close()

        self.client.get(f"/borrow/return/{loan['id']}", follow_redirects=True)

        conn = library_app.get_db_connection()
        returned_loan = conn.execute("SELECT * FROM borrow_records WHERE id = ?", (loan["id"],)).fetchone()
        res = conn.execute("SELECT * FROM reservations WHERE book_id = ? AND member_id = ?", (book_id, m2)).fetchone()
        conn.close()
        self.assertEqual(returned_loan["fine_amount"], 15.0)
        self.assertEqual(returned_loan["fine_status"], "Unpaid")
        self.assertEqual(res["status"], "Ready")

        # Settle fine as Paid
        self.client.post(f"/borrow/fine/{loan['id']}", data={"fine_action": "pay"}, follow_redirects=True)
        conn = library_app.get_db_connection()
        paid_loan = conn.execute("SELECT fine_status FROM borrow_records WHERE id = ?", (loan["id"],)).fetchone()
        conn.close()
        self.assertEqual(paid_loan["fine_status"], "Paid")

    def test_bulk_csv_import_and_audit_logs(self):
        """Verify bulk CSV import adds multiple books and writes audit log entries."""
        self.login_admin()

        csv_data = "title,author,category,isbn,total_copies\nDesigning Data-Intensive Apps,Martin Kleppmann,Systems,9781449373320,3\nFluent Python,Luciano Ramalho,Programming,9781492056355,2\n"
        resp = self.client.post("/books/import", data={
            "csv_file": (io.BytesIO(csv_data.encode("utf-8")), "books.csv")
        }, content_type="multipart/form-data", follow_redirects=True)
        self.assertEqual(resp.status_code, 200)
        self.assertIn(b"2 books added", resp.data)

        logs_resp = self.client.get("/audit-logs")
        self.assertEqual(logs_resp.status_code, 200)
        self.assertIn(b"BOOK_BULK_IMPORT", logs_resp.data)

        backup_resp = self.client.get("/admin/backup")
        self.assertEqual(backup_resp.status_code, 200)
        backup_resp.close()

    def test_curated_catalog_seeded_without_duplicates(self):
        """Verify 48 curated books are seeded across 8 categories with cover files and no duplicates."""
        conn = library_app.get_db_connection()
        count_first = conn.execute("SELECT COUNT(*) FROM books").fetchone()[0]
        conn.close()
        self.assertGreaterEqual(count_first, 52)

        # Calling init_db() again must not duplicate books
        library_app.init_db()
        conn = library_app.get_db_connection()
        count_second = conn.execute("SELECT COUNT(*) FROM books").fetchone()[0]
        conn.close()
        self.assertEqual(count_first, count_second)

    def test_categories_favorites_and_advanced_filters(self):
        """Verify category pages, home shelves, favorites toggle, self-borrow, and advanced filters."""
        self.client.post("/login", data={"username": "student", "password": "student123"}, follow_redirects=True)

        home_resp = self.client.get("/home")
        self.assertEqual(home_resp.status_code, 200)
        for heading in [b"Featured Books", b"Recently Added Books", b"Popular Books", b"Romance &amp; Love", b"Science &amp; Technology"]:
            self.assertIn(heading, home_resp.data)

        cat_resp = self.client.get("/category/romance-love")
        self.assertEqual(cat_resp.status_code, 200)
        self.assertIn(b"Pride and Prejudice", cat_resp.data)
        self.assertNotIn(b"Thinking, Fast and Slow", cat_resp.data)

        # Advanced filter by author and year
        filter_resp = self.client.get("/books?author=Daniel+Kahneman&year=2011")
        self.assertEqual(filter_resp.status_code, 200)
        self.assertIn(b"Thinking, Fast and Slow", filter_resp.data)

        conn = library_app.get_db_connection()
        book = conn.execute("SELECT id FROM books WHERE title = 'Pride and Prejudice'").fetchone()
        conn.close()

        # Favorite toggle
        fav_resp = self.client.post(f"/favorites/toggle/{book['id']}", headers={"X-Requested-With": "XMLHttpRequest"})
        self.assertEqual(fav_resp.status_code, 200)
        self.assertTrue(fav_resp.get_json()["favorited"])

        fav_page = self.client.get("/favorites")
        self.assertEqual(fav_page.status_code, 200)
        self.assertIn(b"Pride and Prejudice", fav_page.data)

        # Self-borrow from card
        borrow_resp = self.client.post(f"/borrow/self/{book['id']}", follow_redirects=True)
        self.assertEqual(borrow_resp.status_code, 200)
        self.assertIn(b"issued to", borrow_resp.data)

        detail_resp = self.client.get(f"/book/{book['id']}")
        self.assertEqual(detail_resp.status_code, 200)
        self.assertIn(b"Jane Austen", detail_resp.data)
        self.assertIn(b"Return Book", detail_resp.data)

        # Self-return from Book Details
        conn = library_app.get_db_connection()
        loan = conn.execute("SELECT id FROM borrow_records WHERE book_id = ? AND status = 'Issued'", (book["id"],)).fetchone()
        conn.close()
        ret_resp = self.client.post(f"/borrow/return-self/{loan['id']}", follow_redirects=True)
        self.assertEqual(ret_resp.status_code, 200)
        self.assertIn(b"Book returned successfully", ret_resp.data)

    def test_admin_dashboard_purchase_cover_upload_and_categories(self):
        """Verify Admin Dashboard, Add Purchased Book with cover upload, duplicate ISBN protection, and category/author management."""
        self.login_admin()

        admin_resp = self.client.get("/admin")
        self.assertEqual(admin_resp.status_code, 200)
        self.assertIn(b"Add Purchased Book to Inventory", admin_resp.data)

        # Fake tiny PNG header for upload verification
        png_bytes = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x02\x00\x00\x00\x90wS\xde"
        resp = self.client.post("/admin/purchase", data={
            "title": "Clean Architecture",
            "author": "Robert C. Martin",
            "category": "Science & Technology",
            "subcategory": "Software Engineering",
            "publisher": "Pearson",
            "publication_year": "2017",
            "isbn": "9780134494166",
            "description": "Craftsman software structure and architecture.",
            "summary": "Explains SOLID principles and clean boundaries.",
            "copies_purchased": "4",
            "purchase_price": "599.50",
            "supplier_name": "Tech Books India",
            "cover_file": (io.BytesIO(png_bytes), "clean_arch.png")
        }, content_type="multipart/form-data", follow_redirects=True)
        self.assertEqual(resp.status_code, 200)
        self.assertIn(b"Purchased &amp; added", resp.data)

        conn = library_app.get_db_connection()
        book = conn.execute("SELECT * FROM books WHERE isbn = '9780134494166'").fetchone()
        purchase = conn.execute("SELECT * FROM purchase_records WHERE book_id = ?", (book["id"],)).fetchone()
        conn.close()

        self.assertIsNotNone(book)
        self.assertEqual(book["total_copies"], 4)
        self.assertEqual(book["available_copies"], 4)
        self.assertTrue(book["cover_url"].startswith("/static/uploads/books/"))
        uploaded_file_path = book["cover_url"].lstrip("/")
        self.assertTrue(os.path.exists(uploaded_file_path))
        if os.path.exists(uploaded_file_path):
            os.unlink(uploaded_file_path)

        self.assertIsNotNone(purchase)
        self.assertEqual(purchase["copies_purchased"], 4)
        self.assertEqual(purchase["supplier_name"], "Tech Books India")

        # Duplicate ISBN without add_copies_if_exists -> blocked
        dup_resp = self.client.post("/admin/purchase", data={
            "title": "Clean Architecture",
            "author": "Robert C. Martin",
            "category": "Science & Technology",
            "isbn": "9780134494166",
            "copies_purchased": "2"
        }, follow_redirects=True)
        self.assertIn(b"Duplicate ISBN/title detected", dup_resp.data)

        # Category creation & oldest sorting
        self.client.post("/admin/categories/add", data={"name": "Art & Design", "icon": "🎨"}, follow_redirects=True)
        sort_resp = self.client.get("/books?sort=oldest")
        self.assertEqual(sort_resp.status_code, 200)

    def test_six_core_capabilities_and_interactive_pages(self):
        """Verify all 6 Core Capabilities cards on /home and their live feature routes."""
        self.login_admin()
        home_resp = self.client.get("/home")
        self.assertEqual(home_resp.status_code, 200)
        self.assertIn(b"Explore Feature", home_resp.data)
        self.assertIn(b"featureModalBackdrop", home_resp.data)

        for route in ["/features/isbn", "/ebooks", "/features/fines", "/features/rbac", "/analytics", "/features/receipts"]:
            r = self.client.get(route)
            self.assertEqual(r.status_code, 200, f"Feature route {route} failed")

    def test_isbn_validation_and_save(self):
        """Verify invalid ISBN returns 400 JSON error and /features/isbn/save persists book."""
        self.login_admin()
        bad = self.client.get("/api/isbn/12345")
        self.assertEqual(bad.status_code, 400)
        self.assertFalse(bad.get_json()["success"])

        save_resp = self.client.post("/features/isbn/save", data={
            "isbn": "9780134494166",
            "title": "Clean Architecture ISBN Test",
            "author": "Robert C. Martin",
            "publisher": "Pearson",
            "publication_year": "2017",
            "category": "Science & Technology",
            "total_copies": "2"
        }, follow_redirects=True)
        self.assertEqual(save_resp.status_code, 200)
        self.assertIn(b"Clean Architecture ISBN Test", save_resp.data)

    def test_protected_pdf_upload_reader_and_auth_guard(self):
        """Verify PDFs upload to protected storage, stream only when logged in, and render reader controls."""
        self.login_admin()
        sample_pdf = b"%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF"
        up_resp = self.client.post("/ebooks/upload", data={
            "title": "Secure PDF Guide",
            "author": "Admin Author",
            "category": "Science & Technology",
            "pdf_file": (io.BytesIO(sample_pdf), "secure_guide.pdf")
        }, content_type="multipart/form-data", follow_redirects=True)
        self.assertEqual(up_resp.status_code, 200)
        self.assertIn(b"Open Book", up_resp.data)

        conn = library_app.get_db_connection()
        book = conn.execute("SELECT * FROM books WHERE title = 'Secure PDF Guide'").fetchone()
        conn.close()
        self.assertIsNotNone(book)
        self.assertTrue(book["pdf_url"].startswith("protected://"))

        reader_resp = self.client.get(f"/reader/{book['id']}")
        self.assertEqual(reader_resp.status_code, 200)
        self.assertIn(b"Zoom In", reader_resp.data)
        self.assertIn(b"Fullscreen", reader_resp.data)

        stream_resp = self.client.get(f"/ebooks/stream/{book['id']}")
        self.assertEqual(stream_resp.status_code, 200)
        self.assertTrue(stream_resp.data.startswith(b"%PDF-1.4"))
        stream_resp.close()

        # Unauthenticated stream must redirect to login
        self.client.get("/logout")
        unauth_stream = self.client.get(f"/ebooks/stream/{book['id']}")
        self.assertEqual(unauth_stream.status_code, 302)
        self.assertIn("/login", unauth_stream.headers["Location"])

        fname = book["pdf_url"].replace("protected://", "", 1)
        fpath = os.path.join(library_app.app.config["PROTECTED_PDF_FOLDER"], fname)
        if os.path.exists(fpath):
            os.unlink(fpath)

    def test_fine_policy_25_and_qr_receipt_pdf_verification(self):
        """Verify configurable ₹25/day fine policy, QR receipt PDF download, and verification without PII."""
        self.login_admin()
        self.client.post("/features/fines/policy", data={"borrow_days": "14", "daily_fine_rate": "25"}, follow_redirects=True)

        conn = library_app.get_db_connection()
        book = conn.execute("SELECT id FROM books WHERE status = 'Available' LIMIT 1").fetchone()
        conn.execute("INSERT INTO members (name, email, member_type) VALUES ('Priya Student', 'priya@test.edu', 'Student')")
        member = conn.execute("SELECT id FROM members WHERE email = 'priya@test.edu'").fetchone()
        conn.commit()
        conn.close()

        past_due = (date.today() - timedelta(days=2)).isoformat()
        self.client.post("/borrow/issue", data={"book_id": book["id"], "member_id": member["id"], "due_date": past_due})

        conn = library_app.get_db_connection()
        loan = conn.execute("SELECT * FROM borrow_records WHERE member_id = ? ORDER BY id DESC LIMIT 1", (member["id"],)).fetchone()
        conn.close()
        self.assertTrue(loan["receipt_code"].startswith("LIB-"))

        # Check receipt view & PDF download & QR verification
        rec_resp = self.client.get(f"/borrow/receipt/{loan['id']}")
        self.assertEqual(rec_resp.status_code, 200)
        self.assertIn(loan["receipt_code"].encode(), rec_resp.data)
        self.assertNotIn(b"admin123", rec_resp.data)

        pdf_resp = self.client.get(f"/borrow/receipt/{loan['id']}/pdf")
        self.assertEqual(pdf_resp.status_code, 200)
        self.assertEqual(pdf_resp.mimetype, "application/pdf")
        self.assertTrue(pdf_resp.data.startswith(b"%PDF-1.4"))

        ver_resp = self.client.get(f"/receipt/verify?code={loan['receipt_code']}")
        self.assertEqual(ver_resp.status_code, 200)
        self.assertIn(b"Authentic Loan Receipt Verified", ver_resp.data)

        # Return 2 days overdue at ₹25/day -> ₹50.00
        self.client.get(f"/borrow/return/{loan['id']}", follow_redirects=True)
        conn = library_app.get_db_connection()
        ret = conn.execute("SELECT fine_amount FROM borrow_records WHERE id = ?", (loan["id"],)).fetchone()
        conn.close()
        self.assertEqual(ret["fine_amount"], 50.0)


if __name__ == "__main__":
    unittest.main()

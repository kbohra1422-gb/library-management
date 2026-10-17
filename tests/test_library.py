"""
Comprehensive Unit & Integration Test Suite for LibManager
Tests Authentication, RBAC, Book Catalog, Circulation, E-Books, and RESTful APIs.
"""

import os
import gc
import unittest
import tempfile
import sqlite3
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

        expected = ["users", "books", "members", "borrow_records", "reservations", "reviews"]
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

        conn = library_app.get_db_connection()
        member = conn.execute("SELECT * FROM members WHERE email = 'sarah@resistance.org'").fetchone()
        conn.execute("INSERT INTO books (title, author, category, total_copies, available_copies) VALUES ('Terminator Manual', 'Kyle Reese', 'Sci-Fi', 2, 2)")
        book = conn.execute("SELECT * FROM books WHERE title = 'Terminator Manual'").fetchone()
        conn.commit()
        conn.close()

        self.assertIsNotNone(member)
        self.assertIsNotNone(book)

        # Issue book via /borrow/issue
        issue_resp = self.client.post("/borrow/issue", data={
            "book_id": book["id"],
            "member_id": member["id"],
            "days": 14
        }, follow_redirects=True)
        self.assertEqual(issue_resp.status_code, 200)

        # Check book status updated to Borrowed
        conn = library_app.get_db_connection()
        updated_book = conn.execute("SELECT * FROM books WHERE id = ?", (book["id"],)).fetchone()
        borrow_rec = conn.execute("SELECT * FROM borrow_records WHERE book_id = ?", (book["id"],)).fetchone()
        conn.close()
        self.assertEqual(updated_book["status"], "Borrowed")
        self.assertEqual(borrow_rec["status"], "Issued")

        # Return book via /borrow/return/<id>
        return_resp = self.client.get(f"/borrow/return/{borrow_rec['id']}", follow_redirects=True)
        self.assertEqual(return_resp.status_code, 200)

        # Check book status restored to Available
        conn = library_app.get_db_connection()
        restored_book = conn.execute("SELECT * FROM books WHERE id = ?", (book["id"],)).fetchone()
        conn.close()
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


if __name__ == "__main__":
    unittest.main()

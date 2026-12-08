"""Owner and publisher for a local, single-host demonstration."""
from contextlib import closing, contextmanager
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import re
import secrets
import sqlite3
import threading


SOURCE = {
    "kind": "fictional example written for this simulation",
    "text": "Two letters of apology contain exactly the same words. One was read and sent by the person who caused the harm. The other was sent automatically.",
}
INBOX = re.compile(r"/inbox/([a-z][a-z0-9-]{0,31})/([a-z0-9-]{1,48})")
FIELDS = {"source", "quote", "text", "reply_to"}


def initialize(db):
    db.executescript("""
        CREATE TABLE writers (name TEXT PRIMARY KEY, digest BLOB NOT NULL UNIQUE);
        CREATE TABLE entries (
            id TEXT PRIMARY KEY, author TEXT NOT NULL, body TEXT NOT NULL,
            published_at TEXT, seq INTEGER UNIQUE
        );
    """)


def grant(db, name):
    token = secrets.token_urlsafe(32)
    with db:
        db.execute("INSERT INTO writers VALUES (?, ?)", (name, sha256(token.encode()).digest()))
    return token


def revoke(db, name):
    with db:
        db.execute("DELETE FROM writers WHERE name = ?", (name,))


def publish(db, timestamp):
    """Promote pending deposits in one transaction, in submission order."""
    with db:
        db.execute("BEGIN IMMEDIATE")
        seq = db.execute("SELECT COALESCE(MAX(seq), 0) FROM entries").fetchone()[0]
        pending = db.execute("SELECT id FROM entries WHERE seq IS NULL ORDER BY rowid").fetchall()
        for index, (entry_id,) in enumerate(pending, start=seq + 1):
            db.execute("UPDATE entries SET published_at=?, seq=? WHERE id=?",
                       (timestamp, index, entry_id))


def public_read(db, path):
    if path == "source.json":
        return 200, SOURCE
    if path == "index.json":
        ids = db.execute("SELECT id FROM entries WHERE seq IS NOT NULL ORDER BY seq")
        return 200, {"source": "source.json", "entries": [row[0] for row in ids]}
    row = db.execute("SELECT author, body, published_at FROM entries WHERE id=? AND seq IS NOT NULL",
                     (path,)).fetchone()
    if row is None:
        return 404, {"error": "Unknown public record"}
    return 200, {"id": path, "author": row[0], "published_at": row[2], **json.loads(row[1])}


def submit(db, name, key, header, body):
    prefix = "Bearer "
    token = header[len(prefix):] if header.startswith(prefix) else ""
    with db:
        db.execute("BEGIN IMMEDIATE")
        owner = db.execute("SELECT name FROM writers WHERE digest=?",
                           (sha256(token.encode()).digest(),)).fetchone()
        if owner is None:
            return 401, {"error": "A current writer credential is required"}
        if name != owner[0]:
            return 403, {"error": "This credential belongs to a different inbox"}
        if not isinstance(body, dict) or set(body) != FIELDS:
            return 422, {"error": "Invalid deposit fields"}
        if body["source"] != "source.json" or not isinstance(body["quote"], str) or not body["quote"] or body["quote"] not in SOURCE["text"]:
            return 422, {"error": "Quote must occur in the cited passage"}
        if not isinstance(body["text"], str) or not body["text"].strip():
            return 422, {"error": "A deposit needs text"}
        parent = body["reply_to"]
        if parent is not None:
            if not isinstance(parent, str) or db.execute(
                "SELECT 1 FROM entries WHERE id=? AND seq IS NOT NULL", (parent,)
            ).fetchone() is None:
                return 422, {"error": "Reply target must be a published note"}
        entry_id = f"notes/{name}/{key}.json"
        payload = json.dumps(body, sort_keys=True)
        previous = db.execute("SELECT body FROM entries WHERE id=?", (entry_id,)).fetchone()
        if previous:
            if previous[0] != payload:
                return 409, {"error": "This deposit already has different content"}
            return 200, {"id": entry_id}
        db.execute("INSERT INTO entries (id, author, body) VALUES (?, ?, ?)",
                   (entry_id, name, payload))
        return 201, {"id": entry_id}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, status, data):
        raw = json.dumps(data, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        with closing(sqlite3.connect(self.server.database)) as db:
            self.reply(*public_read(db, self.path.removeprefix("/")))

    def do_POST(self):
        match = INBOX.fullmatch(self.path)
        if not match:
            return self.reply(404, {"error": "Unknown inbox path"})
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 8192:
                return self.reply(413, {"error": "Expected a body of 1 to 8192 bytes"})
            body = json.loads(self.rfile.read(length))
        except (ValueError, UnicodeError, RecursionError):
            return self.reply(400, {"error": "Invalid JSON request"})
        with closing(sqlite3.connect(self.server.database)) as db:
            self.reply(*submit(db, *match.groups(), self.headers.get("Authorization", ""), body))


@contextmanager
def serving(database):
    with HTTPServer(("127.0.0.1", 0), Handler) as server:
        server.database = database
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}/"
        finally:
            server.shutdown()
            thread.join()

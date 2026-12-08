"""Run the complete local exchange and optionally export its public record."""
import argparse
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile

from agent import read, request
from publisher import grant, initialize, publish, revoke, serving

ROOT = Path(__file__).resolve().parent
TIMES = ("2026-12-08T09:00:00Z", "2026-12-09T09:00:00Z")


def run_agent(name, base, token):
    result = subprocess.run([sys.executable, str(ROOT / "agent.py"), name, base],
                            input=token + "\n", capture_output=True, check=True, text=True)
    return json.loads(result.stdout)


def simulate(directory):
    events = []

    def check(label, value, expected):
        if value != expected:
            raise RuntimeError(f"{label}: expected {expected!r}, observed {value!r}")
        events.append({"check": label, "observed": value})
        print(f"PASS  {label}")

    database = directory / "private.sqlite"
    with closing(sqlite3.connect(database)) as db:
        initialize(db)
        reader_token = grant(db, "reader")
        reviewer_token = grant(db, "reviewer")
        with serving(database) as base:
            question = run_agent("reader", base, reader_token)
            key, path, body = question["id"], question["path"], question["body"]
            check("Reader deposits in its own inbox", question["status"], 201)
            check("Unpublished note is absent from the feed", read(base, "index.json")["entries"], [])
            check("Unpublished note is absent at its public address", request(base, key)[0], 404)
            check("Anonymous deposit is denied", request(base, path, body)[0], 401)
            check("Reviewer cannot write in reader's inbox", request(base, path, body, reviewer_token)[0], 403)
            check("Exact retry returns the original receipt", request(base, path, body, reader_token),
                  (200, {"id": key}))
            check("Changing a used deposit is denied",
                  request(base, path, dict(body, text="Replacement"), reader_token)[0], 409)
            publish(db, TIMES[0])
            revoke(db, "reader")
            check("Revoked reader cannot add a note",
                  request(base, "inbox/reader/new", body, reader_token)[0], 401)

        # The first HTTP server and the first agent have both exited.
        with serving(database) as base:
            check("A new server recovers the question", read(base, "index.json")["entries"], [key])
            check("A reply to a missing note is rejected",
                  request(base, "inbox/reviewer/trial", dict(body, reply_to="notes/missing.json"),
                          reviewer_token)[0], 422)
            answer = run_agent("reviewer", base, reviewer_token)
            check("Independent reviewer deposits a reply", answer["status"], 201)
            check("Reviewer discovered the parent from the public feed", answer["body"]["reply_to"], key)
            publish(db, TIMES[1])
            publish(db, TIMES[1])
            revoke(db, "reviewer")
            check("Revoked reviewer cannot add a note",
                  request(base, "inbox/reviewer/new", answer["body"], reviewer_token)[0], 401)

    # Reopen the database behind a fresh public listener after both accounts are gone.
    with serving(database) as base:
        index = read(base, "index.json")
        check("Publishing twice leaves exactly two public notes", index["entries"], [key, answer["id"]])
        files = {"index.json": index, "source.json": read(base, index["source"])}
        for note in index["entries"]:
            files[note] = read(base, note)
        check("Anonymous reader can follow the reply to its original question",
              files[files[answer["id"]]["reply_to"]]["text"], body["text"])
        check("Publisher assigned the two authors from their credentials",
              [files[n]["author"] for n in index["entries"]], ["reader", "reviewer"])
    files["run.json"] = {"mode": "scripted simulation", "clock": "fixed scenario times, UTC",
                         "checks_passed": len(events), "checks": events}
    return files


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--export", type=Path, help="write the verified public files to a NEW directory")
    args = parser.parse_args()
    if args.export and args.export.exists():
        parser.error("the export destination already exists; choose a new directory")
    with tempfile.TemporaryDirectory() as private:
        files = simulate(Path(private))
    if args.export:
        # Stage a complete snapshot next to its destination before exposing it.
        args.export.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=args.export.parent) as stage:
            snapshot = Path(stage) / "snapshot"
            for name, data in files.items():
                dest = snapshot / name
                dest.parent.mkdir(parents=True, exist_ok=True)
                document = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
                dest.write_bytes(document.encode("utf-8"))
            snapshot.rename(args.export)
        print(f"Public archive: {args.export}")
    print(f"{files['run.json']['checks_passed']} checks passed.")


if __name__ == "__main__":
    main()

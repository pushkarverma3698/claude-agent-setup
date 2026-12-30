#!/usr/bin/env python3
"""Tests for T-387: reading and writing tracker CSV files over the 1 MiB contents API limit
via git/blobs fallback, and warning on stderr above 800 KB.
No network, stdlib only. Usage: python3 routines/tests/test_tracker_large_file.py
"""
import csv
import hashlib
import io
import json
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
READY = os.path.join(HERE, "..", "ready")
sys.path.insert(0, READY)

from test_tracker import HEADER, Sandbox, readf, render, row, writef  # noqa: E402

CONTENTS_LIMIT = 1024 * 1024
WARN_LIMIT = 800 * 1024

LARGE_FAKE_GH = r'''#!/usr/bin/env python3
import base64, hashlib, json, os, sys, urllib.parse
D, a = os.environ["FAKE_GH_DIR"], sys.argv[1:]
open(D + "/gh.log", "a").write(" ".join(a) + "\n")
csvp = D + "/tracker.csv"
LIMIT = 1024 * 1024

def blob_sha(b):
    return hashlib.sha1(f"blob {len(b)}\0".encode() + b).hexdigest()

if a[:2] == ["pr", "list"]:
    sys.stdout.write("[]")
elif a[0] == "api" and "matching-refs" in " ".join(a):
    sys.stdout.write("[]")
elif a[0] == "api" and "PUT" in a:
    body = json.load(sys.stdin)
    race = os.environ.get("FAKE_GH_RACE")
    if race and not os.path.exists(D + "/race.done"):
        open(D + "/race.done", "w").close()
        os.replace(race, csvp)
        sys.stderr.write("gh: tracker.csv does not match (HTTP 409)\n")
        sys.exit(1)
    cur = open(csvp, "rb").read()
    cur_sha = blob_sha(cur)
    if body.get("sha") != cur_sha:
        sys.stderr.write(f"gh: sha {body.get('sha')} does not match {cur_sha} (HTTP 409)\n")
        sys.exit(1)
    new_raw = base64.b64decode(body["content"])
    open(csvp, "wb").write(new_raw)
    open(D + "/puts.jsonl", "a").write(json.dumps({
        "sha": body["sha"],
        "new_sha": blob_sha(new_raw),
        "size": len(new_raw),
        "message": body.get("message", ""),
    }) + "\n")
    print(json.dumps({"content": {"sha": blob_sha(new_raw)}}))
elif a[0] == "api" and "/contents/" in " ".join(a):
    if not os.path.exists(csvp):
        sys.stderr.write("gh: Not Found (HTTP 404)\n")
        sys.exit(1)
    raw = open(csvp, "rb").read()
    s = blob_sha(raw)
    if len(raw) > LIMIT:
        payload = {"size": len(raw), "encoding": "none", "content": ""}
        if not os.environ.get("FAKE_GH_NO_SHA"):
            payload["sha"] = s
    else:
        payload = {
            "sha": s,
            "size": len(raw),
            "encoding": "base64",
            "content": base64.encodebytes(raw).decode(),
        }
    print(json.dumps(payload))
elif a[0] == "api" and "/git/blobs/" in " ".join(a):
    url = next(x for x in a if "/git/blobs/" in x)
    want_sha = url.split("/git/blobs/", 1)[1].split("?", 1)[0]
    raw = open(csvp, "rb").read()
    cur_sha = blob_sha(raw)
    if want_sha != cur_sha:
        sys.stderr.write(f"gh: Not Found blob {want_sha} (HTTP 404)\n")
        sys.exit(1)
    enc = os.environ.get("FAKE_GH_BLOB_ENCODING", "base64")
    b64 = base64.encodebytes(raw).decode() if enc == "base64" else ""
    print(json.dumps({"sha": cur_sha, "size": len(raw), "encoding": enc, "content": b64}))
else:
    sys.stderr.write("fake gh: unexpected " + " ".join(a) + "\n")
    sys.exit(1)
'''


def git_blob_sha(data):
    return hashlib.sha1(f"blob {len(data)}\0".encode() + data).hexdigest()


class TestTrackerLargeFile(Sandbox):
    NOTES_HEADER = HEADER + ["Notes"]

    def setUp(self):
        super().setUp()
        writef(os.path.join(self.bin, "gh"), LARGE_FAKE_GH)
        os.chmod(os.path.join(self.bin, "gh"), 0o755)

    def make_csv_of_size(self, target_bytes, extra_rows=None):
        """Build a valid tracker CSV whose UTF-8 byte length equals target_bytes (exact when target > base)."""
        rows = list(extra_rows or [row("T-101", "Large tracker task", status="Not started")])
        # Add Done filler rows so T-101 remains the next task.
        pad_cell = "x" * 1000
        i = 200
        base = render(rows, header=self.NOTES_HEADER).encode("utf-8")
        while len(base) < target_bytes:
            rem = target_bytes - len(base)
            # Build a filler row whose exact rendered length fills up to target_bytes.
            r = row(f"T-{i}", "Filler", status="Done")
            r["Notes"] = pad_cell
            line = render([r], header=self.NOTES_HEADER).split("\n", 1)[1].encode("utf-8")
            if rem >= len(line):
                rows.append(r)
                base += line
                i += 1
            else:
                empty_r = row(f"T-{i}", "Filler", status="Done")
                empty_line = render([empty_r], header=self.NOTES_HEADER).split("\n", 1)[1].encode("utf-8")
                if rem >= len(empty_line):
                    need = rem - len(empty_line)
                    empty_r["Notes"] = "y" * need
                    rows.append(empty_r)
                else:
                    # Trim the last filler row's Notes so total length hits target_bytes exactly.
                    rows[-1]["Notes"] = rows[-1]["Notes"][:max(0, len(rows[-1]["Notes"]) - (len(empty_line) - rem))]
                break
        data = render(rows, header=self.NOTES_HEADER).encode("utf-8")
        if len(data) != target_bytes:
            diff = target_bytes - len(data)
            rows[-1]["Notes"] = rows[-1]["Notes"] + ("z" * diff) if diff > 0 else rows[-1]["Notes"][:len(rows[-1]["Notes"]) + diff]
            data = render(rows, header=self.NOTES_HEADER).encode("utf-8")
        self.assertEqual(len(data), target_bytes)
        return data

    def write_csv_bytes(self, data):
        path = os.path.join(self.fake, "tracker.csv")
        writef(path, data, mode="wb")
        return path

    def puts(self):
        p = os.path.join(self.fake, "puts.jsonl")
        if not os.path.exists(p):
            return []
        return [json.loads(line) for line in readf(p).splitlines() if line.strip()]

    def read_csv_rows(self):
        data = readf(os.path.join(self.fake, "tracker.csv"), mode="rb").decode("utf-8")
        return {r["Task ID"]: r for r in csv.DictReader(io.StringIO(data, newline=""))}

    def test_over_1mib_show_next_note_and_conflict_retry(self):
        # 1.2 MiB fixture over the GitHub contents API 1 MiB read limit.
        target = int(1.2 * 1024 * 1024)
        data = self.make_csv_of_size(target)
        orig_sha = git_blob_sha(data)
        self.write_csv_bytes(data)

        # show reads via git/blobs/<sha> and warns on stderr.
        r_show = self.tracker("show", "T-101")
        self.assertEqual(r_show.returncode, 0, r_show.stderr)
        self.assertIn("T-101", r_show.stdout)
        self.assertIn("Large tracker task", r_show.stdout)
        self.assertIn(f"git/blobs/{orig_sha}", self.log("gh.log"))
        self.assertIn("warning", r_show.stderr.lower())
        self.assertIn("1 MiB", r_show.stderr)
        self.assertIn(f"{target:,}", r_show.stderr)

        # next reads via git/blobs/<sha> and picks T-101.
        r_next = self.tracker("next")
        self.assertEqual(r_next.returncode, 0, r_next.stderr)
        self.assertEqual(r_next.stdout.splitlines()[0], "NEXT NEW T-101", r_next.stdout + r_next.stderr)
        self.assertIn("warning", r_next.stderr.lower())
        self.assertIn("1 MiB", r_next.stderr)

        # note writes back with the exact blob sha checked by the fake gh.
        r_note = self.tracker("note", "T-101", "over 1 MiB write check")
        self.assertEqual(r_note.returncode, 0, r_note.stderr)
        puts = self.puts()
        self.assertEqual(len(puts), 1)
        self.assertEqual(puts[0]["sha"], orig_sha)
        self.assertGreater(puts[0]["size"], CONTENTS_LIMIT)
        self.assertIn("over 1 MiB write check", self.read_csv_rows()["T-101"]["Notes"])

        # Conflict retry on a > 1 MiB file re-fetches via git/blobs and writes with the new sha.
        raced_rows = list(self.read_csv_rows().values())
        raced_rows[0]["Notes"] = (raced_rows[0]["Notes"] + "\n" if raced_rows[0]["Notes"] else "") + "concurrent note"
        raced_data = render(raced_rows, header=self.NOTES_HEADER).encode("utf-8")
        raced_sha = git_blob_sha(raced_data)
        race_path = os.path.join(self.fake, "race.csv")
        writef(race_path, raced_data, mode="wb")

        r_retry = self.tracker("note", "T-101", "after race note", env={"FAKE_GH_RACE": race_path})
        self.assertEqual(r_retry.returncode, 0, r_retry.stderr)
        self.assertIn("sha conflict, retry 1/5", r_retry.stderr)
        self.assertIn(f"git/blobs/{raced_sha}", self.log("gh.log"))
        puts = self.puts()
        self.assertEqual(len(puts), 2)
        self.assertEqual(puts[1]["sha"], raced_sha)
        final_notes = self.read_csv_rows()["T-101"]["Notes"]
        self.assertIn("concurrent note", final_notes)
        self.assertIn("after race note", final_notes)

    def test_size_warning_threshold(self):
        # Exactly 800 KiB: no warning.
        at_limit = self.make_csv_of_size(WARN_LIMIT)
        self.write_csv_bytes(at_limit)
        r_at = self.tracker("show", "T-101")
        self.assertEqual(r_at.returncode, 0, r_at.stderr)
        self.assertEqual(r_at.stderr, "")
        self.assertNotIn("git/blobs/", self.log("gh.log"))

        # Just above 800 KiB (still under 1 MiB): warning printed, no git/blobs call.
        above_limit = self.make_csv_of_size(WARN_LIMIT + 1)
        self.write_csv_bytes(above_limit)
        r_above = self.tracker("show", "T-101")
        self.assertEqual(r_above.returncode, 0, r_above.stderr)
        self.assertIn("warning", r_above.stderr.lower())
        self.assertIn("1 MiB", r_above.stderr)
        self.assertIn(f"{WARN_LIMIT + 1:,}", r_above.stderr)
        self.assertNotIn("git/blobs/", self.log("gh.log"))

        # Well below 800 KiB: no warning.
        small = self.make_csv_of_size(50 * 1024)
        self.write_csv_bytes(small)
        r_small = self.tracker("show", "T-101")
        self.assertEqual(r_small.returncode, 0, r_small.stderr)
        self.assertEqual(r_small.stderr, "")

    def test_large_file_fallback_errors(self):
        data = self.make_csv_of_size(CONTENTS_LIMIT + 1024)
        self.write_csv_bytes(data)

        r_nosha = self.tracker("show", "T-101", env={"FAKE_GH_NO_SHA": "1"})
        self.assertEqual(r_nosha.returncode, 2, r_nosha.stderr)
        self.assertIn("sha", r_nosha.stderr.lower())

        r_badenc = self.tracker("show", "T-101", env={"FAKE_GH_BLOB_ENCODING": "utf-8"})
        self.assertEqual(r_badenc.returncode, 2, r_badenc.stderr)
        self.assertIn("git/blobs", r_badenc.stderr)


if __name__ == "__main__":
    unittest.main()

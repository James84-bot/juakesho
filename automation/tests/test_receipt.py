import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import receipt  # noqa: E402
import video  # noqa: E402
import pipeline as pl  # noqa: E402
from test_pipeline import TempWeeks  # noqa: E402

TOOLS = not receipt.tools()
needs_tools = unittest.skipUnless(TOOLS, "needs poppler-utils and ffmpeg (installed on render runs)")


def make_pdf(path: Path, pages: list[list[str]], size: int = 11, lead: int = 15) -> Path:
    """A real PDF with a text layer (Helvetica), one list of printed lines per page. An empty list is a page with
    no text at all, like a scan."""
    objs = [b"<< /Type /Catalog /Pages 2 0 R >>", None, b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    kids = []
    for lines in pages:
        ops = ["BT", f"/F1 {size} Tf", f"{lead} TL", "72 760 Td"]
        for ln in lines:
            ops.append("(" + ln.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)") + ") Tj T*")
        ops.append("ET")
        stream = ("\n".join(ops) if lines else "q Q").encode("latin-1")
        objs.append(b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream")
        content = len(objs)
        objs.append(b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Resources << /Font << /F1 3 0 R >> >> "
                    b"/Contents %d 0 R >>" % content)
        kids.append(len(objs))
    objs[1] = b"<< /Type /Pages /Kids [" + b" ".join(b"%d 0 R" % k for k in kids) + b"] /Count %d >>" % len(kids)
    out, offs = bytearray(b"%PDF-1.4\n"), []
    for i, o in enumerate(objs, 1):
        offs.append(len(out))
        out += b"%d 0 obj\n" % i + o + b"\nendobj\n"
    x = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1)
    for o in offs:
        out += b"%010d 00000 n \n" % o
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objs) + 1, x)
    path.write_bytes(bytes(out))
    return path


NOTICE = ["THE KENYA GAZETTE (TEST PAGE)", "", "GAZETTE NOTICE NO. 123", "The fee shall be raised to",
          "Sh2,500 from 1st January 2027, for every-", "one who applies (in person or online).", "Dated the 1st December, 2026."]


class Words(unittest.TestCase):
    def test_words_compare_without_case_or_punctuation(self):
        self.assertEqual(receipt.words_of("“The fee” — Sh2,500!"), ["the", "fee", "sh2500"])

    def test_a_word_broken_at_a_line_end_is_one_word(self):
        words = [("for", (0, 0, 1, 1), 0), ("every-", (2, 0, 3, 1), 0), ("one", (0, 2, 1, 3), 1), ("who", (2, 2, 3, 3), 1)]
        self.assertEqual([t for t, _ in receipt._tokens(words)], ["for", "everyone", "who"])

    def test_a_hyphen_inside_a_line_is_not_a_line_break(self):
        words = [("pre-", (0, 0, 1, 1), 0), ("set", (2, 0, 3, 1), 0)]
        self.assertEqual([t for t, _ in receipt._tokens(words)], ["pre", "set"])


class Motion(unittest.TestCase):
    BOXES = [(72, 119, 196, 129), (72, 134, 278, 144)]

    def test_the_highlight_runs_line_after_line(self):
        at = 2.0
        start = at + receipt.ESTABLISH + receipt.MOVE
        self.assertEqual(receipt.sweep(start - 0.1, at, self.BOXES), [0.0, 0.0])
        mid = receipt.sweep(start + receipt.SWEEP * 0.3, at, self.BOXES)
        self.assertTrue(0 < mid[0] <= 1 and mid[1] == 0.0)
        self.assertEqual(receipt.sweep(start + receipt.SWEEP + 0.01, at, self.BOXES), [1.0, 1.0])

    def test_camera_holds_the_page_until_its_line_then_ends_on_the_passage(self):
        start, end = receipt.views((595, 842), self.BOXES)
        self.assertEqual(receipt.camera(0.0, 3.0, start, end), start)
        s, x, y = receipt.camera(3.0 + receipt.ESTABLISH + receipt.MOVE, 3.0, start, end)
        self.assertAlmostEqual(s, end[0], places=6)
        self.assertGreater(end[0], start[0])
        y0, y1 = min(b[1] for b in self.BOXES), max(b[3] for b in self.BOXES)
        self.assertTrue(y0 <= y <= y1)   # the passage is at the frame's middle: inside the slot's crop

    def test_the_passage_fits_the_part_of_the_frame_that_always_shows(self):
        _, end = receipt.views((595, 842), self.BOXES)
        tall = (max(b[3] for b in self.BOXES) - min(b[1] for b in self.BOXES)) * end[0]
        wide = (max(b[2] for b in self.BOXES) - min(b[0] for b in self.BOXES)) * end[0]
        self.assertLess(tall, receipt.SAFE)
        self.assertLessEqual(wide, receipt.W)

    def test_label(self):
        self.assertEqual(receipt.label_for({"receipt": {"label": "Kenya Gazette,  Notice 123"}}),
                         "Document: Kenya Gazette, Notice 123")
        self.assertEqual(receipt.label_for({"receipt": {}}), "Source document")


class Graph(unittest.TestCase):
    def test_a_document_takes_the_photo_slot_whole(self):
        g = video.footage_graph(9.0, (250, 700), doc=True)
        self.assertIn("overlay=0:250", g)
        self.assertNotIn("crop=iw:", g)        # nothing cut off, unlike a TV station's graphics band
        self.assertIn("crop=iw:", video.footage_graph(9.0, (250, 700), tv=True))

    def test_a_document_without_a_slot_is_never_cropped_to_9_16(self):
        g = video.footage_graph(9.0, None, doc=True)
        self.assertIn("pad=1080:1920", g)
        self.assertNotIn("crop=1080:1920", g)


@needs_tools
class FindInRealPdfs(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_finds_the_words_across_lines_and_a_broken_word(self):
        pdf = make_pdf(self.dir / "n.pdf", [["Cover page"], NOTICE])
        hit = receipt.find(pdf, "the fee shall be raised to Sh2,500 from 1st January 2027, for everyone")
        self.assertEqual(hit["page"], 2)
        self.assertEqual(len(hit["boxes"]), 3)               # one box per printed line
        self.assertLess(hit["boxes"][2][2] - hit["boxes"][2][0], 40)   # only "one" on the last line
        self.assertEqual(hit["also"], [])

    def test_words_that_are_not_there_find_nothing(self):
        pdf = make_pdf(self.dir / "n.pdf", [NOTICE])
        self.assertIsNone(receipt.find(pdf, "the fee shall be raised to Sh3,000"))

    def test_too_few_or_too_many_words_are_refused(self):
        pdf = make_pdf(self.dir / "n.pdf", [NOTICE])
        with self.assertRaises(ValueError):
            receipt.find(pdf, "the fee")
        with self.assertRaises(ValueError):
            receipt.find(pdf, " ".join(["word"] * (receipt.MAX_WORDS + 1)))

    def test_says_where_else_the_same_words_are(self):
        pdf = make_pdf(self.dir / "n.pdf", [NOTICE, NOTICE])
        hit = receipt.find(pdf, "Dated the 1st December, 2026.")
        self.assertEqual((hit["page"], hit["also"]), (1, [2]))

    def test_a_scan_has_no_text(self):
        self.assertFalse(receipt.has_text(make_pdf(self.dir / "s.pdf", [[]])))
        self.assertTrue(receipt.has_text(make_pdf(self.dir / "n.pdf", [NOTICE])))

    def test_not_a_pdf(self):
        bad = self.dir / "x.pdf"
        bad.write_text("hello")
        with self.assertRaises(ValueError):
            receipt.find(bad, "the fee shall be raised")

    def test_the_clip_is_the_slot_size_and_length_and_highlights(self):
        pdf = make_pdf(self.dir / "n.pdf", [NOTICE])
        hit = receipt.find(pdf, "the fee shall be raised to Sh2,500")
        out = receipt.clip(pdf, hit["page"], hit["size"], hit["boxes"], self.dir / "c.mp4", dur=4.0, at=0.5)
        probe = json.loads(subprocess.run(["ffprobe", "-v", "error", "-show_streams", "-of", "json", str(out)],
                                          capture_output=True, check=True).stdout)["streams"][0]
        self.assertEqual((probe["width"], probe["height"], int(probe["nb_frames"])), (receipt.W, receipt.H, 120))
        import numpy as np
        from PIL import Image

        def yellow(at: str) -> float:   # the share of the frame that is highlighter yellow
            png = self.dir / f"f{at}.png"
            subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", at, "-i", str(out), "-frames:v", "1", str(png)], check=True)
            a = np.asarray(Image.open(png).convert("RGB")).astype(int)
            return float(((a[..., 0] > 180) & (a[..., 1] > 150) & (a[..., 2] < 140)).mean())
        self.assertEqual(yellow("0.2"), 0.0)     # the whole page first, nothing marked yet
        self.assertGreater(yellow("3.9"), 0.05)  # the passage highlighted at the end


class DocIntake(TempWeeks):
    def setUp(self):
        super().setUp()
        t = pl.now() + pl.dt.timedelta(days=1)
        self.week([{"id": "p1-r3", "template": "sauti", "status": "awaiting", "publish_at": t.isoformat(), "tg_msg": 77,
                    "beats": ["One", "Two", "Three"], "photo_file": "x.jpg"}])
        self.sent = []
        self.root = Path(self.tmp.name)
        self.policy = self.root / "policy.json"
        self.policy.write_text(json.dumps({"receipts": True}))

    def intake(self, caption, reply_to=77, body=b"%PDF-1.4 test", name="notice.pdf"):
        msg = {"message_id": 5, "caption": caption, "chat": {"id": 42},
               "document": {"file_id": "f", "file_name": name, "mime_type": "application/pdf", "file_size": len(body)}}
        if reply_to:
            msg["reply_to_message"] = {"message_id": reply_to}

        def download(get_path, token, file_id, target):
            Path(target).write_bytes(body)
        import tazama
        with mock.patch.object(pl, "tg", lambda m, f=None, files=None: self.sent.append((m, f)) or {"ok": True}), \
                mock.patch.object(pl, "ROOT", self.root), mock.patch.object(pl, "EXPORTS", self.root / "docs" / "exports"), \
                mock.patch.object(pl, "POLICY", self.policy), mock.patch.object(tazama, "download", download):
            self.assertTrue(pl._is_pdf(msg))
            pl._doc_intake(msg, "42")
        return pl.load_week("2026-W41")["posts"][0]

    def test_a_pdf_reply_holds_the_document_for_the_reel(self):
        p = self.intake("the fee shall be raised to Sh2,500\nKenya Gazette, Notice 123")
        self.assertEqual((p["id"], p["status"]), ("p1-r4", "drafted"))
        self.assertEqual(p["receipt"]["words"], "the fee shall be raised to Sh2,500")
        self.assertEqual(p["receipt"]["label"], "Kenya Gazette, Notice 123")
        self.assertTrue(Path(p["receipt"]["pdf"]).is_file())
        self.assertNotIn("tg_msg", p)
        self.assertIn("Got it", self.sent[-1][1]["text"])

    def test_switched_off_changes_nothing(self):
        self.policy.write_text(json.dumps({}))
        p = self.intake("the fee shall be raised to Sh2,500")
        self.assertEqual((p["id"], p["status"]), ("p1-r3", "awaiting"))
        self.assertIn("switched off", self.sent[-1][1]["text"])

    def test_needs_the_words_and_a_card(self):
        p = self.intake("the fee")
        self.assertEqual(p["status"], "awaiting")
        self.assertIn("first line needs", self.sent[-1][1]["text"])
        p = self.intake("the fee shall be raised to Sh2,500", reply_to=None)
        self.assertEqual(p["status"], "awaiting")
        self.assertIn("reply to that post", self.sent[-1][1]["text"])

    def test_a_file_that_is_not_a_pdf_is_refused_and_deleted(self):
        p = self.intake("the fee shall be raised to Sh2,500", body=b"<html>")
        self.assertEqual(p["status"], "awaiting")
        self.assertIn("isn't a PDF", self.sent[-1][1]["text"])
        self.assertEqual(list((self.root / "docs" / "exports").rglob("*.pdf")), [])

    def test_a_post_with_a_document_always_waits_for_your_tap(self):
        p = {"id": "x", "template": "sauti", "critic": {"avg": 10}, "receipt": {"page": 1}}
        self.assertIn("document", pl.auto_ok(p))

    def test_the_card_and_the_credits_say_a_document_is_shown(self):
        p = {"id": "x", "template": "sauti", "caption": "c", "footage_from": "document", "receipt": {"page": 3},
             "publish_at": "2026-12-20T19:00:00+03:00",
             "doc_credit": "Document: Kenya Gazette, Notice 123"}
        self.assertIn("page 3", pl._preview_text(p))
        self.assertIn("🧾 Document: Kenya Gazette, Notice 123", pl.caption_for(p, credits=True))
        self.assertNotIn("🧾", pl.caption_for(p))   # credits stay out of the caption itself


@needs_tools
class Attach(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.out = self.root / "docs" / "exports" / "2026-W41"
        (self.out / "docs").mkdir(parents=True)
        self.photo = self.root / "photo.jpg"
        self.photo.write_bytes(b"x")

    def tearDown(self):
        self.tmp.cleanup()

    def post(self, words, pages=None):
        pdf = make_pdf(self.out / "docs" / "p1-r4.pdf", pages or [["Cover"], NOTICE])
        return {"id": "p1-r4", "template": "sauti", "beats": ["The fee goes up", "It is in the Gazette"],
                "photo_file": str(self.photo), "video_file": "stock.mp4",
                "receipt": {"pdf": str(pdf.relative_to(self.root)), "words": words, "label": "Kenya Gazette"}}

    def test_keeps_only_the_page_and_puts_the_document_in_the_photo_slot(self):
        p = self.post("the fee shall be raised to Sh2,500")
        told = receipt.attach([p], self.out, log=lambda m: None, root=self.root)
        self.assertIn("page 2", told[0])
        self.assertEqual(p["footage_from"], "document")
        self.assertEqual(p["broll_label"], "Document: Kenya Gazette")
        self.assertNotIn("video_file", p)                         # the document, not stock footage
        self.assertTrue(Path(p["broll_file"]).is_file())
        self.assertEqual(p["receipt"]["pdf"], "docs/exports/2026-W41/receipts/p1-r4-p2.pdf")
        self.assertFalse((self.out / "docs" / "p1-r4.pdf").exists())   # the whole PDF is gone
        self.assertEqual(receipt.has_text(self.root / p["receipt"]["pdf"]), True)
        again = receipt.attach([p], self.out, log=lambda m: None, root=self.root)   # a later render reuses it
        self.assertIn("page 2", again[0])

    def test_words_not_in_the_document_leave_the_reel_as_it_was(self):
        p = self.post("the fee shall be raised to Sh9,999")
        told = receipt.attach([p], self.out, log=lambda m: None, root=self.root)
        self.assertIn("aren't in the document", told[0])
        self.assertNotIn("receipt", p)
        self.assertNotIn("footage_from", p)
        self.assertEqual(p["video_file"], "stock.mp4")

    def test_a_scan_is_explained(self):
        p = self.post("the fee shall be raised to Sh2,500", pages=[[]])
        told = receipt.attach([p], self.out, log=lambda m: None, root=self.root)
        self.assertIn("scan", told[0])


if __name__ == "__main__":
    unittest.main()

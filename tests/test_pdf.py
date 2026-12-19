import json
import time
import unittest

from _app import pepar  # noqa: E402
import jobs  # noqa: E402
import layout  # noqa: E402
import llm  # noqa: E402
import pdfdoc  # noqa: E402
import pypdfium2 as pdfium  # noqa: E402
import storage  # noqa: E402
import translator  # noqa: E402


def make_pdf(lines: list[tuple]) -> bytes:
    """글자 레이어가 있는 한 쪽짜리 PDF. lines: [(x, y, 글[, 글꼴, 크기])] (PDF 좌표, 왼쪽 아래 기준).
    글꼴 F1은 Helvetica(본문), F2는 CMMI10 (LaTeX 수식 이탤릭 이름; 수식 알아보기 시험용). 기본 F1 12pt."""
    text = "".join(f"BT /{(l + ('F1', 12))[3]} {(l + ('F1', 12))[4]} Tf {l[0]} {l[1]} Td ({l[2]}) Tj ET\n" for l in lines).encode()
    objs = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R /Resources << /Font << /F1 5 0 R /F2 6 0 R >> >> >>",
        b"<< /Length " + str(len(text)).encode() + b" >>\nstream\n" + text + b"endstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /CMMI10 >>",
    ]
    out, offsets = b"%PDF-1.4\n", []
    for n, body in enumerate(objs, 1):
        offsets.append(len(out))
        out += f"{n} 0 obj\n".encode() + body + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode()
    out += b"".join(f"{o:010d} 00000 n \n".encode() for o in offsets)
    out += f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return out


SAMPLE = make_pdf([
    (72, 720, "A Short Title"),
    (72, 690, "This is the first line of a paragraph that is long enough"),
    (72, 676, "and this line continues the same paragraph."),
])


class PageLinesTest(unittest.TestCase):
    def test_lines_and_paragraphs(self):
        pdf = pdfium.PdfDocument(SAMPLE)
        page = pdf[0]
        lines, maths = pdfdoc.page_lines(page)
        self.assertEqual([ln["text"] for ln in lines][0], "A Short Title")
        self.assertEqual(maths, [])
        W, H = page.get_size()
        blocks = layout.group_blocks(lines, W, H, paragraphs=True)
        self.assertEqual(blocks[1]["text"], "This is the first line of a paragraph that is long enough and this line continues the same paragraph.")
        self.assertEqual(blocks[1]["lines"], 2)

    def test_math_is_protected_or_kept(self):
        pdf = pdfium.PdfDocument(make_pdf([
            (72, 700, "Let the matrix"), (152, 700, "W", "F2", 12), (164, 705, "Q", "F2", 8),
            (175, 700, "be learned during training of the model."),
            (72, 650, "y", "F2", 12), (84, 650, "=", "F2", 12), (96, 650, "x", "F2", 12),
        ]))
        page = pdf[0]
        W, H = page.get_size()
        lines, maths = pdfdoc.page_lines(page)
        labels = pdfdoc.finish(layout.group_blocks(lines, W, H, paragraphs=True), maths)
        prose, eq = labels
        self.assertEqual(prose["src"], "Let the matrix <x0/> be learned during training of the model.")
        self.assertEqual(prose["math"], [[["W", "i"], ["Q", "i^"]]])
        self.assertNotIn("keep", prose)
        self.assertTrue(eq["keep"])
        self.assertEqual(str(pepar.rich_text("행렬 <x0/>를 학습한다", prose["math"])),
                         '행렬 <span class="m"><i>W</i><sup><i>Q</i></sup></span>를 학습한다')

    def test_unpaired_surrogates_never_reach_saved_data(self):
        self.assertEqual(pdfdoc._runs([("a", "i"), ("\ud835", "i"), ("b", "i")]), [["ab", "i"]])
        self.assertEqual(pdfdoc._runs([("\ud835", "")]), [])

    def test_check_rejects_non_pdf(self):
        with self.assertRaises(translator.PeparError):
            pdfdoc.check(b"hello")

    def test_indented_paragraphs_without_blank_gap_split_cleanly(self):
        # Springer/LNCS처럼 빈 줄 없이 첫 줄 들여쓰기(+15pt)로만 문단을 나누는 경우
        W, H = 612, 792
        lines = [
            {"text": "First paragraph line one fills the column width.", "size": 10.0, "box": [135/W, 200/H, 480/W, 209/H]},
            {"text": "short end.", "size": 10.0, "box": [135/W, 212/H, 240/W, 221/H]},
            {"text": "Second paragraph starts indented with same gap.", "size": 10.0, "box": [150/W, 224/H, 480/W, 233/H]},
            {"text": "continuation returns to the left margin cleanly.", "size": 10.0, "box": [135/W, 236/H, 480/W, 245/H]},
            {"text": "final short line.", "size": 10.0, "box": [135/W, 248/H, 260/W, 257/H]},
        ]
        blocks = layout.group_blocks(lines, W, H, paragraphs=True)
        self.assertEqual(len(blocks), 2)
        self.assertEqual(blocks[0]["lines"], 2)
        self.assertEqual(blocks[1]["lines"], 3)
        self.assertTrue(blocks[1]["text"].startswith("Second paragraph"))

    def test_inline_math_height_spike_and_short_descenderless_line_stay_joined(self):
        W, H = 612, 792
        lines = [
            {"text": "The two most commonly used attention functions are", "size": 10.0, "box": [108/W, 500/H, 504/W, 509/H]},
            {"text": "of 1/sqrt(d_k). Additive attention computes using", "size": 10.0, "box": [108/W, 510/H, 504/W, 524/H]},
            {"text": "a single hidden layer and is much faster for", "size": 10.0, "box": [108/W, 525/H, 504/W, 534/H]},
            {"text": "values.", "size": 10.0, "box": [108/W, 536/H, 135/W, 542.5/H]},
        ]
        blocks = layout.group_blocks(lines, W, H, paragraphs=True)
        self.assertEqual(len(blocks), 1)
        self.assertEqual(blocks[0]["lines"], 4)
        self.assertTrue(blocks[0]["text"].endswith("values."))

    def test_hanging_indent_bullets_and_acronyms_do_not_shatter(self):
        W, H = 612, 792
        lines = [
            {"text": "• First bullet item starts at the bullet margin and wraps", "size": 10.0, "box": [135/W, 100/H, 480/W, 109/H]},
            {"text": "onto a hanging-indented second line cleanly.", "size": 10.0, "box": [152/W, 111/H, 420/W, 120/H]},
            {"text": "• Second bullet item stays separate from the first", "size": 10.0, "box": [135/W, 122/H, 480/W, 131/H]},
            {"text": "(SAM) acronym at start of continuation does not split.", "size": 10.0, "box": [152/W, 133/H, 450/W, 142/H]},
        ]
        blocks = layout.group_blocks(lines, W, H, paragraphs=True)
        self.assertEqual(len(blocks), 2)
        self.assertEqual(blocks[0]["lines"], 2)
        self.assertEqual(blocks[1]["lines"], 2)
        self.assertIn("(SAM)", blocks[1]["text"])

    def test_table_cells_do_not_merge_vertically_across_rows(self):
        W, H = 612, 792
        lines = [
            {"text": "Layer Type", "size": 10.0, "box": [120/W, 120/H, 180/W, 129/H]},
            {"text": "Sequential", "size": 10.0, "box": [340/W, 120/H, 390/W, 129/H]},
            {"text": "Operations", "size": 10.0, "box": [340/W, 131/H, 390/W, 140/H]},
            {"text": "Self-Attention", "size": 10.0, "box": [120/W, 143/H, 190/W, 152/H]},
            {"text": "O(1)", "size": 10.0, "box": [350/W, 143/H, 380/W, 152/H]},
            {"text": "Recurrent", "size": 10.0, "box": [120/W, 155/H, 175/W, 164/H]},
            {"text": "O(n)", "size": 10.0, "box": [350/W, 155/H, 380/W, 164/H]},
        ]
        blocks = layout.group_blocks(lines, W, H, paragraphs=True)
        texts = [b["text"] for b in blocks]
        self.assertIn("Sequential Operations", texts)
        self.assertIn("O(1)", texts)
        self.assertIn("O(n)", texts)
        self.assertIn("Self-Attention", texts)
        self.assertIn("Recurrent", texts)

    def test_two_column_reading_order(self):
        W, H = 612, 792
        lines = [
            {"text": "Left paragraph one first line across left col.", "size": 10.0, "box": [40/W, 100/H, 285/W, 109/H]},
            {"text": "Left paragraph one second line.", "size": 10.0, "box": [40/W, 111/H, 240/W, 120/H]},
            {"text": "Right paragraph one first line across right col.", "size": 10.0, "box": [325/W, 100/H, 570/W, 109/H]},
            {"text": "Right paragraph one second line.", "size": 10.0, "box": [325/W, 111/H, 520/W, 120/H]},
            {"text": "Left paragraph two starts lower on left col.", "size": 10.0, "box": [40/W, 260/H, 285/W, 269/H]},
            {"text": "Left paragraph two second line.", "size": 10.0, "box": [40/W, 271/H, 250/W, 280/H]},
            {"text": "Right paragraph two starts lower on right col.", "size": 10.0, "box": [325/W, 260/H, 570/W, 269/H]},
            {"text": "Right paragraph two second line.", "size": 10.0, "box": [325/W, 271/H, 520/W, 280/H]},
        ]
        blocks = layout.group_blocks(lines, W, H, paragraphs=True)
        self.assertEqual([b["text"].split()[0] for b in blocks], ["Left", "Left", "Right", "Right"])

    def test_equation_blocks_are_kept_and_prose_with_inline_math_is_translated(self):
        # OCR / 비-CM 글꼴 수식도 단독 수식이면 번역에서 제외(keep=True)
        for eq in (
            "Attention(Q, K, V) = softmax(QKT / √dk)V",
            "CrossBranchAttention (Fv, Fc) = Softmax QKT",
            "P' = c · P + (1 − c) · Y.",
            "L = Ls + λLc.",
            "FFN(x) = max(0, xW1 + b1)W2 + b2",
            "O(k · n · d2)",
        ):
            self.assertTrue(layout.is_equation_block(eq), eq)

        # 인라인 수식이 섞인 일반 문장은 번역 대상(False)
        for prose in (
            "The encoder is composed of a stack of N = 6 identical layers.",
            "The term Up represents the pixel uncertainty, defined as Up = 1 − σ(|P|).",
            "In this work we employ h = 8 parallel attention layers.",
            "where headi = Attention(QWQi, KWKi, VWVi)",
        ):
            self.assertFalse(layout.is_equation_block(prose), prose)

    def test_cmbx_bold_math_and_subscript_dominated_cell_are_kept(self):
        # CMBX10 굵은 벡터 기호(P, Y)가 수식(<xN/>)으로 보호되는지 확인
        chars = [
            {"ch": "P", "y2": 100, "size": 10.0, "font": "CMBX10", "space": False},
            {"ch": "=", "y2": 100, "size": 10.0, "font": "CMR10", "space": True},
            {"ch": "c", "y2": 100, "size": 10.0, "font": "CMMI10", "space": True},
            {"ch": "·", "y2": 100, "size": 10.0, "font": "CMSY10", "space": True},
            {"ch": "Y", "y2": 100, "size": 10.0, "font": "CMBX10", "space": True},
        ]
        maths = []
        txt = pdfdoc._line_text(chars, cm_body=False, maths=maths)
        labels = pdfdoc.finish([{"text": txt, "box": [0.3, 0.3, 0.6, 0.32], "lines": 1}], maths)
        self.assertTrue(labels[0].get("keep"))
        self.assertEqual(labels[0]["src"], "<x0/>")

        # d_model처럼 첨자 글자가 본문 글자보다 많은 짧은 셀도 첨자로 인식
        d_model = [
            {"ch": "d", "y2": 100, "size": 10.0, "font": "CMMI10", "space": False},
            *[{"ch": ch, "y2": 103, "size": 7.0, "font": "SFRM1000", "space": False} for ch in "model"],
        ]
        maths2 = []
        txt2 = pdfdoc._line_text(d_model, cm_body=False, maths=maths2)
        labels2 = pdfdoc.finish([{"text": txt2, "box": [0.2, 0.2, 0.25, 0.22], "lines": 1}], maths2)
        self.assertTrue(labels2[0].get("keep"))
        self.assertEqual(labels2[0]["src"], "<x0/>")


class PdfUploadTest(unittest.TestCase):
    def setUp(self):
        self.client = pepar.app.test_client()
        self._orig = llm.translate_batch
        llm.translate_batch = lambda model, system, items, idxs: {i: "번역 " + items[i]["text"] for i in idxs}
        jobs.jobs.clear()

    def tearDown(self):
        llm.translate_batch = self._orig

    def wait(self):
        end = time.time() + 10
        while time.time() < end and any(j["stage"] in jobs.ACTIVE for j in jobs.jobs.values()):
            time.sleep(0.05)

    def test_upload_translate_view_delete(self):
        import io
        r = self.client.post("/upload", data={"model": "a", "pdf": (io.BytesIO(SAMPLE), "paper.pdf")})
        key = r.headers["Location"].rsplit("/", 1)[1]
        self.assertTrue(key.startswith("p-"))
        self.client.get(f"/view/a/{key}")
        self.wait()
        data = json.loads((storage.model_dir("a") / f"{key}.pages.json").read_text())
        self.assertEqual(data["failed"], 0)
        self.assertEqual(data["pages"][0]["labels"][0]["ko"], "번역 A Short Title")
        html = self.client.get(f"/view/a/{key}").get_data(as_text=True)
        self.assertIn(f"/pdf/{key}/1.png", html)
        r_png = self.client.get(f"/pdf/{key}/1.png")
        self.assertEqual(r_png.status_code, 200)
        r_png.close()
        r_pdf = self.client.get(f"/pdf/{key}")
        self.assertEqual(r_pdf.mimetype, "application/pdf")
        r_pdf.close()
        doc = next(d for d in self.client.get("/api/docs").get_json() if d["key"] == key)
        self.assertEqual((doc["kind"], doc["title"]), ("pdf", "paper.pdf"))
        self.assertEqual(self.client.delete(f"/api/docs/a/{key}").status_code, 200)
        self.assertFalse(storage.pdf_path(key).exists())
        self.assertFalse(storage.pdf_pages_dir(key).exists())


class ArxivPdfFallbackTest(unittest.TestCase):
    def test_no_html_version_falls_back_to_pdf(self):
        class R:
            def __init__(self, status, content=b"", url=""):
                self.status_code, self.content, self.url = status, content, url

        calls = []

        def fake_get(url, **kw):
            calls.append(url)
            return R(404) if "/html/" in url else R(200, SAMPLE, url)

        orig = translator.requests.get
        translator.requests.get = fake_get
        try:
            with self.assertRaises(translator.PdfFound) as cm:
                translator.load_arxiv(translator.Source("arxiv", "2401.00001", "2401.00001"))
        finally:
            translator.requests.get = orig
        self.assertEqual(calls, ["https://arxiv.org/html/2401.00001", "https://arxiv.org/pdf/2401.00001"])
        self.assertTrue(cm.exception.data.startswith(b"%PDF-"))


class ViewerUrlTest(unittest.TestCase):
    def test_pdf_tab_link_field(self):
        r = pepar.app.test_client().get("/open?model=a&url=&pdf_url=https://y.org/b.pdf")
        self.assertEqual(r.status_code, 302)
        self.assertEqual(r.headers["Location"], f"/view/a/{translator.parse_source('https://y.org/b.pdf').key}")

    def test_arxiv_in_pdf_tab_is_translated_as_pdf(self):
        self.assertEqual(translator.parse_source("https://arxiv.org/pdf/1706.03762").kind, "arxiv")
        for text in ("https://arxiv.org/pdf/1706.03762", "https://arxiv.org/abs/1706.03762", "1706.03762"):
            src = translator.parse_source(text, pdf=True)
            self.assertEqual((src.kind, src.url), ("web", "https://arxiv.org/pdf/1706.03762"))
        r = pepar.app.test_client().get("/open?model=a&url=&pdf_url=https://arxiv.org/pdf/1706.03762")
        self.assertEqual(r.headers["Location"], f"/view/a/{translator.parse_source('1706.03762', pdf=True).key}")

    def test_unwrap(self):
        self.assertEqual(translator.parse_source("https://x.org/pdfjs/web/viewer.html?file=/files/a.pdf").url, "https://x.org/files/a.pdf")
        self.assertEqual(translator.parse_source("https://docs.google.com/viewer?url=https://y.org/b.pdf&embedded=true").url, "https://y.org/b.pdf")
        self.assertEqual(translator.parse_source("https://y.org/b.pdf").url, "https://y.org/b.pdf")


if __name__ == "__main__":
    unittest.main()

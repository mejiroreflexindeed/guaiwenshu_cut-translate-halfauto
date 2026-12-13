"""Protocol and timing regressions for optional cloud OCR. No requests leave the test process."""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from upgrade import cloud_ocr, deepseek
from upgrade.contracts import ContractError


class DeepSeekTests(unittest.TestCase):
    def test_multipart_pages_are_mapped_by_index_and_incomplete_answers_are_rejected(self):
        pages = [{"index": i, "text": text, "finish_reason": "stop"} for i, text in [(1, "次"), (0, " 前\n")]]
        result = {"object": "ocr.result", "purpose": "text_recognition", "id": "ocr-test", "page_count": 2, "pages": pages}
        with patch.object(deepseek, "_api", return_value=result) as send:
            self.assertEqual(deepseek.ocr_pages(b"pdf-contents", 2, "test-key"), ("ocr-test", [" 前\n", "次"]))
            self.assertEqual(send.call_args.args, ("POST", "/v1/tools/ocr", "test-key"))
            body = send.call_args.kwargs["body"]
            self.assertIn(b'filename="frames.pdf"', body)
            self.assertIn(b"text_recognition", body)
            self.assertNotIn(b"test-key", body)
            pages[0]["finish_reason"] = "length"
            with self.assertRaises(ContractError):
                deepseek.ocr_pages(b"", 2, "test-key")
            pages[0].update(finish_reason="stop", index=0)
            with self.assertRaises(ContractError):
                deepseek.ocr_pages(b"", 2, "test-key")

    def test_repeated_text_across_a_blank_has_separate_intervals_and_clamps_the_tail(self):
        rows = [{"at_ms": i * 500, "text": s} for i, s in enumerate(["馬", "馬", "", "馬", "外"])]
        events = cloud_ocr._events(rows, 1730)
        self.assertEqual([(e["start_ms"], e["end_ms"], e["text"]) for e in events], [(0, 1000, "馬"), (1500, 1730, "馬")])
        self.assertTrue(all(e["score"] is None for e in events))

    def test_grounded_pages_keep_words_without_adding_coordinates_to_subtitles(self):
        self.assertEqual(cloud_ocr.plain_text(" <｜ref｜>タイトル<｜/ref｜><｜box｜>[[52, 40, 948, 96]]<｜/box｜>\n"
                                             "<|ref|>text<|/ref|><|det|>[[1, 2, 3, 4]]<|/det|>\n1着 [1, 2] <声> "),
                         "タイトル\n1着 [1, 2] <声>")
        self.assertEqual(cloud_ocr.plain_text("<｜ref｜>Title<｜/ref｜>"), "Title")
        with self.assertRaises(ContractError):
            cloud_ocr.plain_text("文字<｜box｜>[[1,2,3,4]]")

    def test_server_confirmed_timeout_splits_the_batch_but_unknown_network_outcomes_do_not_retry(self):
        with patch.object(deepseek.http.client, "HTTPSConnection") as constructor, patch.object(cloud_ocr, "_pdf", return_value=b"pdf"):
            response = constructor.return_value.getresponse.return_value
            response.status = 200
            def page(text):
                return json.dumps({"id": "ocr-test", "purpose": "text_recognition", "object": "ocr.result", "page_count": 1,
                                   "pages": [{"index": 0, "finish_reason": "stop", "text": text}]}).encode()
            response.read.side_effect = [b'\n{"error":{"type":"gateway_timeout_error"}}', page("一"), page("二")]
            frames = {"one": Path("one.jpg"), "two": Path("two.jpg")}
            results = [(rid, list(pairs)) for rid, pairs in cloud_ocr._recognize_batch(list(frames), frames, "fixture", None)]
            self.assertEqual(results, [("ocr-test", [("one", "一")]), ("ocr-test", [("two", "二")])])
            self.assertEqual(response.read.call_count, 3)
            response.read.side_effect = ConnectionResetError()
            with self.assertRaises(ContractError) as failed:
                list(cloud_ocr._recognize_batch(list(frames), frames, "fixture", None))
            self.assertEqual(failed.exception.details["kind"], "deepseek_network")
            self.assertEqual(response.read.call_count, 4)

    @unittest.skipUnless(os.name == "nt", "Windows user encryption")
    def test_desktop_key_roundtrip_preserves_no_plaintext(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"DEEPSEEK_API_KEY": "test-environment-key"}):
            root = Path(tmp)
            self.assertEqual(deepseek.require_key(root), "test-environment-key")
            deepseek.save_key(root, "test-desktop-only")
            self.assertEqual(deepseek.require_key(root), "test-desktop-only")
            self.assertNotIn(b"test-desktop-only", deepseek.key_path(root).read_bytes())


if __name__ == "__main__":
    unittest.main()

import tempfile
import unittest
from pathlib import Path
from archive import ingest, verify, raw_diff

class ArchiveTests(unittest.TestCase):
    def test_preserve_and_detect_corruption(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / "sample.bin"
            src.write_bytes(b"synthetic")
            entry = ingest(src, root / "vault")
            self.assertTrue(verify(entry)["integrity_ok"])
            self.assertEqual(ingest(src, root / "vault"), entry)
            self.assertEqual(src.read_bytes(), b"synthetic")
            (entry / "original.bin").write_bytes(b"changed")
            with self.assertRaises(ValueError):
                verify(entry)
            with self.assertRaises(ValueError):
                ingest(src, root / "vault")
            self.assertEqual((entry / "original.bin").read_bytes(), b"changed")

    def test_diff(self):
        with tempfile.TemporaryDirectory() as tmp:
            a, b = Path(tmp) / "a.bin", Path(tmp) / "b.bin"
            a.write_bytes(b"abc")
            b.write_bytes(b"axcd")
            result = raw_diff(a, b)
            self.assertEqual(result["changed_offsets"], [1])
            self.assertEqual(result["unpaired_bytes"], 1)
            self.assertFalse(result["identical"])

if __name__ == "__main__":
    unittest.main()

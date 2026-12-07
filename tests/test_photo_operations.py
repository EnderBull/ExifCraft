import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import piexif
from PIL import Image

from core import config, exifio, history, ops


class PhotoOperationsTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.photo = self.root / "sample.jpg"
        Image.new("RGB", (32, 24)).save(self.photo)
        appdata = patch.object(config, "appdata_dir", return_value=self.root)
        appdata.start()
        self.addCleanup(appdata.stop)

    def test_case_only_rename_and_undo(self):
        items = ops.rename_preview([str(self.photo)], "SAMPLE")
        self.assertTrue(items[0]["changed"])
        self.assertFalse(items[0]["conflict"])

        result = ops.rename_apply(items)["result"]
        self.assertEqual(result["renamed"], 1)
        self.assertEqual([p.name for p in self.root.glob("*.jpg")], ["SAMPLE.jpg"])

        item = history.get(result["historyId"])
        self.assertEqual(ops.rename_undo(item["undo"]), {"ok": 1, "failed": []})
        self.assertEqual([p.name for p in self.root.glob("*.jpg")], ["sample.jpg"])

    def test_rename_and_undo_do_not_overwrite_another_file(self):
        other = self.root / "other.jpg"
        other.write_bytes(b"another file")
        items = ops.rename_preview([str(self.photo)], "other")
        self.assertEqual(items[0]["conflict"], "已存在")
        self.assertEqual(ops.rename_apply(items)["result"]["renamed"], 0)
        self.assertEqual(ops.rename_undo([{"from": str(self.photo), "to": str(other)}])["ok"], 0)
        self.assertEqual(other.read_bytes(), b"another file")
        self.assertTrue(self.photo.is_file())

    def test_export_without_gps_preserves_other_exif(self):
        self.write_metadata({"GPSLat": 10, "GPSLng": 20, "Make": "Test camera"})
        job = ops.export_images([str(self.photo)], str(self.root / "out"), keep={"gps": False})

        self.assertEqual(job["result"]["written"], 1)
        self.assertFalse(job["errors"])
        metadata = piexif.load(job["result"]["files"][0])
        self.assertEqual(metadata["GPS"], {})
        self.assertEqual(metadata["0th"][piexif.ImageIFD.Make], b"Test camera")

    def test_export_without_gps_skips_only_the_photo_with_exif_error(self):
        self.write_metadata({"GPSLat": 10, "GPSLng": 20})
        clean = self.root / "clean.jpg"
        Image.new("RGB", (32, 24)).save(clean)
        for operation in ("load", "dump"):
            with self.subTest(operation=operation):
                output = self.root / operation
                with patch.object(piexif, operation, side_effect=ValueError("simulated EXIF error")):
                    job = ops.export_images(
                        [str(self.photo), str(clean)], str(output), keep={"gps": False}
                    )
                self.assertEqual(job["result"]["written"], 1)
                self.assertEqual([p.name for p in output.iterdir()], ["clean.jpg"])
                self.assertEqual(len(job["errors"]), 1)
                self.assertEqual(job["errors"][0]["path"], str(self.photo))
                self.assertIn("无法安全移除 GPS", job["errors"][0]["error"])
                self.assertTrue(piexif.load(str(self.photo))["GPS"])

    def test_export_with_gps_retains_original_exif_on_error(self):
        self.write_metadata({"GPSLat": 10, "GPSLng": 20})
        original_gps = piexif.load(str(self.photo))["GPS"]
        with patch.object(piexif, "dump", side_effect=ValueError("simulated EXIF error")):
            job = ops.export_images([str(self.photo)], str(self.root / "out"), keep={"gps": True})
        self.assertEqual(job["result"]["written"], 1)
        self.assertFalse(job["errors"])
        self.assertEqual(piexif.load(job["result"]["files"][0])["GPS"], original_gps)

    def test_write_aperture_uses_apex_for_aperture_value(self):
        self.write_metadata({"FNumber": 8})
        tags = piexif.load(str(self.photo))["Exif"]
        self.assertEqual(tags[piexif.ExifIFD.FNumber], (800, 100))
        self.assertEqual(tags[piexif.ExifIFD.ApertureValue], (600, 100))

    def test_write_fast_aperture_removes_unrepresentable_apex_value(self):
        self.write_metadata({"FNumber": 8})
        self.write_metadata({"FNumber": 0.95})
        tags = piexif.load(str(self.photo))["Exif"]
        self.assertEqual(tags[piexif.ExifIFD.FNumber], (95, 100))
        self.assertNotIn(piexif.ExifIFD.ApertureValue, tags)

    def write_metadata(self, changes):
        result = exifio.write_meta([str(self.photo)], changes, backup=False)
        self.assertEqual(result["ok"], 1, result)

"""Synthetic RENPHO Health exports and the authenticated multipart flow."""
from datetime import datetime
import os
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
os.environ["DATABASE_URL"] = "postgresql://unused:unused@127.0.0.1:1/unused"
from fastapi import FastAPI
from fastapi.testclient import TestClient
from backend.routers import renpho as api
from backend.services import renpho as scale

CSV = b"Date,Time,Weight(kg),Body Fat(%),Body Water(%),Muscle Mass(kg),Bone Mass(kg)\n"
ROW = b"2025-03-04,08:45:01,75,20,60,55,3\n"


class RenphoTest(unittest.TestCase):
    def test_composition(self):
        self.assertEqual(scale.parse_export(CSV + ROW * 2),
                         [(datetime(2025, 3, 4, 8, 45, 1), 75, 20, 60, 55, 3, 45)])
        self.assertEqual(scale.parse_export("Date;Weight(kg)\n2025/03/04;75,5".encode("utf-16"))[0][1:],
                         (75.5, None, None, None, None, None))

    def test_units_and_order(self):
        data = b"Time,Weight(lb),Fat-free Body Weight(lb)\n03/04/2025 2:30 PM,160,130"
        with self.assertRaisesRegex(scale.InvalidExport, "month first"):
            scale.parse_export(data)
        self.assertEqual(scale.parse_export(data, "dmy")[0][:4],
                         (datetime(2025, 4, 3, 14, 30), 72.5748, None, 58.967))
        self.assertEqual(scale.parse_export(data, "mdy")[0][0], datetime(2025, 3, 4, 14, 30))

    def test_reject(self):
        for data in (b"", CSV, b"Date,Weight\n2025-01-01,75", CSV + ROW + b"bad",
                     CSV + ROW + ROW.replace(b"75", b"66"), CSV + ROW.replace(b"20,", b"NaN,"),
                     CSV + ROW.replace(b"75", b"0"), CSV.replace(b"Time", b"Date") + ROW,
                     b"x" * (scale.MAX_BYTES + 1)):
            with self.assertRaises(scale.InvalidExport):
                scale.parse_export(data)
        with patch.object(scale, "MAX_ROWS", 1), self.assertRaises(scale.InvalidExport):
            scale.parse_export(CSV + ROW * 2)

    def test_upload(self):
        app = FastAPI()
        app.include_router(api.router)
        app.dependency_overrides[api.require_auth] = lambda: SimpleNamespace(user_id=42)
        with TestClient(app) as client, patch.object(api, "get_db_context") as db:
            def post(content, **data):
                return client.post("/api/renpho/import", files={"file": ("file.csv", content)}, data=data)
            self.assertEqual(post(CSV + ROW).json()["latest_kg"], 75)
            bad = post(CSV + ROW + ROW.replace(b"75", b"private"), confirm="true")
            self.assertEqual(bad.status_code, 422)
            self.assertNotIn("private", bad.text)
            mixed = b"Profile,Date,Weight(kg)\nA,2025-01-01,75\nB,2025-01-02,80"
            for confirm in ("true", "false"):
                self.assertEqual(post(mixed, confirm=confirm).status_code, 422)
            db.assert_not_called()
            conn = db.return_value.__enter__.return_value
            conn.execute_values.return_value = [(1,)]
            self.assertEqual(post(CSV + ROW, confirm="true").json()["added"], 1)
            self.assertEqual(conn.execute_values.call_args.args[1][0][0], 42)
            conn.commit.assert_called_once()
            conn.execute_values.side_effect = RuntimeError("insert failed")
            with self.assertRaises(RuntimeError):
                post(CSV + ROW, confirm="true")
            conn.rollback.assert_called_once()
            conn.commit.assert_called_once()


if __name__ == "__main__":
    unittest.main()

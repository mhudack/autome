"""Owner isolation, units, and safe cloud errors. No external HTTP."""
from datetime import datetime
import os
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, Mock, patch
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ["DATABASE_URL"] = "postgresql://unused:unused@127.0.0.1:1/unused"
from cryptography.fernet import InvalidToken
from fastapi import FastAPI
from fastapi.testclient import TestClient
from backend.routers import renpho as api
from backend.services import renpho_cloud as cloud


class CloudTests(unittest.TestCase):
    def test_owner_only(self):
        client = Mock(user_id=42)
        client.get_device_info.return_value = {"scale": [
            {"tableName": "unknown"},
            {"tableName": "empty", "userIds": []},
            {"tableName": "family", "userIds": [43]},
            {"tableName": "shared", "userIds": ["43", "42"]},
            {"tableName": "shared", "userIds": [42]},
        ]}
        row = dict(userId="42", weight=75, bodyfat=20, water=60, muscle=42, sinew=55,
                   bone=3, localCreatedAt="2025-03-04 09:00:00")
        client.get_body_composition_measurements.return_value = [
            row, row, dict(row, bUserId="43", weight=99), {"weight": 99}]
        self.assertEqual(cloud._history(client, ZoneInfo("UTC")),
                         [(datetime(2025, 3, 4, 9), 75, 20, 60, 55, 3, 45)])
        client.get_body_composition_measurements.assert_called_once_with("shared", "42", page_size=100)
        client.get_measurements.assert_not_called()
        client.get_body_composition_measurements.return_value = []
        client.get_measurements.return_value = [{"userId": "43"}]
        with self.assertRaises(cloud.CloudError):
            cloud._history(client, ZoneInfo("UTC"))
        client.get_measurements.return_value = [
            dict(row, resistance=100, timeStamp=1735693200000, localCreatedAt=None)]
        self.assertEqual(cloud._history(client, ZoneInfo("America/New_York")),
                         [(datetime(2024, 12, 31, 20), 75, None, None, None, None, None)])

    def test_session_errors_and_reconnect(self):
        class ApiError(Exception):
            pass

        class SessionError(ApiError):
            pass

        client = MagicMock(user_id=42, token="synthetic")
        factory = Mock(return_value=client)
        factory.from_session.return_value = client
        library = SimpleNamespace(RenphoClient=factory, RenphoAPIError=ApiError, RenphoSessionError=SessionError)
        credentials = ("a@example.org", "synthetic-password")
        with patch.dict(sys.modules, {"renpho": library}):
            with self.assertRaisesRegex(cloud.CloudError, "Disconnect"):
                cloud.fetch(credentials, None, "UTC", cloud._account_key(43))
            client.get_device_info.assert_not_called()
            self.assertEqual(client.password, "")
            self.assertEqual(client._transport.session.max_redirects, 0)
            client.get_device_info.side_effect = SessionError("provider secret")
            with self.assertRaisesRegex(cloud.CloudError, "Sign in again") as error:
                cloud.fetch(None, {"token": "synthetic", "user_id": "42"}, "UTC", cloud._account_key(42))
            self.assertNotIn("provider secret", str(error.exception))
            client.login.assert_called_once()
            client.login.side_effect = ApiError("provider secret")
            with self.assertRaisesRegex(cloud.CloudError, "sign-in failed") as error:
                cloud.fetch(credentials, None, "UTC", None)
            self.assertNotIn("provider secret", str(error.exception))

    def test_token_bound_to_user(self):
        ciphertext = cloud._cipher(1).encrypt(b"session")
        with self.assertRaises(InvalidToken):
            cloud._cipher(2).decrypt(ciphertext)

    def test_connect(self):
        app = FastAPI()
        app.include_router(api.router)
        credentials = dict(email="test@example.org", password="synthetic-secret")
        with TestClient(app) as client, patch.object(cloud, "sync") as sync:
            self.assertEqual(client.post("/api/renpho/connect", json=credentials).status_code, 401)
            app.dependency_overrides[api.require_auth] = lambda: SimpleNamespace(user_id=7)
            rejected = client.post("/api/renpho/connect", json=dict(credentials, email=None))
            self.assertEqual(rejected.status_code, 400)
            self.assertNotIn(credentials["password"], rejected.text)
            sync.assert_not_called()
            sync.return_value = dict(count=1, added=1)
            result = client.post("/api/renpho/connect", json=credentials)
            self.assertEqual(result.json(), sync.return_value)
            sync.assert_called_once_with(7, ("test@example.org", "synthetic-secret"))
            sync.side_effect = cloud.CloudError(cloud.RECONNECT)
            result = client.post("/api/renpho/sync")
            self.assertEqual(result.json(), {"detail": cloud.RECONNECT})
            sync.assert_called_with(7, None)


if __name__ == "__main__":
    unittest.main()

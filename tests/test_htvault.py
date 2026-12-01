"""FNAL token exchange regressions with a synthetic Vault HTTP service."""
import json
import unittest

import httpx

from src.backend.htvault import HTVaultClient, HTVaultError


class HTVaultTests(unittest.TestCase):
    def setUp(self):
        self.requests = []
        self.registered = False
        self.store_status = 204
        self.revoke_status = 204
        self.metadata = {
            "credkey": "test-user",
            "oauth2_refresh_token": "synthetic-refresh-token",
        }
        self.client = HTVaultClient(vault_url="https://vault.example.invalid")
        self.client._http.close()
        self.client._http = httpx.Client(transport=httpx.MockTransport(self.handle_request))
        self.addCleanup(self.client._http.close)

    def handle_request(self, request):
        self.requests.append(request)
        if request.url.path.endswith(("/poll", "/device_wait")):
            return httpx.Response(200, json={"auth": {
                "client_token": "synthetic-vault-token", "lease_duration": 600,
                "metadata": self.metadata,
            }})
        self.assertEqual(request.headers["X-Vault-Token"], "synthetic-vault-token")
        if request.url.path.endswith("/revoke-self"):
            return httpx.Response(self.revoke_status)
        self.assertEqual(request.url.path, "/v1/secret/oauth/creds/dune/test-user:default")
        if request.method == "POST":
            self.assertEqual(json.loads(request.content), {
                "server": "dune", "refresh_token": "synthetic-refresh-token",
            })
            self.registered = self.store_status == 204
            return httpx.Response(self.store_status)
        if not self.registered:
            return httpx.Response(404, json={"errors": ["credential not registered"]})
        self.assertEqual(request.url.params["minimum_seconds"], "60")
        return httpx.Response(200, json={"data": {"access_token": "synthetic-access-token"}})

    def poll(self, endpoint="poll"):
        return self.client.poll_once({"endpoint": endpoint, "poll_payload": {
            "client_nonce": "synthetic-nonce",
        }})

    def test_fresh_login_registers_refresh_token_before_minting_access_token(self):
        for endpoint in ("poll", "device_wait"):
            with self.subTest(endpoint=endpoint):
                self.registered = False
                self.requests.clear()
                credentials = self.poll(endpoint)
                self.assertTrue(self.registered, "Login completed before registering the refresh token")
                self.assertEqual(self.client.mint_access_token(
                    credentials["vault_token"], credentials["credkey"]), "synthetic-access-token")
                self.assertEqual(credentials, {
                    "vault_token": "synthetic-vault-token", "credkey": "test-user", "lease_duration": 600,
                })
                self.assertEqual([request.method for request in self.requests], ["POST", "POST", "GET"])

    def test_registration_failure_rejects_login_and_revokes_the_new_vault_token(self):
        self.store_status = 503
        with self.assertRaises(httpx.HTTPStatusError):
            self.poll()
        self.assertTrue(self.requests[-1].url.path.endswith("/auth/token/revoke-self"))

    def test_revocation_failure_does_not_hide_the_registration_error(self):
        self.store_status = 503
        self.revoke_status = 500
        with self.assertRaises(httpx.HTTPStatusError) as error:
            self.poll()
        self.assertEqual(error.exception.response.status_code, 503)

    def test_missing_credential_metadata_rejects_login_and_revokes_token(self):
        for field in ("credkey", "oauth2_refresh_token"):
            with self.subTest(field=field):
                original = self.metadata.pop(field)
                try:
                    with self.assertRaises(HTVaultError):
                        self.poll()
                    self.assertTrue(self.requests[-1].url.path.endswith("/auth/token/revoke-self"))
                finally:
                    self.metadata[field] = original


if __name__ == "__main__":
    unittest.main()

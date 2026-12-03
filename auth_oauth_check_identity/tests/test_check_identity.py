# Part of the OpenEPCIS connector for Odoo. See LICENSE (LGPL-3).
import base64
import json
import re
import time
from unittest.mock import patch
from urllib.parse import parse_qs, urlencode, urlsplit

from odoo.addons.auth_oauth.models.res_users import ResUsers
from odoo.exceptions import AccessDenied
from odoo.tests import HttpCase, new_test_user, tagged

AUTH_ENDPOINT = "https://auth.example.com/realms/demo/protocol/openid-connect/auth"


def _jwt(claims):
    def part(data):
        return base64.urlsafe_b64encode(json.dumps(data).encode()).rstrip(b"=").decode()

    return f"{part({'alg': 'none'})}.{part(claims)}.c2ln"


@tagged("post_install", "-at_install")
class TestOAuthCheckIdentity(HttpCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.provider = cls.env["auth.oauth.provider"].create(
            {
                "name": "Test IdP",
                "client_id": "odoo-test",
                "enabled": True,
                "auth_endpoint": AUTH_ENDPOINT,
                "validation_endpoint": "https://auth.example.com/userinfo",
                "scope": "openid profile email",
                "body": "Sign in with Test IdP",
            }
        )
        # new_test_user sets the password to the login; the tests log in with
        # it, standing in for the provider login that started the session.
        cls.sso_user = new_test_user(cls.env, login="sso-user")
        cls.sso_user.write({"oauth_provider_id": cls.provider.id, "oauth_uid": "sub-sso"})
        cls.other_sso_user = new_test_user(cls.env, login="other-sso")
        cls.other_sso_user.write({"oauth_provider_id": cls.provider.id, "oauth_uid": "sub-other"})
        cls.local_user = new_test_user(cls.env, login="local-user")

    # -- helpers ---------------------------------------------------------------

    def _call_button(self, model, method, ids):
        return self.make_jsonrpc_request(
            "/web/dataset/call_button",
            {"model": model, "method": method, "args": [ids], "kwargs": {}},
        )

    def _api_key_wizard(self, user):
        """What Odoo answers to "New API Key": the key form, or the check."""
        return self._call_button("res.users", "api_key_wizard", [user.id])

    def _start_check(self, user):
        action = self._api_key_wizard(user)
        self.assertEqual(action["res_model"], "res.users.identitycheck")
        wizard = self.env["res.users.identitycheck"].sudo().browse(action["res_id"])
        return wizard, self._call_button(
            "res.users.identitycheck", "action_oauth_reauthenticate", [wizard.id]
        )

    def _come_back(self, redirect_url, token, subject):
        state = parse_qs(urlsplit(redirect_url).query)["state"][0]
        with patch.object(
            ResUsers, "_auth_oauth_validate", return_value={"user_id": subject}
        ) as validate:
            response = self.url_open(
                "/auth_oauth/signin?" + urlencode({"access_token": token, "state": state}),
                allow_redirects=False,
            )
        self.assertEqual(response.status_code, 303)
        return validate, response

    def _identity_confirmed(self, user):
        return self._api_key_wizard(user)["res_model"] == "res.users.apikeys.description"

    # -- tests -----------------------------------------------------------------

    def test_default_method(self):
        Check = self.env["res.users.identitycheck"]
        self.assertEqual(Check.with_user(self.sso_user)._get_default_auth_method(), "oauth")
        self.assertEqual(Check.with_user(self.local_user)._get_default_auth_method(), "password")
        self.provider.enabled = False
        self.assertEqual(Check.with_user(self.sso_user)._get_default_auth_method(), "password")

    def test_redirect_asks_the_provider_for_a_fresh_login(self):
        self.authenticate("sso-user", "sso-user")
        wizard, action = self._start_check(self.sso_user)
        self.assertEqual(wizard.auth_method, "oauth")
        self.assertEqual(action["type"], "ir.actions.act_url")
        parts = urlsplit(action["url"])
        self.assertEqual(f"{parts.scheme}://{parts.netloc}{parts.path}", AUTH_ENDPOINT)
        query = {k: v[0] for k, v in parse_qs(parts.query).items()}
        self.assertEqual(query["client_id"], "odoo-test")
        self.assertEqual(query["prompt"], "login")
        self.assertEqual(query["max_age"], "0")
        self.assertEqual(query["login_hint"], "sso-user")
        self.assertTrue(query["redirect_uri"].endswith("/auth_oauth/signin"))
        self.assertTrue(json.loads(query["state"])["ic"])

    def test_fresh_login_confirms_the_identity(self):
        self.authenticate("sso-user", "sso-user")
        self.assertFalse(self._identity_confirmed(self.sso_user))
        _, action = self._start_check(self.sso_user)
        token = _jwt({"sub": "sub-sso", "auth_time": int(time.time())})
        validate, response = self._come_back(action["url"], token, "sub-sso")
        validate.assert_called_once_with(self.provider.id, token)
        self.assertNotIn("/web/login", response.headers["Location"])
        self.assertTrue(self._identity_confirmed(self.sso_user))

    def test_the_access_token_is_not_stored(self):
        # oauth_access_token is a session token field: writing it would end the
        # user's other sessions.
        self.authenticate("sso-user", "sso-user")
        before = self.sso_user.sudo().oauth_access_token
        _, action = self._start_check(self.sso_user)
        self._come_back(action["url"], _jwt({"auth_time": int(time.time())}), "sub-sso")
        self.sso_user.invalidate_recordset(["oauth_access_token"])
        self.assertEqual(self.sso_user.sudo().oauth_access_token, before)

    def test_a_different_user_at_the_provider_is_refused(self):
        self.authenticate("sso-user", "sso-user")
        _, action = self._start_check(self.sso_user)
        self._come_back(action["url"], _jwt({"auth_time": int(time.time())}), "sub-other")
        self.assertFalse(self._identity_confirmed(self.sso_user))

    def test_an_old_provider_login_is_refused(self):
        self.authenticate("sso-user", "sso-user")
        _, action = self._start_check(self.sso_user)
        token = _jwt({"auth_time": int(time.time()) - 3600})
        self._come_back(action["url"], token, "sub-sso")
        self.assertFalse(self._identity_confirmed(self.sso_user))

    def test_a_token_without_auth_time_is_trusted_to_prompt_login(self):
        self.authenticate("sso-user", "sso-user")
        _, action = self._start_check(self.sso_user)
        self._come_back(action["url"], "opaque-token", "sub-sso")
        self.assertTrue(self._identity_confirmed(self.sso_user))

    def test_a_forged_state_is_refused(self):
        self.authenticate("sso-user", "sso-user")
        _, action = self._start_check(self.sso_user)
        query = parse_qs(urlsplit(action["url"]).query)
        state = json.loads(query["state"][0])
        state["ic"] = "guessed"
        forged = action["url"].split("?")[0] + "?" + urlencode({"state": json.dumps(state)})
        self._come_back(forged, _jwt({"auth_time": int(time.time())}), "sub-sso")
        self.assertFalse(self._identity_confirmed(self.sso_user))

    def test_the_pending_check_is_used_once(self):
        self.authenticate("sso-user", "sso-user")
        _, action = self._start_check(self.sso_user)
        token = _jwt({"auth_time": int(time.time())})
        self._come_back(action["url"], token, "sub-other")  # fails, consumes it
        self._come_back(action["url"], token, "sub-sso")  # replay
        self.assertFalse(self._identity_confirmed(self.sso_user))

    def test_password_users_are_unchanged(self):
        self.authenticate("local-user", "local-user")
        action = self._api_key_wizard(self.local_user)
        wizard = self.env["res.users.identitycheck"].sudo().browse(action["res_id"])
        self.assertEqual(wizard.auth_method, "password")

    def test_the_return_url_stays_on_this_site(self):
        self.authenticate("sso-user", "sso-user")
        _, action = self._start_check(self.sso_user)
        query = parse_qs(urlsplit(action["url"]).query)
        state = json.loads(query["state"][0])
        state["r"] = "https%3A%2F%2Fevil.example.com%2F"
        url = action["url"].split("?")[0] + "?" + urlencode({"state": json.dumps(state)})
        _, response = self._come_back(url, _jwt({"auth_time": int(time.time())}), "sub-sso")
        self.assertNotIn("evil.example.com", response.headers["Location"])

    # -- carrying on after the round trip ----------------------------------------

    def _resume(self):
        return self.make_jsonrpc_request("/auth_oauth/check_identity/resume")

    def _session_flag(self):
        info = self.make_jsonrpc_request("/web/session/get_session_info")
        return bool(info.get("auth_oauth_check_identity_resume"))

    def test_the_protected_action_carries_on_once(self):
        self.authenticate("sso-user", "sso-user")
        _, action = self._start_check(self.sso_user)
        self.assertFalse(self._session_flag())
        self._come_back(action["url"], _jwt({"auth_time": int(time.time())}), "sub-sso")
        self.assertTrue(self._session_flag())
        resumed = self._resume()
        self.assertEqual(resumed["res_model"], "res.users.apikeys.description")
        self.assertFalse(self._session_flag())
        self.assertFalse(self._resume())

    def test_nothing_carries_on_after_a_refused_check(self):
        self.authenticate("sso-user", "sso-user")
        _, action = self._start_check(self.sso_user)
        self._come_back(action["url"], _jwt({"auth_time": int(time.time())}), "sub-other")
        self.assertFalse(self._session_flag())
        self.assertFalse(self._resume())

    # -- a login through the provider counts --------------------------------------

    def _provider_login(self, user, outcome):
        state = json.dumps({"d": self.env.cr.dbname, "p": self.provider.id, "r": "%2Fodoo"})
        with patch.object(ResUsers, "auth_oauth", **outcome):
            return self.url_open(
                "/auth_oauth/signin?" + urlencode({"access_token": "tok", "state": state}),
                allow_redirects=False,
            )

    def test_a_provider_login_counts_as_confirmation(self):
        self.sso_user.sudo().oauth_access_token = "tok"
        self._provider_login(
            self.sso_user, {"return_value": (self.env.cr.dbname, "sso-user", "tok")}
        )
        self.assertTrue(self._identity_confirmed(self.sso_user))

    def test_a_failed_provider_login_does_not_count(self):
        self.authenticate("sso-user", "sso-user")
        response = self._provider_login(self.sso_user, {"side_effect": AccessDenied()})
        self.assertIn("oauth_error", response.headers["Location"])
        self.assertFalse(self._identity_confirmed(self.sso_user))

    def test_the_web_client_ships_the_resume_service(self):
        self.authenticate("sso-user", "sso-user")
        page = self.url_open("/odoo").text
        bundles = re.findall(r'src="(/web/assets/[^"]*web\.assets_web[^"]*\.js)"', page)
        self.assertTrue(bundles, "no backend JS bundle on /odoo")
        js = "".join(self.url_open(url).text for url in bundles)
        self.assertIn("auth_oauth_check_identity_resume", js)
        self.assertIn("/auth_oauth/check_identity/resume", js)

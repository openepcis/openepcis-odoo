# Part of the OpenEPCIS connector for Odoo. See LICENSE (LGPL-3).
import base64
import binascii
import hmac
import json
import logging
import time
from urllib.parse import unquote_plus, urlsplit

from odoo import SUPERUSER_ID, http
from odoo.addons.auth_oauth.controllers.main import OAuthController
from odoo.http import request

from ..models.res_users_identitycheck import PENDING_KEY, PENDING_TTL, RESUME_KEY

# Odoo's own window: check_identity accepts a confirmation this recent.
IDENTITY_WINDOW = 10 * 60

_logger = logging.getLogger(__name__)

# Tolerated difference between the provider's clock and Odoo's.
CLOCK_SKEW = 60


def _jwt_claims(token):
    """The payload of a JWT access token, or None if it is not one.

    Not a validation: the token has just been checked by the provider's
    validation endpoint. This only reads auth_time from it.
    """
    parts = (token or "").split(".")
    if len(parts) != 3:
        return None
    payload = parts[1] + "=" * (-len(parts[1]) % 4)
    try:
        claims = json.loads(base64.urlsafe_b64decode(payload))
    except (binascii.Error, ValueError):
        return None
    return claims if isinstance(claims, dict) else None


class OAuthCheckIdentity(OAuthController):
    @http.route()
    def signin(self, **kw):
        state = self._identity_check_state(kw)
        if state is None:
            # A normal login, or the first leg that turns the URL fragment
            # into query parameters: auth_oauth handles both.
            response = super().signin(**kw)
            self._count_login_as_identity_check(kw, response)
            return response
        confirmed = self._confirm_identity(state, kw.get("access_token"))
        target = self._safe_return_url(state)
        if not confirmed:
            _logger.info("OAuth identity check failed for uid %s", request.session.uid)
        response = request.redirect(target, 303)
        response.autocorrect_location_header = False
        return response

    @staticmethod
    def _count_login_as_identity_check(kw, response):
        """A login through the provider has just authenticated the user.

        Asking them to confirm their identity again a minute later protects
        nothing, so the login counts as a confirmation for Odoo's usual window,
        as a password typed into the check would.
        """
        if not kw.get("access_token") or response.status_code not in (302, 303):
            return
        if "oauth_error" in (response.headers.get("Location") or ""):
            return
        if request.session.uid:
            request.session["identity-check-last"] = time.time()

    @http.route("/auth_oauth/check_identity/resume", type="json", auth="user")
    def check_identity_resume(self):
        """Run the action the identity check stood in front of, once.

        Called by the web client after the round trip to the provider. Returns
        the action to open, or False.
        """
        pending = request.session.pop(RESUME_KEY, None)
        now = time.time()
        if not pending or now - pending.get("at", 0) > PENDING_TTL:
            return False
        if request.session.get("identity-check-last", 0) <= now - IDENTITY_WINDOW:
            return False
        wizard = request.env["res.users.identitycheck"].sudo().browse(pending.get("wizard"))
        if not wizard.exists() or wizard.create_uid.id != request.session.uid:
            return False
        ctx, model, ids, method, args, kwargs = json.loads(wizard.request)
        target = getattr(request.env(context=ctx)[model].browse(ids), method)
        # Only what Odoo itself put behind the check, as run_check does.
        if not getattr(target, "__has_check_identity", False):
            return False
        result = target(*args, **kwargs)
        return result if isinstance(result, dict) else False

    @staticmethod
    def _identity_check_state(kw):
        if not kw.get("access_token") or not kw.get("state"):
            return None
        try:
            state = json.loads(kw["state"])
        except ValueError:
            return None
        if not isinstance(state, dict) or not state.get("ic"):
            return None
        return state

    def _confirm_identity(self, state, access_token):
        pending = request.session.pop(PENDING_KEY, None)
        uid = request.session.uid
        if not pending or not uid or not request.db or pending.get("uid") != uid:
            return False
        if not hmac.compare_digest(str(pending.get("nonce")), str(state.get("ic"))):
            return False
        if time.time() - pending.get("started", 0) > PENDING_TTL:
            return False
        if state.get("d") != request.session.db or state.get("p") != pending.get("provider"):
            return False

        env = request.env(user=SUPERUSER_ID)
        user = env["res.users"].browse(uid).exists()
        provider = user.oauth_provider_id
        if not user or provider.id != pending["provider"] or not user.oauth_uid:
            return False
        try:
            validation = env["res.users"]._auth_oauth_validate(provider.id, access_token)
        except Exception:
            _logger.info("OAuth identity check: the provider rejected the token")
            return False
        # The provider must have signed in this very user, not just anyone.
        if str(validation.get("user_id")) != str(user.oauth_uid):
            return False
        # Where the token says when the user last authenticated, that must be
        # now. Providers that omit it are trusted to honour prompt=login.
        claims = _jwt_claims(access_token) or {}
        auth_time = claims.get("auth_time")
        if auth_time is not None:
            try:
                auth_time = int(auth_time)
            except (TypeError, ValueError):
                return False
            if auth_time < pending["started"] - CLOCK_SKEW:
                return False
        # Deliberately not written: oauth_access_token. It is a session token
        # field, and changing it would end the user's other sessions.
        request.session["identity-check-last"] = time.time()
        request.session[RESUME_KEY] = {"wizard": pending.get("wizard"), "at": int(time.time())}
        return True

    @staticmethod
    def _safe_return_url(state):
        url_root = request.httprequest.url_root
        target = unquote_plus(state.get("r") or "")
        root, parts = urlsplit(url_root), urlsplit(target)
        if target and (parts.scheme, parts.netloc) == (root.scheme, root.netloc):
            return target
        return url_root + "odoo"

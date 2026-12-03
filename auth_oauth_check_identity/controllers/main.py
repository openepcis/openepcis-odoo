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

from ..models.res_users_identitycheck import PENDING_KEY, PENDING_TTL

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
            return super().signin(**kw)
        confirmed = self._confirm_identity(state, kw.get("access_token"))
        target = self._safe_return_url(state)
        if not confirmed:
            _logger.info("OAuth identity check failed for uid %s", request.session.uid)
        response = request.redirect(target, 303)
        response.autocorrect_location_header = False
        return response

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
        return True

    @staticmethod
    def _safe_return_url(state):
        url_root = request.httprequest.url_root
        target = unquote_plus(state.get("r") or "")
        root, parts = urlsplit(url_root), urlsplit(target)
        if target and (parts.scheme, parts.netloc) == (root.scheme, root.netloc):
            return target
        return url_root + "odoo"

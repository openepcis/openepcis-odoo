# Part of the OpenEPCIS connector for Odoo. See LICENSE (LGPL-3).
import json
import secrets
import time
from urllib.parse import quote_plus, urlencode, urlsplit

from odoo import _, api, fields, models
from odoo.exceptions import UserError
from odoo.http import request

# Where a pending re-authentication waits in the HTTP session until the
# provider sends the user back to /auth_oauth/signin.
PENDING_KEY = "auth_oauth_check_identity"
# After a successful round trip: the wizard whose action the web client
# carries on with, once it has loaded again.
RESUME_KEY = "auth_oauth_check_identity_resume"
# How long the round trip to the provider may take.
PENDING_TTL = 10 * 60


class IdentityCheckOAuth(models.TransientModel):
    _inherit = "res.users.identitycheck"

    auth_method = fields.Selection(selection_add=[("oauth", "Single sign-on")])
    oauth_provider_name = fields.Char(compute="_compute_oauth_provider_name")

    @api.model
    def _oauth_provider(self, user):
        """The enabled provider this user signs in with, or an empty recordset."""
        user = user.sudo()
        provider = user.oauth_provider_id
        if provider and provider.enabled and user.oauth_uid:
            return provider
        return provider.browse()

    @api.model
    def _get_default_auth_method(self):
        if self._oauth_provider(self.env.user):
            return "oauth"
        return super()._get_default_auth_method()

    @api.depends("auth_method")
    def _compute_oauth_provider_name(self):
        name = self._oauth_provider(self.env.user).name or False
        for wizard in self:
            wizard.oauth_provider_name = name

    def _check_identity(self):
        if self.auth_method == "oauth":
            # The identity is confirmed by the provider round trip, not by
            # anything submitted with this wizard.
            raise UserError(
                _("Sign in again with %s to confirm your identity.", self.oauth_provider_name)
            )
        return super()._check_identity()

    def action_use_password(self):
        # Same name and behaviour as in auth_passkey, so both can be installed.
        self.ensure_one()
        self.auth_method = "password"
        self.password = ""
        return {
            "type": "ir.actions.act_window",
            "res_model": "res.users.identitycheck",
            "res_id": self.id,
            "name": _("Security Control"),
            "target": "new",
            "views": [(False, "form")],
        }

    def action_oauth_reauthenticate(self):
        """Send the user to their provider, asking it for a fresh login."""
        self.ensure_one()
        if not request:
            raise UserError(_("This method can only be accessed over HTTP"))
        provider = self._oauth_provider(self.env.user)
        if not provider:
            raise UserError(_("You do not sign in through a single sign-on provider."))

        nonce = secrets.token_urlsafe(32)
        request.session[PENDING_KEY] = {
            "uid": self.env.uid,
            "wizard": self.id,
            "provider": provider.id,
            "nonce": nonce,
            "started": int(time.time()),
        }
        url_root = request.httprequest.url_root
        state = {
            "d": request.session.db,
            "p": provider.id,
            "r": quote_plus(self._return_url(url_root)),
            # Marks this as an identity check rather than a login.
            "ic": nonce,
        }
        params = {
            "response_type": "token",
            "client_id": provider.client_id,
            # The redirect URI already registered with the provider for login.
            "redirect_uri": url_root + "auth_oauth/signin",
            "scope": provider.scope,
            "state": json.dumps(state),
            # OpenID Connect: authenticate the user again, whatever session
            # the provider still holds.
            "prompt": "login",
            "max_age": "0",
            "login_hint": self.env.user.login,
        }
        separator = "&" if "?" in provider.auth_endpoint else "?"
        return {
            "type": "ir.actions.act_url",
            "url": provider.auth_endpoint + separator + urlencode(params),
            "target": "self",
        }

    @api.model
    def _return_url(self, url_root):
        """The page the user was on, so they come back to it. Same origin only."""
        referrer = request.httprequest.referrer or ""
        root = urlsplit(url_root)
        parts = urlsplit(referrer)
        if referrer and (parts.scheme, parts.netloc) == (root.scheme, root.netloc):
            return referrer
        return url_root + "odoo"

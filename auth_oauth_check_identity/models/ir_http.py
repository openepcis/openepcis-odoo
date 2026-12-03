# Part of the OpenEPCIS connector for Odoo. See LICENSE (LGPL-3).
from odoo import models
from odoo.http import request

from .res_users_identitycheck import RESUME_KEY


class IrHttp(models.AbstractModel):
    _inherit = "ir.http"

    def session_info(self):
        info = super().session_info()
        # Tells the web client that an identity check just succeeded and the
        # action it was protecting is waiting (static/src/resume_service.js).
        # A flag here rather than a request on every page load.
        if request and request.session.get(RESUME_KEY):
            info["auth_oauth_check_identity_resume"] = True
        return info

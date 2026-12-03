/** @odoo-module **/
// Part of the OpenEPCIS connector for Odoo. See LICENSE (LGPL-3).
//
// After "Sign in again" the provider sends the user back to a fresh page, so
// the dialog that asked for the identity check is gone. The server keeps the
// protected action waiting and says so in the session info; this service runs
// it once the web client is up, so the user lands where they wanted to go.
import { registry } from "@web/core/registry";
import { rpc } from "@web/core/network/rpc";
import { session } from "@web/session";

export const checkIdentityResumeService = {
    dependencies: ["action"],
    start(env, { action }) {
        if (!session.auth_oauth_check_identity_resume) {
            return;
        }
        env.bus.addEventListener(
            "WEB_CLIENT_READY",
            async () => {
                const result = await rpc("/auth_oauth/check_identity/resume");
                if (result) {
                    await action.doAction(result);
                }
            },
            { once: true }
        );
    },
};

registry.category("services").add("auth_oauth_check_identity_resume", checkIdentityResumeService);

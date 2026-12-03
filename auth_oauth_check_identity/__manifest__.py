# Part of the OpenEPCIS connector for Odoo. See LICENSE (LGPL-3).
{
    "name": "OAuth: confirm your identity by signing in again",
    "summary": "Single sign-on users pass Odoo's security check by signing in "
    "again at their provider, instead of with a password they do not have",
    "description": """
Some actions in Odoo first ask the user to confirm their identity: creating an
API key, changing the password, revoking devices. Odoo asks for the password.
Users who sign in through an OAuth/OpenID provider (auth_oauth) usually have no
Odoo password, so they cannot get past that check at all.

auth_passkey already plugs into the same check with a second method. This addon
adds one for auth_oauth: the user signs in again at their provider, which is
asked to require a fresh login (prompt=login, max_age=0). After that, Odoo
treats the identity as confirmed for its usual ten minutes.

Users who log in with a password see no change.
""",
    "author": "benelog GmbH & Co. KG",
    "website": "https://openepcis.io",
    "category": "Hidden/Tools",
    "version": "18.0.1.0.0",
    "license": "LGPL-3",
    "depends": ["auth_oauth"],
    "data": ["views/res_users_identitycheck_views.xml"],
    "installable": True,
}

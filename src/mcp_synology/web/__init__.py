"""Serving over streamable HTTP, for a remote MCP client such as a claude.ai custom connector.

`serve --transport http` runs the same server as stdio behind a web app: `settings.py` reads its
environment variables, `oauth.py` is the single-owner sign-in layer (OAuth 2.1 with PKCE, the
owner's passphrase on `/login`), `pages.py` draws the sign-in page and `app.py` puts the app
together and runs it. Stdio is unchanged: nothing here is imported unless HTTP is chosen.
"""

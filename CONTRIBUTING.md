# Contributing

Thanks for helping the Yanxu Story plugins.

1. Open an issue for behavior changes; plugin IDs and manifest permissions are public
   contracts.
2. Add a focused failing test before changing a rule (thresholds, retry, cache, HTML).
3. Run `pytest` and `ruff check .`.
4. Keep the plugin read-only: it may call the Command Code account API and render its own
   page, and must never touch notes, the story database, or other plugins' storage.
5. Never commit a publisher private key. `scripts/pack_plugin.py keygen` writes one with
   0600 permissions; add it to `keys/` (ignored) and keep it out of Git.
6. A permission addition is a breaking change for reviewers: explain why the old
   permission set is insufficient in the PR.

Release tags are signed in CI through `PLUGIN_SIGNING_KEY`; maintainers publish the
resulting `.yxplugin` files and their SHA-256 checksums.

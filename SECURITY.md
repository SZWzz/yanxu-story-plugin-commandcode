# Security

## Reporting

Open a private security advisory on the repository, or contact the maintainers listed in
the marketplace entry. Do not open a public issue for a vulnerability.

## Plugin model

Yanxu Story verifies the package signature, installs dependencies offline, and runs each
plugin in a sandboxed subprocess. Plugins declare permissions in `manifest.json`; the
host enforces them.

This plugin (`commandcode_quota`) requests `log`, `network`, `storage`, `ui:pages`:

- **Network**: it calls only the Command Code account API (`https://api.commandcode.ai`
  by default, or a `base_url` the author sets in its own credential file), with the
  author's API key as `Authorization: Bearer …`. No other host is contacted.
- **Notes / story data**: it requests neither `notes:read` nor `story:read`; it cannot
  see manuscripts, notes, or the story database.
- **Storage**: the API key is read from `provider.credential` (when the host offers it),
  an environment variable, or `<private storage>/credentials.json` (0600). The file lives
  in the plugin's private directory, outside any project vault, backup or export.
- **Page**: server-rendered HTML inside the host's sandboxed iframe. The key never
  reaches the page, the `/dashboard` JSON, the snapshot on disk, or the logs. The page
  posts only the host's whitelisted `get_theme` action and loads nothing from the
  network.

A package signing key leak requires revoking the fingerprint in the host trust store and
shipping a new release. Never commit a private key.

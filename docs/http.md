# Serving over HTTP for a remote connector

This document describes how mcp-synology is deployed as a remote MCP connector: a Docker container, a Tailscale sidecar that publishes the server through Funnel, and an owner sign-in page in front of every tool. The stdio transport for local clients remains unchanged.

## 1. What the HTTP transport provides

- `mcp-synology serve --transport http`, which serves streamable HTTP at `/mcp` (stateless, JSON replies) together with a liveness route at `/healthz`.
- An OAuth 2.1 sign-in layer for a single owner, which comprises dynamic client registration restricted to the Claude callback addresses, loopback addresses for local testing, and the addresses that the owner adds (section 7), PKCE, an owner passphrase stored only as an scrypt hash, tokens bound to the `/mcp` resource and kept on disk only as SHA-256 hashes, rotating refresh tokens with reuse detection (except for Google, see section 7), a lockout after repeated wrong passphrases, and an audit log.
- A Host check that answers 421 to any request addressed to a name other than the public host or localhost.
- `mcp-synology hash-password`, which produces the value of `OWNER_PASSWORD_HASH`.
- Conservative defaults for remote use: `delete_files`, `restore_from_recycle_bin`, `upload_file` and `download_file`, Container Manager's `delete_container`, `delete_project`, `delete_image`, `delete_container_image`, `delete_unused_images`, `delete_image_registry`, `delete_container_network` and `delete_container_project`, and Package Center's `install_package`, `uninstall_package`, `add_package_source` and `delete_package_source` are withheld over HTTP whatever the configuration permits, and the shipped `config.yaml` enables File Station alone, at the `read` level. The server instructions tell Claude which tools are withheld, therefore Claude reports such a tool as disabled by the owner rather than as unsupported.
- File contents over the connection: `read_file_content` is served at the `read` level and returns the exact bytes of one file, up to 10 MiB, so that Claude can read a document or hand it over in the chat. As such, whoever signs in to this server can retrieve every file that the DSM account can open, which is a further reason to restrict that account to the folders concerned. The tool is turned off by naming `read_file_content` in `HTTP_WITHHELD_TOOLS`, along with every other tool that should remain withheld, since the variable replaces the default list (section 7).
- `deploy/http/`: a Dockerfile, a Compose file with the Tailscale sidecar, the Funnel entry (`tailscale/serve.json`, port 8767), `env.example`, `tailscale.env.example` and `config.yaml`.

## 2. A dedicated DSM account with the least privilege

The server signs in to DSM with its own account, rather than with the account of the owner, in order that DSM itself, in addition to the server, limits the reach of the connector.

1. In DSM, open **Control Panel > User & Group > Create** and create a user such as `mcp-files` with a long random password. The user belongs to the `users` group only, never to `administrators`.
2. In the **Assign shared folders permissions** step, grant **Read only** on each shared folder that Claude should be able to browse, and **No access** on all remaining folders. A later move to `permission: write` additionally requires **Read/Write** on the folders concerned.
3. In the **Assign application permissions** step, allow **File Station** and deny every other application, including SMB, AFP, FTP, rsync and the DSM desktop.
4. Two-factor authentication is preferably left disabled for this account, since the password never leaves the container; where 2FA is required, `SYNOLOGY_DEVICE_ID` carries the device token.

## 3. Preparing the folder on the Docker host

The repository is cloned on the Docker host, since the image is built from the repository root, after which the following files are created in `deploy/http/`, beside `docker-compose.yml`:

```
cd mcp-synology/deploy/http
cp env.example .env && chmod 600 .env
cp tailscale.env.example tailscale.env && chmod 600 tailscale.env
mkdir -p data
```

- **`.env`** receives the DSM connection (`SYNOLOGY_HOST` as the LAN address of the DSM machine, `SYNOLOGY_PORT=5001`, `SYNOLOGY_HTTPS=true`, `SYNOLOGY_USERNAME`, `SYNOLOGY_PASSWORD`), the public name (`OAUTH_ISSUER_URL=https://synology-mcp.<tailnet>.ts.net` and `PUBLIC_HOSTS=synology-mcp.<tailnet>.ts.net`) and `OWNER_PASSWORD_HASH`.
- **`tailscale.env`** receives a one-time, non-ephemeral auth key (`TS_AUTHKEY`) from the Tailscale admin console. The new node also requires the Funnel attribute in the tailnet policy.
- **`config.yaml`** sets the modules and their permission levels. Since DSM usually presents a self-signed certificate, the fingerprint of this certificate is entered as `connection.tls_fingerprint`; `docs/https.md` gives the command that prints the fingerprint on the NAS.
- **`data/`** keeps the sign-in state and the audit log. The folder must be writable by the user that the container runs as (`PUID:PGID` in the environment, 1026:100 by default), for example with `sudo chown 1026:100 data`.

The passphrase hash is produced once the image exists, and the output line is copied into `OWNER_PASSWORD_HASH`:

```
sudo docker compose -p synology-mcp build synology-mcp
sudo docker run --rm -it --network none synology-mcp:latest mcp-synology hash-password
```

The passphrase must contain at least 16 characters.

## 4. Starting the containers

```
sudo docker compose -p synology-mcp up -d
sudo docker compose -p synology-mcp ps
curl -s http://127.0.0.1:8767/healthz
```

A healthy start answers `ok`. The server refuses to start, with one `Configuration error` line per problem, when the sign-in settings are incomplete, when the issuer host is missing from `PUBLIC_HOSTS`, or when `data/` cannot be written. As such, a public listener without the sign-in layer cannot be started by mistake. The logs are available through `sudo docker compose -p synology-mcp logs synology-mcp`.

## 5. Funnel

The sidecar joins the tailnet as `synology-mcp` and applies `tailscale/serve.json`, which publishes port 443 through Funnel and forwards every request to `127.0.0.1:8767` inside the shared network namespace. Funnel is confirmed from outside the tailnet with the following request, which should answer 401 together with a `WWW-Authenticate` header that names the metadata address:

```
curl -si -X POST https://synology-mcp.<tailnet>.ts.net/mcp | head -5
```

## 6. Adding the connector in Claude

1. In Claude, open **Settings > Connectors > Add custom connector**, enter a name such as `Synology NAS` and the address `https://synology-mcp.<tailnet>.ts.net/mcp`, and leave the OAuth client fields empty.
2. Select **Connect**. The browser opens the sign-in page of the server, which names the requesting client and the access that the connection receives.
3. Enter the owner passphrase and select **Allow**. Claude then lists the File Station tools that the configuration permits.

## 7. Adding ChatGPT and Gemini

Other clients are added through `OAUTH_EXTRA_REDIRECT_URIS` in `.env`, as a comma-separated list that names only the clients in use:

| Client | Entry |
|---|---|
| ChatGPT | `https://chatgpt.com/connector/oauth/*` |
| Gemini app | `https://oauth-redirect.googleusercontent.com/r/*,https://oauth-redirect.googleusercontent.com/a/*` |
| Antigravity CLI | `https://antigravity.google/oauth-callback` |

An https entry that ends in `/*` allows every callback below that path, since ChatGPT and Google append an identifier that is not known in advance. Refresh tokens rotate for every client except Google, whose account linking requires a token that never changes. Gemini CLI uses a loopback callback, which is already allowed.

The server has a single scope, therefore every client receives all the tools that the instance serves. As such, a second instance with its own folder, DSM account, `config.yaml` and public name is recommended when these clients should receive less access than Claude.

## 8. Widening the access later

- **Write operations** (create folder, rename, copy, move) require `permission: write` in `config.yaml`, Read/Write permission for the DSM account on the folders concerned, and a restart with `sudo docker compose -p synology-mcp up -d`.
- **Deleting and restoring** additionally require `HTTP_WITHHELD_TOOLS` in `.env`. The variable replaces the whole default list, therefore every tool that should remain withheld must be named, for example `HTTP_WITHHELD_TOOLS=upload_file,download_file,delete_container,delete_project,delete_image,delete_container_image,delete_unused_images,delete_image_registry,delete_container_network,delete_container_project,install_package,uninstall_package,add_package_source,delete_package_source`; the value `none` withholds nothing. At startup, the server logs a warning that names each tool of the default list that is nevertheless served, which also reveals a list written before a later version extended the defaults.
- **Larger files in a reply** require `read_content_max_bytes` under the settings of `filestation` in `config.yaml`. The container keeps each file in its `/tmp` (16 MiB) and in memory (`mem_limit`) while it is sent, therefore both values in `docker-compose.yml` must be raised together with the setting.
- **Container Manager and Package Center** are disabled in the shipped `config.yaml`, since both answer only a DSM administrator, whereas the account of section 2 deliberately is not one. Enabling either module requires `SYNOLOGY_USERNAME` to name an administrator, and the owner should consider the consequences beforehand:
  - DSM no longer limits the connector to selected folders. File Station, when enabled on the same connection, reaches every shared folder that this administrator can open, and only the settings of this server restrict the remaining operations.
  - At `permission: write`, a remote client can stop, restart and rebuild containers and projects, pull images, stop packages and update packages. The container of this server, the Tailscale sidecar, their project and the Container Manager package itself are refused for stopping, since nothing could start them again remotely.
  - Two modules exist for each of the two packages: `containermanager` and `packagecenter`, which belong to this fork, and `containers` and `packages`, which come from the original project. Since some of their tools share the same names, the server refuses a configuration that enables both modules of a pair. Furthermore, the protection of the server's own container described above applies to this fork's two modules alone, therefore `containers` and `packages` should not be enabled at `permission: write` on a server that itself runs in Container Manager.
  - A separate administrator account for this purpose, `permission: read`, and a disabled `filestation` module on the same connection are recommended.
- **Revoking every connection** is achieved by stopping the container and deleting `data/oauth-state.json`, after which each client must pass the sign-in page again. A new passphrase hash in `.env` also invalidates any sign-in page that is still open.

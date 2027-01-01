<!-- Modified for Molnheim. -->
# Installation

Molnheim supports container deployments only. The panel runs in a Linux container and connects to KVM hosts through libvirt.

## Docker

Follow [Get started](../README.md#get-started) in the readme. It builds the image from the source, answers on `127.0.0.1:8080` and uses SQLite. No Python is needed on the Docker host.

For a guided installation, run `./install.sh` in the checkout. It checks Docker, asks for the host name and port, offers folders instead of volumes, and waits until the panel answers. It keeps an existing `.env`.

## The ready-made image

`compose.image.yml` runs the published image instead of building one. The [readme](../README.md#with-the-ready-made-image) has the commands. It uses the same volumes and the same `.env` as a build from the source, so an installation can change from one to the other under the same project name.

| Tag | What it is |
| --- | --- |
| `ghcr.io/cinqore/molnheim:0.1` | The newest build of version 0.1, which the file uses |
| `ghcr.io/cinqore/molnheim:latest` | The newest build of any version |
| `ghcr.io/cinqore/molnheim:sha-COMMIT` | One build, which never changes |

To stay on one build, or to use the image of a fork, set `MOLNHEIM_IMAGE` in `.env`. Administration shows at the foot of its menu which build runs.

If `docker compose pull` answers `denied` or `unauthorized`, the image is not public. Sign in first with `docker login ghcr.io`, your GitHub name and a token that may read packages.

## Without internet access

The [readme](../README.md#without-internet-access) has the steps. They work with Docker Compose and with Podman; use the same one for as long as the installation lives. On Synology DSM, install Container Manager and use `/volume1/docker/molnheim` in place of `/opt/molnheim`.

The settings are in `/opt/molnheim/.env`, as plain `KEY=value` lines without quotes. Run `sh /opt/molnheim/update.sh` after a change.

`update.sh` says from which version to which it updates. When the image is the one that runs already and `.env` is unchanged, it stops and changes nothing: run `install.sh` of the new bundle again and read its message, or start the same version anew with `update.sh --again`.

| To | Do this |
| --- | --- |
| Open the panel by another name | Add it to `MOLNHEIM_ALLOWED_HOSTS`, and with `https://` and the port to `MOLNHEIM_CSRF_TRUSTED_ORIGINS` |
| Use another port | Set `MOLNHEIM_HTTPS_PORT`, and the same port in `MOLNHEIM_CSRF_TRUSTED_ORIGINS` |
| Use your own certificate | Put `molnheim.crt` and `molnheim.key` in `config/tls/` |
| Trust your own CA | Put its certificate in `config/ca/`, one `.crt` file for each |
| Choose Docker or Podman | Set `MOLNHEIM_ENGINE` to `docker` or `podman`, where both are installed |

After your first sign-in, change the password, clear `MOLNHEIM_ADMIN_PASSWORD` in `.env` and run `update.sh` again. Protect `.env`, its copies and the `backups` folder like passwords.

If an update does not start, `update.sh` goes back to the version before where the database allows it. Otherwise [go back by hand](upgrading.md#going-back-without-internet-access). [All settings of the kit](configuration.md#air-gapped-installations).

## Diagnostics

Run `docker compose exec molnheim molnheim doctor` from the Compose directory. For an offline installation use `docker exec molnheim molnheim doctor` or `podman exec molnheim molnheim doctor`.

Startup checks the effective environment, storage mounts and free space before changing ownership. Each mount needs at least 64 MiB free. After provisioning, the doctor checks the panel user's directory permissions, configured private keys and Django configuration. It prints the image version and build revision. Published builds and the guided installer supply the revision. For manual builds, export `MOLNHEIM_REVISION=$(git rev-parse --short HEAD)` before building or the revision may show as `unknown`.

If startup fails, check `docker compose logs --tail=80 molnheim`. Keep logs private. See [backups](backups.md) for the backup, verification and restore commands.

## First login

On a new installation, get the one-time token from the Docker host.

```bash
docker compose exec molnheim cat config/setup_token
```

Open the panel and choose an administrator name and password. Leave the optional KVM address blank to add a host later. The wizard requires a trusted SSH host key and working login to register a host. Follow [SSH setup](compute-nodes.md) to finish connecting them.

After setup, sign in with the new account. The token is removed. Run `docker compose restart molnheim` to load the hostname and time zone saved in `config/setup.json`. Values explicitly set in `.env` take precedence.

Existing databases keep their users. Older installations with a generated initial password can still read it with `docker compose exec molnheim cat config/admin_password` until the first password change. Setting `MOLNHEIM_ADMIN_PASSWORD` before the first startup skips the wizard. Remove that variable and recreate the container after provisioning.

### Lost password

Run `docker compose exec -u www-data molnheim venv/bin/python manage.py changepassword admin`. Substitute your administrator name.

## Configuration

Create or edit `.env` beside your Compose file and run `docker compose up -d --wait` to recreate the service. Keep the file private and back it up separately.

| Setting | Purpose |
| --- | --- |
| `MOLNHEIM_LISTEN` | Host interface. The example uses loopback. |
| `MOLNHEIM_PORT` | HTTP port on the Docker host. |
| `MOLNHEIM_HOSTNAME` | DNS name or IPv4 address used by the browser, without a scheme or port. |
| `MOLNHEIM_TIMEZONE` | IANA time zone, such as `Europe/Stockholm`. |
| `MOLNHEIM_HTTPS` | Enable only behind a [TLS reverse proxy](configuration.md#https-and-reverse-proxy). This does not provision certificates. |
| `MOLNHEIM_BACKUPS_ENABLED` | Enable or disable the daily panel backup. VM backup schedules are separate. |

For a remote deployment, keep loopback and use an SSH tunnel or reverse proxy. For direct access on a trusted network, set the listen address to the server's LAN IP and set the hostname to the address used in the browser. Plain HTTP does not encrypt credentials.

Copy selected settings from [the advanced example](../.env.advanced.example) into `.env` for PostgreSQL, LDAP, SMTP, SSH hosts and other options. Select the database before first startup; with more than about 50 hosts or 1,000 VMs choose [PostgreSQL](large-environments.md). Changing the database settings does not migrate existing data.

## Storage

Standard Compose uses five named volumes. Set any of these variables in the project’s private `.env` before starting. A directory takes precedence over the corresponding Docker volume. Unset both to use the project default.

| Contents | Host directory | Docker volume name | Container path |
| --- | --- | --- | --- |
| SSH, TLS, CA, PKI, secret key, node ID and setup | `MOLNHEIM_CONFIG_DIR` | `MOLNHEIM_CONFIG_VOLUME` | `/srv/molnheim/config` |
| SQLite database and journals | `MOLNHEIM_DATA_DIR` | `MOLNHEIM_DATA_VOLUME` | `/srv/molnheim/data` |
| Panel and worker logs | `MOLNHEIM_LOGS_DIR` | `MOLNHEIM_LOGS_VOLUME` | `/srv/molnheim/runtime-logs` |
| Daily panel backups | `MOLNHEIM_BACKUP_DIR` | `MOLNHEIM_BACKUP_VOLUME` | `/srv/molnheim/backups` |
| VMware exports that wait for their import | `MOLNHEIM_UPLOAD_DIR` | `MOLNHEIM_UPLOAD_VOLUME` | `/srv/molnheim/uploads` |

For example, keep three folders beside the Compose file and use a named volume for SQLite.

```dotenv
MOLNHEIM_CONFIG_DIR=./storage/config
MOLNHEIM_DATA_VOLUME=panel-db
MOLNHEIM_LOGS_DIR=./storage/logs
MOLNHEIM_BACKUP_DIR=./storage/backups
```

If you used the retired `docker-compose.bind.yml`, remove it from `COMPOSE_FILE` and any `-f` arguments before upgrading. Set all four directory variables to your existing paths. The old defaults were `./storage/config`, `./storage/data`, `./storage/logs` and `./storage/backups`. Check the mounts with `docker compose config` before starting.

Set `MOLNHEIM_DATA_DIR=./storage/data` for a fourth folder. Use absolute paths or paths starting with `./`. Use separate, dedicated locations outside the image build context or under the excluded `storage/` folder. The container changes ownership and permissions. Never mount a personal SSH directory. Keep SQLite on a local filesystem.

Check the resolved mounts with `docker compose config` privately. Changing these settings does not move files. Keep the same Compose project name when upgrading and avoid `docker compose down -v` on a live installation.

## Updates

Follow the [upgrade and rollback guide](upgrading.md) before changing storage or deployment methods.

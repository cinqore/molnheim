<!-- Modified for Molnheim. -->
<h1 align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="static/brand/logo-dark.svg">
    <img alt="Molnheim" src="static/brand/logo.svg" width="420">
  </picture>
</h1>

<p align="center">
  <strong>Run your KVM hosts and virtual machines from the browser.</strong><br>
  One host in a cupboard, or hundreds of clusters.
</p>

<p align="center">
  <a href="https://molnheim.cinqore.se">Website</a> ·
  <a href="https://molnheim.cinqore.se/tour.php">Tour</a> ·
  <a href="#get-started">Get started</a> ·
  <a href="#documentation">Documentation</a> ·
  <a href="changelog.md">Changelog</a>
</p>

![The dashboard: what is in use, three organizations and the clusters to look at](public-web/assets/img/dashboard-2000.webp)

Molnheim manages KVM hosts through libvirt, over SSH. There is nothing to install on them but libvirt, and the panel itself runs in one container.

## What it does

| | |
| --- | --- |
| **Virtual machines** | Create, clone, import from VMware, snapshot and migrate them, with the console in the browser |
| **Hosts** | Organizations, sites and clusters, with storage, networks, hardware sensors and patches |
| **Availability** | Redundancy groups with failover policies: when a host is lost, its VMs start on another, or at a DR site |
| **Backups** | On a schedule and tested every week. Restore a VM, one disk or single files |
| **Health** | What needs a look, why, and a button that fixes it. A forecast of when memory and storage run out |
| **Access** | Roles, groups and quotas, LDAP, Active Directory, OpenID Connect, two-factor sign-in and passkeys |
| **Around it** | Notifications to e-mail, chat, SNMP and more, usage reports, an API and Prometheus metrics |

## A look inside

<table>
  <tr>
    <td width="50%"><img src="public-web/assets/img/vm-1000.webp" alt="A virtual machine with its live screen, load and notifications"><br><strong>A virtual machine</strong>, with its live screen and what it uses</td>
    <td width="50%"><img src="public-web/assets/img/pool-1000.webp" alt="The memory, processors and storage of a cluster: used, kept and free"><br><strong>A cluster</strong>: what is used, kept for failover and free</td>
  </tr>
  <tr>
    <td><img src="public-web/assets/img/availability-1000.webp" alt="Redundancy groups of a cluster, and the room kept on its hosts"><br><strong>Redundancy groups</strong>, and whether there is room if a host fails</td>
    <td><img src="public-web/assets/img/backups-1000.webp" alt="The latest backup of each virtual machine and when the next one runs"><br><strong>Backups</strong>: the latest of each VM, and whether it was verified</td>
  </tr>
  <tr>
    <td><img src="public-web/assets/img/forecast-1000.webp" alt="A chart of the storage in use and when it is expected to be full"><br><strong>Resource forecast</strong>: when the storage will be full</td>
    <td><img src="public-web/assets/img/heatmap-1000.webp" alt="A heatmap of virtual machines, coloured by their use of processors"><br><strong>Heatmap</strong>: the VMs that work hardest</td>
  </tr>
  <tr>
    <td><img src="public-web/assets/img/map-1000.webp" alt="A map from the ports of the hosts through the networks to the virtual machines"><br><strong>Network map</strong>, from the port of a host to a VM</td>
    <td><img src="public-web/assets/img/week-1000.webp" alt="A calendar of a week with backups, restore tests, snapshots and patches"><br><strong>The week ahead</strong>: backups, tests and patches</td>
  </tr>
</table>

All names in the pictures are invented. There are more of them in the [tour](https://molnheim.cinqore.se/tour.php).

## Get started

**You need** a Linux machine or a NAS such as Synology DSM with Git, Docker Engine and Docker Compose v2.24 or newer, and one or more KVM hosts that it reaches over SSH.

```bash
git clone https://github.com/cinqore/molnheim.git
cd molnheim
docker compose up -d --wait
docker compose exec molnheim cat config/setup_token
```

The first start builds the image, which takes some minutes. Then open [http://127.0.0.1:8080](http://127.0.0.1:8080), enter the token that the last command shows, and create your administrator account. The wizard can also [add your first host](doc/compute-nodes.md).

For a remote server, run `ssh -L 8080:127.0.0.1:8080 user@server` on your computer first, or [set up HTTPS](doc/configuration.md#https-and-reverse-proxy).

Then follow [your first hour](doc/first-hour.md): add a host, make a VM, back it up and restore it.

### With the ready-made image

Every version is also published as an image for x86-64 and ARM, so that nothing is built on your machine:

```bash
mkdir molnheim && cd molnheim
curl -fsSLo compose.yml https://raw.githubusercontent.com/cinqore/molnheim/main/compose.image.yml
docker compose up -d --wait
docker compose exec molnheim cat config/setup_token
```

To update it: `docker compose pull && docker compose up -d --wait`. [Which tags there are](doc/install.md#the-ready-made-image).

### Without internet access

1. On a machine with internet access and Docker or Podman, pack Molnheim into one file, `molnheim-offline.tar`:

   ```bash
   git clone https://github.com/cinqore/molnheim.git
   cd molnheim
   sh deploy/offline/bundle.sh
   ```

2. Copy the file to the machine without internet access, and there, as root:

   ```bash
   tar -xf molnheim-offline.tar
   sh molnheim-offline/install.sh -d /opt/molnheim
   sh /opt/molnheim/update.sh
   ```

3. Open `https://HOST:8443` and sign in as `admin` with the password that `install.sh` showed.

To update, do the same with a new file: your settings and data stay, and a backup is made first. Both machines need the same kind of processor, or name the other one: `bundle.sh linux/arm64`. [More on certificates, settings and going back](doc/install.md#without-internet-access).

**Good to know**

- The data is in five named volumes. To [choose folders or names](doc/install.md#storage), set them in `.env` before the first start.
- To update, follow the [upgrade guide](doc/upgrading.md).
- `docker compose exec molnheim molnheim help` lists the [administrative commands](doc/configuration.md#container-operations).

## Documentation

| To | Read |
| --- | --- |
| Begin | [Your first hour](doc/first-hour.md) |
| Install and update | [Installation](doc/install.md) · [Upgrading](doc/upgrading.md) · [Configuration](doc/configuration.md) |
| Add hosts and VMs | [Hosts](doc/compute-nodes.md) · [VM administration](doc/configuration.md#vm-administration) · [Large environments](doc/large-environments.md) |
| Keep them running | [Availability](doc/availability.md) · [Backups](doc/backups.md) · [Monitoring and notifications](doc/monitoring.md) |
| Let people in | [Sign-in methods](doc/sign-in.md) · [Permissions](doc/permissions.md) · [Single sign-on and passkeys](doc/sso.md) |
| Build on it | [API](doc/api.md) · [Architecture](doc/architecture.md) · [Contributing](CONTRIBUTING.md) |

Found a security problem? Please [report it privately](SECURITY.md).

## Credits and license

Molnheim is an independent fork of [WebVirtCloud](https://github.com/retspen/webvirtcloud), created by [retspen](https://github.com/retspen) and the [WebVirtCloud contributors](https://github.com/retspen/webvirtcloud/graphs/contributors).

Molnheim is licensed under the [Apache License 2.0](LICENSE). See [NOTICE](NOTICE) for attribution and changes.

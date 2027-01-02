<!-- Modified for Molnheim. -->
# Adding a host

A host is a KVM machine the panel manages. The panel reaches it over SSH, for libvirt, consoles, uploads, hardware readings and power, so only the SSH port has to be open to the panel. A panel on the KVM host itself reaches it over SSH too; one added earlier as Local keeps using libvirt's socket.

Install libvirt on the host (step 1), then press **Add host** in the panel: its form takes you through steps 2 and 4. Step 3 is needed only to set passwords and keys in VMs that are shut off.

## 1. Install KVM and libvirt

The bootstrap script installs QEMU, libvirt and the tools the panel uses, and starts libvirt. It handles openSUSE and SLES, Debian and Ubuntu, and the RHEL family with Fedora and openEuler. It opens no port:

```bash
curl -fsSL https://raw.githubusercontent.com/cinqore/molnheim/main/dev/libvirt-bootstrap.sh | sudo sh
# or, from a cloned repository: sudo sh ./dev/libvirt-bootstrap.sh
```

- **UEFI, Secure Boot and TPM:** the new VM form offers UEFI, UEFI Secure Boot (with Microsoft's keys, for Windows 11) and a TPM 2.0 only when the host's libvirt finds the UEFI firmware and swtpm: install `ovmf swtpm-tools` (Debian / Ubuntu) or `edk2-ovmf swtpm swtpm-tools` (RHEL family, openEuler) if they are missing.

## 2. Let the panel connect

The panel logs in with its SSH key. It runs in a container, so use the host address even if Docker and KVM run on the same machine.

**In the host's form** (Add host), **Let the panel in** has both steps:

1. Copy the command and run it on the host as the SSH user. It adds the panel's public key to `~/.ssh/authorized_keys`.
2. Press **Read the host's key**. Compare the fingerprint with what the command beside it prints on the host itself, then trust it. The panel writes the key to `config/ssh/known_hosts`. A host whose key has changed is refused. If it was installed again, press **Read the host's key** in its form: it shows the old and the new fingerprint side by side. Compare the new one on the host itself and press **It is the same: replace the old key**.

Then press **Test SSH connection**.

**Or on the command line:**

Run these commands in the directory containing `docker-compose.yml`. Replace `<compute-node-ip>` with the host address. The container creates a key if needed. Verify the host key independently before connecting. On the KVM host console, run `ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub`. Copy the public key from that host through a trusted channel. Confirm its fingerprint matches and put a line such as `192.0.2.11 ssh-ed25519 BASE64_PUBLIC_KEY` in the panel’s `config/ssh/known_hosts`. Use the same address you register. Existing installations should review previously accepted host keys.

New SSH registrations use strict host key checking and run `true` over SSH. If verification or login fails, the wizard, web form and API refuse registration. Startup skips the unverified entry and logs a warning. Fix the trust file or login and restart to retry. The private key used by the panel for authentication is separate from the remote server’s host key.

```bash
docker compose exec -u www-data molnheim cat /var/www/.ssh/id_ed25519.pub
docker compose exec -u www-data molnheim ssh-copy-id root@<compute-node-ip>
docker compose exec -u www-data molnheim ssh root@<compute-node-ip> true   # no password or prompt: ready
```

SFTP uploads of ISO images use the SSH key configured for the host. If an explicitly configured key fails, the upload stops without trying another identity.

### Register hosts at startup

Put the following settings in the deployment’s private `.env` or in the service’s Compose `environment` section. The standard Compose files already load `.env`.

```dotenv
MOLNHEIM_COMPUTES=kvm01=192.0.2.11,kvm02=192.0.2.12
MOLNHEIM_COMPUTES_LOGIN=root
MOLNHEIM_COMPUTES_KEY=id_ed25519
MOLNHEIM_COMPUTES_KEYS=kvm02=kvm02_ed25519
```

The example uses `id_ed25519` for kvm01 and overrides it for kvm02. Omit the last line to share one key. To override several hosts, separate `name=filename` entries with commas. Omit both key settings to use normal OpenSSH key selection.

Place private keys directly in the [configuration mount](install.md#storage) under `ssh/` before startup. For `MOLNHEIM_CONFIG_DIR=./storage/config`, use `./storage/config/ssh/`. The offline kit defaults to `./config/ssh/`. Use dedicated keys that work without a passphrase. Install the matching public key in the remote account’s `authorized_keys`. Keep private key contents out of Git, Compose and environment variables.

Recreate the container after edits. Startup checks selected files and refuses missing keys, links and invalid keys. Missing hosts are added. Existing entries stay unchanged by default. Set `MOLNHEIM_COMPUTES_SYNC=true` to update addresses and logins for matching SSH names at startup. The panel verifies host identity and refuses conflicts. It never removes hosts. Disable sync again before editing those endpoints manually. SSH rules match the configured address, so keep it in sync with the panel. Existing user SSH configuration is preserved. To check selection without connecting, run `docker compose exec -u www-data molnheim ssh -G root@192.0.2.12 | grep identityfile`.

## 3. Root password and SSH keys of shut-off VMs

The panel can set root's password, or add an SSH key, in the disk of a Linux VM that is shut off. The host does that with libguestfs.

It needs only the Python bindings of libguestfs: `python3-libguestfs`, or `python3-guestfs` on Debian and Ubuntu. The panel's SSH user must be root, or allowed to run `python3` by sudo without a password. No service runs on the host and no port is open. If an earlier version had you install gstfsd there, remove it:

```bash
sudo systemctl disable --now molnheim-gstfsd
sudo rm -f /usr/local/bin/gstfsd /etc/systemd/system/molnheim-gstfsd.service /etc/default/molnheim-gstfsd
sudo systemctl daemon-reload
```

Close TCP 16510 in the firewall if you opened it.

A running VM gets its password and keys through its QEMU guest agent instead. On RHEL-family guests, SELinux lets the agent add SSH keys only after `sudo setsebool -P virt_qemu_ga_manage_ssh on` inside the guest.

## 4. Add the host

Press **Add host** on the panel's Hosts page and enter the host's address and SSH user.

You can test the connection before saving the host. After saving, administrators can open **Diagnostics** from the host overview. Select **Check Linux host over SSH** to retrieve the kernel version, uptime and interface addresses.

If libvirt warns `Host SMBIOS information is not available`, install `dmidecode` (`apt-get`, `dnf` or `zypper install -y dmidecode`) and restart `libvirtd` (`virtqemud` on the RHEL family 10).

## Organization, site and cluster

A host belongs to an organization, a site and a cluster, chosen in its form. A new host goes into the default cluster of the panel until you choose another. VMs move between the hosts of one cluster, and balancing, redundancy and capacity are the cluster's.

On a cluster's **Storage** page, **New pool** makes a storage pool on all its hosts at once. A pool in a folder of each host is not shared storage: for that use NFS, Ceph or a cluster file system. If one host fails, the pools made on the others stay. Molnheim finds out by itself which pools the hosts share: it writes a small file on one host and looks for it on the others, within half an hour of a change and then once a week. The same name and path alone prove nothing, as a folder of each host has them too. **Test now** is there when a pool does not pass. Choose there too which pool holds the ISO images.

## Import a VM from VMware

Open the menu beside **New VM** and choose **Import from VMware**. The steps are those of a new VM, with one before them, **Source**, which has two ways:

- **From vCenter or ESXi**: choose one VM or several of a connected server, and the disks go straight to the KVM host. See [From a connected server](#from-a-connected-server).
- **Upload an export**: for a VM you have as files, or a server the panel does not reach.

### Upload an export

Export the VM in vSphere as an OVF or OVA template, after it is shut down there. Then:

1. **Source**: drop the OVA, the OVF with all its VMDK files, or a single VMDK. Several exports can be chosen together: they are uploaded one after another, and each then has steps of its own. The upload starts as soon as the files are dropped or chosen, and a single one goes on to the next step by itself. You can close the side panel meanwhile: the foot of the page shows how far it is, how long it still takes, and a button for the next step. Stay on that page until it is done, or do other work in another tab: leaving the page stops the upload, and the browser asks first. The cross beside an upload cancels it. If the upload breaks off, choose the same files again: it goes on where it was.
2. **Host**, **Name and size**, **Disk and network** and **Options**: the panel reads the name, processors, memory, disks, network cards and firmware from the export, and you can change them.

The rest is a job, which shows its progress: the panel copies the export over SSH, with the key it uses for the host, into the storage pool you chose. The host converts the disks to qcow2 there with `qemu-img`, and the copy is deleted. While the job runs, the pool needs room for the export and for the new disks. If it fails or is cancelled, the upload stays, so that you can try again.

Uploads wait in `/srv/molnheim/uploads`, a volume of its own ([Storage](install.md#storage)). Give it room for your largest export: the panel refuses an upload that would leave less than 1 GiB free. An upload is deleted when its VM is made, or after three days. The disks and network cards start as SATA and e1000e, which guests know without another driver. Once the guest has VirtIO drivers, Health tells how to change to them. Snapshots, encrypted disks and disks packed with gzip are not imported. A disk that names other files of the host is refused.

### From a connected server

An administrator connects the server once: **Administration → VMware → Connect**, with its address, a user and a password. A vCenter offers the VMs of all its hosts, an ESXi host its own. If its certificate is not from an authority the panel trusts, the page shows its fingerprint: compare it with the server's own, and approve it. The panel then talks only to that certificate. The password is stored encrypted. The panel asks each server every hour. After two failures in a row it is in **Health → Needs attention**, and goes out as the event **VMware server does not let the panel in**.

The user needs to see the VMs (**Read-only**), and on those it may import:

- **vApp → Export**
- **Virtual machine → Interaction → Power off** and **Power on**, for shutting down a guest before its import, and for starting it again if the import fails

In the import, choose up to 20 VMs, then the host. The form has the name, size and firmware of each, one storage pool for all disks, and which network here each network in VMware becomes. Each VM is a job of its own.

- **A VM must be off while it is copied.** Tick **Shut the running ones down in VMware first**, and the job asks the guest to shut down, which takes VMware Tools. A VM that runs without that tick is refused. The VM stays in VMware, off and unchanged. Do not run both: they have the same address.
- **If an import fails**, a VM that the panel shut down for it is started in VMware again. If that fails too, the panel tells you.
- **Keep the MAC addresses** is ticked, so that the DHCP server gives the same address. Windows sees another network card all the same, and a static address is set anew there. Without the tick each card gets a new address.
- **Start the VM when it is ready** starts the new one after the import.
- **A copy that breaks off** goes on by itself after 15 seconds, one minute and three minutes. Disks that are here whole are kept; the one that broke off is read from its start, as VMware cannot send a part of it.
- **Ways.** The KVM host reads the disks itself, over HTTPS (port 443) from the vCenter and from the ESXi host the VM is on. If it does not reach them, the data goes through the panel, which takes longer and needs no room there. The panel always needs port 443 to the vCenter.
- **Room.** Until a VM is made, the storage pool holds its disks as they came from VMware as well as the converted ones.
- **What does not work.** VMware offers no export with the free ESXi licence. Nor does it export encrypted VMs, the content of a virtual TPM, or raw device mappings in physical mode. A VM arrives without its snapshots, as it is now.

## Read-only hosts

Set `MOLNHEIM_READ_ONLY_HOSTS=192.0.2.11,kvm02.example.com` and recreate the container. Use the exact registered addresses, including every alias you use. This applies to all users, including administrators. Molnheim opens read-only libvirt connections and blocks interactive consoles, ISO uploads and guest credential changes. Inventory and panel metadata remain available. Some operations that require privileged XML may also be unavailable. Use a restricted account on the KVM host for independent enforcement.

## Migration

- **Shared storage:** define it as a storage pool on every host. A VM migrates when its disk, backing and ISO files and block devices are volumes of the destination's pools.
- Named volumes can migrate live when the same pool and volume resolve to the same shared data on both hosts. Matching names alone do not prove this. Molnheim offers disk copying for file sources with a path. Changing a disk reference does not move its data.
- **Without shared storage:** after choosing the destination, the **Disks** list shows each disk and the destination pools that can take a copy (directory, filesystem and NFS pools; a pool with a file of the same name refuses it); a disk on storage both hosts share can stay there. Plain raw or qcow2 disks without a backing file are copied, through the destination's migration port range (49152-49215 by default). **Delete the source files of copied disks** removes them after the migration, unless another VM or volume uses them.
- **Shut-off VMs:** a shut-off VM moves offline, with its NVRAM file (UEFI). When its disks are copied or it has a TPM, it is started paused for the migration instead (its CPUs never run) and shut off on the destination.
- **Hosts that differ:** once an hour the worker compares the hosts of each cluster. **Health → Needs attention** names a host that cannot use some of the cluster's storage, and one that lacks an active network, a network filter or a secret the VMs of another host use, or has a filter of that name with other rules: the migration check refuses moving those VMs there. It also names a host with other networks, another VLAN or another version of libvirt or QEMU than most hosts of its cluster; see [Networks](#networks).
- **Address:** a migrating VM goes to the destination's address; for a network of its own for migrations, set the host's **Migration address** in its form.
- **Bandwidth:** **Settings → Jobs and history** gives libvirt a limit in MiB/s, so a migration leaves room for the VMs' own traffic. It applies to the memory transfer until the final switchover and to each copied disk on its own (two disks may take twice it); a shut-off VM's UEFI variables file is not limited. 0 leaves libvirt's default, no limit unless one was set on the host.
- **Encryption:** QEMU sends a VM's memory and copied disks in the clear. With **Encrypt migrations (TLS)** ticked on both hosts' edit pages (Advanced), it sends them over TLS. Each host then needs:
  - QEMU's certificates from one CA in `/etc/pki/qemu`: `ca-cert.pem`, `server-cert.pem`, `server-key.pem`, `client-cert.pem` and `client-key.pem`
  - readable by QEMU: owner `root`, group the one QEMU runs as (`qemu` on the RHEL family and openSUSE, `kvm` on Debian and Ubuntu), keys `0640`
  - a server certificate naming the host's migration address (or the address the panel reaches it at) as it is written there, a name or an IP

  A host without them refuses the migration before anything moves: `Unable to access credentials /etc/pki/qemu/ca-cert.pem`.

## Networks

**New network** on a host's **Networks** page, or on a cluster's **Networking** page, makes a network in steps: its type, its settings and the hosts to make it on. All hosts of the cluster are chosen to begin with, because a VM moves only to a host that has its networks. A host that already has a network of that name keeps its own.

**Add VLANs** opens the same steps for an Open vSwitch bridge. Write the numbers, such as `100, 110, 120-125`. One network is made for each, named after its VLAN: `vlan100`, `vlan110` and so on. The bridge and the name are filled in from the networks that are there. The switch ports the hosts are on must carry the VLANs too.

A Linux bridge takes no VLAN number here. Make a bridge for each VLAN on the host, and a network for each bridge.

### The VLAN of one VM

A network card that is connected to an Open vSwitch bridge, or to a network on one, can be in a VLAN of its own. Open the VM's **Network** tab, press **Edit** at the card and write the number, or several for a trunk. A running VM is in the new VLAN at once where its libvirt allows it. Otherwise the change waits for the next start, and the panel says so. The form for a new card and the steps of a clone have the same field. The guest's own address does not change by itself: it asks for a new one, or you set it.

A cluster's **Networking** page compares its hosts. It marks a network that a host lacks, or has with another VLAN, bridge, address range or MTU. **Create where it is missing** makes it on the others as most hosts have it.

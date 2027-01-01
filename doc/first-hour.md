<!-- Modified for Molnheim. -->
# Your first hour

From an empty panel to a VM that is backed up and restored. You need the panel [installed](install.md), one Linux machine that can run KVM, and an ISO image of the system you want to try.

## 1. Connect a host

On the KVM machine, install libvirt and the tools the panel uses:

```bash
curl -fsSL https://raw.githubusercontent.com/cinqore/molnheim/main/dev/libvirt-bootstrap.sh | sudo sh
```

In the panel, open **Infrastructure → Hosts** and press **Add host**. Enter a name and the machine's address, then follow **Let the panel in**: run the command it shows on the machine, press **Read the host's key**, compare the fingerprint and trust it. Press **Test SSH connection**, then save.

The host appears in the tree on the left within a minute. If it does not connect, [Adding a host](compute-nodes.md) has each step in detail.

## 2. Give it storage and a network

Open the host, then **Storage**. If it has no pool, press **New pool** and choose a directory with room for disks, such as `/var/lib/libvirt/images`. Open the pool and press **Upload image** to send it your ISO.

Open **Networks** on the host. libvirt's own `default` network gives VMs an address and a way out, which is enough to begin with. To put VMs directly on your LAN or in a VLAN, press **New network** and follow its steps.

## 3. Make a VM

Press **New VM** in the list of virtual machines, and choose the host. The steps ask for a name, disk size, network, processors and memory. Choose your ISO under **Installation media**, and press **Create VM**.

Open the VM, press **Console** and install the system as on any machine. Install the QEMU guest agent in it too (the package `qemu-guest-agent`): the panel then shows its addresses, and backups of the running VM are cleaner.

## 4. Back it up

A backup goes to a *target*: a storage pool on other storage than the VM's disks, for example an NFS share of your NAS.

1. Make the pool on the host: **Storage → New pool**, with type NFS or a directory.
2. Under **Backups → Targets**, add a target and choose that pool.
3. Under **Backups**, press **Back up** on the VM's row. **Jobs** shows how far it is.

To do this every night, press **New schedule** under **Backups → Schedules**.

## 5. Restore it

A backup counts when you have restored it once. Open the VM's **Backups**, press **Restore** on the newest and choose **New VM**. The copy gets a name of its own and stays disconnected from the network, so the two do not get in each other's way. Start it, look at it in the console, and delete it.

A schedule can [test restores by itself](backups.md#schedules) every week.

## Then

- Keep the panel's own [backup](backups.md#panel-backups) somewhere else than on the panel.
- [Add users and roles](permissions.md), or [your directory](ldap.md).
- [Be told](monitoring.md) when something fails.
- With two hosts or more: [availability](availability.md).

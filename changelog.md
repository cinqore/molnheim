# Changelog

## 0.1

The first release of Molnheim. This is what it can do.

### Virtual machines

- Create a VM from an ISO file, a template, a cloud image or an existing disk.
- Import a VM from VMware in steps: upload the OVA, OVF or VMDK in the browser, and the panel copies it to the host and converts it. Drop one or several, and the upload starts.
- Connect a vCenter or an ESXi host, and import one VM or several directly from it, without an export. They keep their MAC addresses, a copy that breaks off goes on, and a VM whose import fails is started in VMware again.
- Clone a VM in steps, also while it runs, and put the clone in another network or VLAN. Make up to 20 at once, with numbered names.
- Own the VMs you make: whoever creates, clones, imports or restores a VM becomes its owner.
- Open the VNC, SPICE or serial console in the browser.
- Start, shut down, restart, pause or force off one VM or many at once.
- Change processors, memory, disks, network cards, firmware, TPM and devices, many of them while the VM runs.
- Switch the VLAN of a network card on an Open vSwitch bridge while the VM runs.
- Set up a guest with cloud-init.
- Take snapshots by hand or on a schedule, and go back to one.
- Let a VM take a snapshot of itself with one command, before an upgrade for example.
- See every saved version of a VM's settings, compare two and restore one.
- Keep deleted VMs in a wastebasket for some days.
- Give a VM an end day, a tag, a note or a place in a VM group.
- Save templates with a group, tags, backup schedule and other choices for the VMs made from them.

### Hosts, storage and networks

- Manage KVM hosts over SSH, in organizations, sites and clusters.
- Add a host with a command to copy, and approve its key in the browser.
- Manage storage pools, volumes and ISO files, and download an image from an address.
- Find out by itself which pools the hosts of a cluster share.
- Manage networks, interfaces, filters and secrets.
- Make a network in steps, on one host or on all of its cluster, and one for each VLAN of an Open vSwitch bridge at once.
- See where the hosts of a cluster differ in networks or versions, and make a missing network on the others with one click.
- See the networks, VLANs and ports of a cluster as a map.
- Move a running VM to another host, with its disks when the hosts share no storage.
- Empty a host for maintenance, bring its VMs back afterwards, and do a whole cluster host by host.
- Balance a cluster by hand or automatically.
- Shut down, restart or switch on a host, over SSH or through its BMC.

### Backups

- Back up running VMs, full or incremental, also those with a TPM.
- Back up on a schedule, for single VMs, a VM group, a tag or a host.
- Keep a number of successful backups of each VM, also weekly and monthly ones, and delete the older ones by itself.
- Copy each VM's newest backup to a second place.
- Restore a backup as a new VM, over the original, one disk of it, or single files.
- Verify backups, and restore some every week as a test.
- Limit how fast backups copy.
- See for every VM what protects it and what is missing.
- Back up the panel itself every day and test each backup.

### When something fails

- Put hosts in redundancy groups, with failover policies that say what happens if a host or a VM crashes. A DR site takes over if both sides crash. The same hosts can be in several, each with its own VMs. Run VMs on one side with the other as standby, or on both, and choose whether memory is reserved for them. When a host is lost, the panel switches it off through its BMC and starts its redundant VMs on the others.
- Start VMs again when they crash or freeze.
- Set the order in which the VMs of a group start, on another host or when theirs is back.
- See what the hosts of a cluster have together, and what is used, reserved and free.
- Try out what would happen with more VMs or fewer hosts.
- Check whether a cluster is ready to lose a host, and try a failover with one VM.
- Print a recovery plan or get it by e-mail.

### Watching over it all

- See the use of processors, memory, storage and disks on a dashboard, from all organizations down to one VM.
- Work with hundreds of clusters, thousands of hosts and tens of thousands of VMs: overviews are tables with the clusters to look at first, the inventory reads a branch as you open it, and a search finds a VM by its name, tag, group or place.
- Get one message when many hosts are lost at once, not one for each.
- Find the busiest VMs on a heatmap.
- See in pie charts how the VMs of an organization, a cluster or a host divide: state, memory, disk space, guest systems, backups and redundancy. The usage of a month is divided by organization the same way.
- Watch a VM's processors, memory, disk requests, waits and network live, and see a year of its history.
- See when a storage pool, the memory or the processors will be full.
- Get one list of what needs attention, and fix many settings with one click.
- Change the rules it looks for, or write your own.
- Read sensors, disks, RAID arrays, network ports and clocks of the hosts.
- Be told when a host is slow to answer, and see which part is slow.
- Check web pages, ports and certificates in the VMs.
- See missing patches from one or several SUSE Multi-Linux Manager or Uyuni servers, each for the organizations, clusters or VM groups you choose, and install them.
- Have new VMs register with such a server at their first start, with the activation key you choose.
- Send events to Rocket.Chat, a webhook, e-mail, syslog, SNMP, or browsers and phones, with quiet hours.
- Get a weekly summary.
- Be told when a new version of Molnheim is out, if you switch that on.
- Report what each organization used in a month, with your own prices.
- Read the numbers with Prometheus.

### Users and access

- Give users and groups roles, for one VM, a VM group or a cluster, with an end date if you like.
- Let users make their own VMs within a quota.
- Sign in with a password, two-factor codes or passkeys, or with LDAP, Active Directory or OpenID Connect, set up, tested and turned on and off in Administration.
- Sign in with a user name or an e-mail address.
- Map the groups of your directory or provider to groups of the panel.
- See your own VMs, their last backup and what is left of your quota on the dashboard.
- Read who changed what, when and from where.
- Choose with roles who may sign in to the panel and who may use the API, also for scripts that have no sign-in.
- Use the REST API with personal tokens, also to put VMs in redundancy groups.

### The panel

- Runs in one container, with Docker Compose or Podman, built by you, ready-made or without internet access.
- Tells which build runs, and when it was made.
- Uses SQLite or PostgreSQL.
- Encrypts the passwords and two-factor keys it stores.
- Tries an update on a copy of itself first, without touching the running panel.
- Speaks English, Swedish, German, French, Turkish, Ukrainian and Chinese.
- Has light and dark themes, and works on a phone.

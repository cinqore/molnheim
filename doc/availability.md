# Availability

What happens when a host fails, a VM crashes or the power goes, and how to be ready for it. Start with [redundancy groups](#redundancy-groups), then check [readiness](#readiness).

## Cluster availability and balancing

A VM is **redundant** when it is in a **redundancy group**: the panel starts it again when it crashes, and on another host of the group when its host is lost. A VM in no group waits until its host is back. You make the groups on **Infrastructure → Cluster → Availability**, which also tells what happened when a host was lost. [Readiness](#readiness) checks beforehand whether all of it would work. The cluster's overview says how many of its VMs are redundant and links there. **Balance** keeps automatic balancing and the recommended moves.

Redundant does not mean that the VM runs on without a gap. When its host crashes it stops, and starts again, as after a power cut. After a crash of the VM that takes a minute or two, after the loss of a host the time you set and some minutes more. What the guest had only in memory is gone. How the panel makes sure that no VM runs twice is under [If a host fails](#if-a-host-fails). For planned work nothing stops: VMs move live.

### Redundancy groups

A group has its hosts, its VMs, its policies and its start order. The same hosts can be in several groups, and a VM is in one at most. So two hosts can keep room for the two VMs that must always run, in one group, and start the others only as far as there is room, in another: see [Several groups on the same hosts](#several-groups-on-the-same-hosts).

**New redundancy group** opens at the side of the page, as **Edit** on a group does. **Add or remove VMs** opens the group's list of VMs alone. Beside a VM on the page, the arrows move it to another group of its host and the cross takes it out. You can also drag a VM onto the card of another group, open or not. **VMs in no group** lists the others, each with **Add to group**.

**1. Where do the VMs run?** Then drag the hosts to where they belong. Or select a host and then the place, as on a phone, or move it with the arrow keys.

| Choice | Where VMs run | When a host fails |
| --- | --- | --- |
| **Run VMs on A, with B as standby** | On A. New VMs are offered its hosts first, and balancing keeps to it | The VMs start on B, and move home when A is back |
| **Run VMs on both A and B** | On both sides. New VMs are offered the side with the most memory left first, and balancing goes across | Its VMs start on the other side |
| **Any host takes over** (three hosts or more) | On all of them, there are no sides | Its VMs start on any other host of the group |

An example with four hosts: `kvm1` and `kvm2` are A, `kvm3` and `kvm4` are B. Both hosts of A may then be lost at once, and their VMs start on `kvm3` and `kvm4`. With three hosts, or when it does not matter which one takes over, choose **Any host takes over**.

**2. Which VMs.** **Only those I add** (default), or **All on these hosts**, also those made or moved there later, but not those added to another group. When you make, clone or import a VM on a host of a group, its form asks for the **Redundancy group**: one of the host's, or **None**. A VM can be added or taken out in its own settings too, under **Redundancy**, or several at once in the VM list. In a group with all VMs, **None: left out of the group** leaves one out.

**3. Failover policies.** One line for each thing that can happen, **If a host crashes**, **If a VM crashes** and so on, with what the panel then does.

**4. Use dedicated resources.** With this switch on (default), memory is reserved: the VMs of any one host of the group, and of a whole side, always fit on the other, also those that are off. A VM that would take that room is refused with the reason, whether it is in the group or not: when it is made, imported or cloned, started, given more memory, or migrated. With the switch off nothing is reserved and nothing is refused. When a host fails, its VMs start as far as there is room, and you are told of those that did not.

A group that has no room for all its VMs can be saved too, and VMs can be added to it. The panel then says which hosts have too much. If such a host crashes, its VMs start in the [start order](#start-order), those that do not fit stay off, and you are told. The hosts of a group need not be alike.

**Memory of the group.** Its card on the Availability page shows what its hosts have together: what the VMs take, what is reserved for redundancy and what is free. Room is worked out over all hosts of the group, not two by two. Memory of several hosts does not add up for one VM, though: a VM runs on one host and must fit there. So the card also says how large a VM may be right now. The hosts of a DR site, and spare ones, are not in the sum.

An example: two hosts of 64 GiB, and two VMs of 20 GiB in their group. Then 40 GiB on each host are for these two, wherever they run, and about 23 GiB are left on each for VMs outside the group (1 GiB is the host's own). A new VM of 30 GiB is refused on both, in the group or not. One of 20 GiB outside the group can be made: it needs room on its own host only.

While you choose the size of a new VM, or of a clone or an import, the form says how much this host still takes, in the group and outside it, and which other hosts have room when it is too much. On the Availability page and on the host's own page, the striped part of a host's memory is free but kept for the group. The group also says for about how many more VMs of its usual size there is room, and lists its VMs.

Only memory is counted, the most each VM may take, not CPU load. A VM of the group has its room whether it runs or not. One outside the group takes room on its own host while it runs, and none elsewhere. So it is checked when it is made and again when it starts. A backup can always be restored, and only starting the restored VM is checked. A start that was allowed keeps its room for two minutes, so two that come at the same time cannot both take the last of it. While a host of the group is away or in maintenance, its room is in use and nothing is refused. A VM started outside the panel is not stopped: **Health** tells when the room is gone.

**If a VM crashes** while its host runs on, which libvirt reports as crashed:

* **Start it on its host, and if it crashes again on another** (default): on another when that is within an hour.
* **Start it on its host only**.
* **Start it on another host at once**.
* **Do nothing**: it stays off.

A VM can have its own answer in its settings, under **After a crash**. One that cannot move, as with snapshots, a saved state or a host device, starts on its own host. One with a TPM moves too, and its TPM with it. After three times within an hour the panel leaves it off and tells you. A VM that is shut down, from inside or outside, or forced off is not started again. A redundancy group says nothing of VMs that are not in it. A VM that is not redundant but has an answer of its own under **After a crash** is started again on its host.

**If a VM freezes**, such as one that shows a blue screen, it has not crashed for libvirt. The panel counts a redundant VM as frozen when its guest agent, which answered before, no longer does, and the VM has used neither its disks nor sent anything on the network for five minutes. **Only tell** (default) sends an event. **Force it off and start it again** does so on its host, at most once an hour, after the agent was asked once more. A VM without a guest agent, or one that hangs but still sends or writes, is not found this way.

**If a host crashes**, its VMs start on another host after the 5 to 60 minutes without an answer that you choose (15 by default). With **Do nothing, only tell me** the panel starts none, and you do it from the page of the lost host. **If the host comes back** says whether they move home by themselves: see [If a host fails](#if-a-host-fails).

**A DR site.** A group with sides can have a third one, **C**, for disaster recovery: if A and B both crash, C takes over. It only takes redundant VMs that were lost, or crashed, and that neither A nor B can start:

* No VM is balanced to it, moved there when a host is emptied for maintenance or patches, or offered it when it is new. If A and B have no room for planned work, the VM stays where it is and the panel says so. A VM that runs on C is balanced back to A or B. You can still migrate one there by hand.
* **It needs the same shared storage.** The panel copies no disks to it. If the storage is lost with A and B, C has nothing to start: for that you need storage that replicates itself, or [copies of your backups](backups.md).
* **If A and B both crash**, the panel starts the VMs on C (default). It first makes sure through their BMCs that the hosts of A and B are off, and switches off those that are on, so that no VM runs twice. A cut network between the sites can look like a loss of both, and the hosts are then switched off too: choose **Only tell me** if you would rather decide that yourself, from the page of each lost host.
* Whether C has room for A and B together is shown, but nothing is refused for it.

**Good to know**

* Each side shows its hosts, how full they are, and whether the others have room for its redundant VMs. This is worked out again while you drag and choose.
* **If only one host of a side crashes**, **Try the other hosts of its own side first**: the VMs cross to another side only when their own has no room.
* Standing by is no lock: you can still start or move a VM to B by hand. The page then says how many VMs are there, and **Balance** offers to move them home.
* **A VM belongs to the group it was added to**, or was in with all others on its hosts, also when it is moved. Balancing and maintenance keep a redundant VM on the hosts of its group. If you migrate one to another host by hand, the form warns you: it is not redundant there. Its badge then says **Outside its redundancy group**, **Health** lists it, and **Balance** offers to bring it back. When its group is deleted, or its host is taken out of the group, the VM is in none.
* **The panel does not move it**, in a VM's settings, keeps the VM where it is, for balancing and maintenance. That has nothing to do with redundancy: if it is redundant and its host is lost, it still starts on another.
* A host without a working BMC is marked while you place the hosts: if it is lost, you start its VMs elsewhere yourself.
* A host that leaves the cluster leaves its groups. A group that has no hosts left to take over is removed.
* The wizard for a new cluster can make one group with all VMs on its hosts.

A badge by the VM's name shows administrators where it stands: **Redundant**, **Redundant, not ready** with what is missing when you point at it, **Outside its redundancy group**, or **Stays on its host**. It opens the setting. The VM list can show the same in a column, under **Display**, and filter by it.

**Its disks elsewhere.** Every 15 minutes, and soon after a change here, the panel looks on each host that a VM may start again on for the VM's disks and networks. Each disk must be there, on storage that hosts share, and be the same file: the panel compares the file's number (inode), so an old copy at the same path is not taken for the disk. File systems without lasting numbers, such as CIFS, are compared by path alone. The VM's settings list the answers. When no host has everything, the VM's badge says **Redundant, not ready**, **Health → Needs attention** lists it with the reason, and the event **VM could not start on another host** is sent. The panel looks again right before it starts the VMs of a lost host, and uses only hosts that have everything.

**Which host a VM starts again on** is the one under **It starts again on** in the VM's settings, if you chose one. The VM then starts on no other, and waits when that host cannot take it. While the VM runs on that host itself, or without such a choice, it is a host that its redundancy group allows.

### Several groups on the same hosts

Make a second group with the same hosts, choose its VMs and give it other answers. The form begins with the hosts of the first one. An example with two hosts:

| Group | VMs | If a host crashes | If a VM crashes |
| --- | --- | --- | --- |
| **Critical** | `db-01`, `mail-01` | Start elsewhere after 5 minutes | Start it on another host at once |
| **Main** | All on these hosts | Start elsewhere after 15 minutes | Start it on its host first |

* **They keep room together:** the VMs of all groups on the same hosts are to fit at once.
* **All on these hosts** can be said by one group of a host. It then has all VMs that are in no other.
* A host is lost for all its groups at once: it is switched off. So the shortest time under **A host is lost after** counts, and the other group's card says so. **Move the VMs back by itself** goes by each VM's group.
* The sides may differ. With A and B the other way round in the second group, each host stands by for the VMs of the other.
* A host at the DR site of one group is at the DR site of all its groups, since no VM is to run there.
* VMs in no group are left as they are when they crash or freeze. A group with **Do nothing, only tell me** keeps its VMs where they are, also when another group of the host starts its own elsewhere.

With several groups on the page, each is one line that opens to its picture. **Room on the hosts** above them counts all groups together: what is in use on each host, what is reserved for which group, and what the other groups may need there at most when a host or side is lost.

### Balancing

**Automatic balancing** is on the cluster's Balance page, and off at first. The worker checks every five minutes and submits its moves as jobs under the administrator who turned it on.

* Automatic balancing requires two readings in 15 minutes with source memory at least 85%, destination memory at most 65% and destination CPU below 80%. It queues at most one live move per cluster every 30 minutes. The destination must retain at least 10% memory after accommodating the guest’s maximum RAM. Only moves that improve allocation balance qualify.
* It skips templates and protected guests. An unavailable, read-only or maintenance host pauses the cluster check. Automatic moves also exclude snapshots, host devices, TPM, NVRAM, direct interfaces and disks without confirmed shared file storage.
* The memory reserve estimate subtracts the largest host from aggregate spare capacity. It does not guarantee that each VM fits or that network and storage paths work.

### Protection

**Backups → Protection** on a cluster's page shows for each VM, side by side, its last backup, its schedules and whether it is redundant. Choose above the table to see only the VMs that lack one of them. **Look at these** are those whose backup is missing, overdue or without a schedule, or that would not start on another host now; the rest is a choice, not a fault. **Backups → Protection** in the main menu shows the same for an organization, a VM group or for all.

Tick VMs to add them to a backup schedule or a snapshot schedule. A schedule that is for a VM group, a tag or a host is not offered: it chooses its VMs by itself. A VM has the same under **Protection** in its menu, with a link to each schedule it is in, or to a new one with the VM chosen. **Details** of a VM tell why its backup is overdue or why it is not redundant, and lead to where it is set right.

### Capacity of a cluster

**Availability → Capacity** shows what the hosts of a cluster have together, and what takes from it:

- **VMs that are on**, each with the most memory it may take. Those that are off are shown beside them.
- **Reserved for redundancy:** what the VMs of redundancy groups with dedicated resources need on the other side, whichever host or side is lost.
- **Left to the hosts:** 1 GiB of memory for each host itself.

What is left is free. Click a number to see which VMs it is made of. Below it stands when it is full if it goes on as it did lately, once it was watched for a week. Hosts that stand by or are in maintenance are listed, but not in the sum. The page only tells: what refuses a VM is a group with dedicated resources.

A VM that is being made counts from the moment its job is asked for. Of two that would both fit alone beside a group, the second is refused.

**What if** tries more VMs, more hosts or one host less, and tells how many VMs fit, where, and whether every host could still be lost. Nothing is changed.

**Storage.** Disks grow as they are written to. The page shows what the disks of each storage pool may grow to, read every half hour.

### Recovery plan

**Availability → Recovery plan** of a cluster is written for the day the panel may be down too: the hosts with their addresses and BMCs, which hosts take over, the VMs in start order with their newest backup, where the backups are, and the steps when everything was off, a host is lost or a VM's disks are. **Print** it, or **Download** it as one file, and keep it where you reach it without these hosts. It has logins but no passwords. It is as of the day it was made: print it anew when hosts, VMs or backups have changed. **E-mail** sends it by itself each month, and about an hour after the last change of hosts, redundancy groups, start order or backup targets. Choose a mailbox that is not on these hosts.

### Readiness

**Availability → Readiness** of a cluster asks, when you press **Check now**, all that a failover, a power cut or a restore will need, and lists what to fix first:

- whether each host answers, and its BMC, so that a lost host can be switched off
- whether the other hosts reach it over SSH and can tell that it is really gone
- whether its clock agrees with the panel's
- whether there is room for the redundant VMs, and whether another host has their disks and networks, as last looked at
- whether its redundancy groups have a start order
- whether each VM has a new enough backup, and the panel too
- whether anybody is told when something happens

- whether a failover was tried for real, and how the last one went

The check runs as a job: you can leave the page while it asks.

Nothing is changed, moved or restarted. **Commands to start with** under a finding look closer or put it right. They are for openSUSE and SLES; RHEL has the same but for `zypper`.

The panel asks again every week by itself. When something that was in order is not any more, the event **Cluster no longer ready to lose a host** tells the notification targets that have it.

When nothing is left to fix, try it for real: [the failover drill](#if-a-host-fails) forces one VM off and starts it on another host. What came of the last ten is on the host's **If this host fails** page.

### Which VMs a schedule is for

Backup schedules and snapshot schedules choose their VMs in the same way: single VMs, every VM in a VM group of the inventory (with the groups inside it), every VM with a tag, or every VM of a host. The form tells which VMs that is now, and which of them another schedule has already. **New VM** tells which schedule will back the VM up, or lets you choose one. The list of schedules warns of one that has no VM now. The last three follow by themselves: a new VM in the group is backed up from the next night. When you rename or move a VM group, they follow; one that is used by any of them cannot be removed.

### Switching a host off and on

**Power** on a host's page shuts a host down or restarts it, once it is in maintenance and no VM runs on it. It goes over SSH, and the SSH user must be allowed to. A host with a BMC can be switched on there too, and asked to shut down if SSH does not do it. A host switched off this way opens no alarm. There is no schedule for it.

**Find it through the host** in the host's form asks the host over SSH, with `ipmitool` or `ipmiutil`, for the address and the login of its BMC. This also happens by itself when you open **Advanced** and no address is written. The password you write yourself: a BMC does not tell it. The panel still talks to the BMC over the network, because a host that is off or has failed cannot be asked. For that it uses its own `ipmitool`, so switching the power does not need the tools on the host. Give a BMC with an address from DHCP a fixed one.

**Test the BMC** in the host's form tells whether the address, login and password work before you save.

### If a host fails

A host's **More → If this host fails** shows, for each VM that runs there, which other host of the cluster could take it now, by memory, disks, networks and devices. Nothing is moved. The links are on the **Availability** page too.

**Failover drill** on the same page asks now, without stopping anything, all that the panel needs when the host is lost: whether its BMC answers, whether another host can tell that it is gone, and where each VM would start and in which order. **Try it for real with one VM** forces off one VM that you choose, as in a crash, and starts it on the other host. Use one that nobody needs at the time.

**By itself** the panel starts the redundant VMs of a [redundancy group](#redundancy-groups) when a host has been silent for 15 minutes, or what you set under **A host is lost after** (3 to 240 minutes) for the redundancy group of the host. Set it longer than your hosts take to restart. A VM that runs on two hosts destroys its disks, so all of this must be true first:

* no other host is silent, but for those of the same side of the redundancy group, or of A and B where you turned that on for C, and those outside the group while the hosts of the group that answer reach each other;
* another host of the cluster, asked over SSH, does not reach it either;
* none of its VMs' disks was written to since;
* its BMC says that it is switched off. When it is on, the panel switches it off, at once, as if its cable were pulled.

The host is then put in maintenance, and its VMs start on the others:

* **Where**: on the hosts that the networks, disks and memory allow, the one with the most memory left first.
* **In which order**: that of [the start order](#start-order), such as DNS and domain controllers first. The next place waits until the VMs of the one before run and its seconds are over. VMs without a place come last. The first also get their room first. A VM that does not start keeps none waiting.

If the panel itself runs as a VM in such a cluster, it cannot start itself: run it elsewhere.

**When the host is back** it stays in maintenance. **End maintenance** on its page removes the old copies of the VMs and moves them back live. With **Move the VMs back by itself** for its redundancy group the panel does that once the host has answered for ten minutes.

**What happened** is kept, step by step with the times, on the Availability page and on the host's page.

A VM that did not start is tried again, up to three times. When something is missing, the panel does nothing and sends the event **VMs of a lost host started elsewhere, or not** with the reason. **Without a BMC, or with one that does not answer, you do it yourself.** That is so too when the whole host has no power. An hour after that time the panel no longer starts by itself.

**Put a host in maintenance before you restart it by hand.** The panel cannot tell a slow restart from a failure, and would switch the host off when the time is over. A host that is in maintenance, or that you shut down or restart from the panel, is left alone.

By hand, the same page starts the VMs you choose, once its BMC says that it is off or you confirm it. Before each VM starts, whoever asked for it, the panel checks that

* nothing of the host answers, neither libvirt nor its SSH port;
* the VM is on no other host the panel knows, and the new host has its networks and can run it;
* every disk is a file on network storage (NFS, CephFS, GFS2, OCFS2, Lustre or CIFS), read over SSH on the new host;
* no disk was written to more than a minute after the host was lost.

These checks do not replace switching the power off: an idle VM may not write for a long time.

**With a BMC** (IPMI over the network), the panel switches the power itself. It asks every BMC every 30 minutes, and **Health → Needs attention** and the event **BMC does not answer** tell when one no longer does, or its password no longer works: that is better known before the host is lost. Write the BMC's address, login and password under **Advanced** in the host's form. The page then shows whether the BMC answers, and once the host is lost it offers **Switch the host off**, at once, as if its cable were pulled. No VM starts elsewhere while the BMC says that the host is on. When it says that the host is off, you no longer have to confirm it. A BMC that does not answer, as when the whole host has no power, leaves that to you. The BMC's user needs the operator or administrator role, and IPMI over LAN turned on. IPMI's own protection is weak: keep the BMC on a management network the panel reaches. Its password is kept in the panel's database, as the hosts' passwords are, and is not shown again.

**What a VM starts with.** When its host is gone, so are the files that define the VM there. The panel keeps them itself:

| What | Of which VMs | When it is read |
| --- | --- | --- |
| Its settings (the libvirt XML), without the console's password | All | When a host is added, about every five minutes, and after a change in the panel. The last 50 versions are kept |
| Its UEFI settings (NVRAM) and what its TPM holds | The redundant ones | Within about a minute after you add them to a group, then every 15 minutes |

The second row is read over SSH from `/var/lib/libvirt/qemu/nvram` and `/var/lib/libvirt/swtpm`, so the SSH user must be root or may use `sudo` without a password. It is kept in the panel's database, encrypted as the [stored passwords](configuration.md#stored-passwords) are, and deleted when the VM no longer needs it. A TPM can hold the keys of an encrypted disk: guard the panel and its backups accordingly. **Redundancy** in the VM's settings shows what is saved and what is missing.

You do nothing for this but add the VM to a redundancy group. A VM that never started has no such files yet: nothing is missing, and it starts elsewhere as a new one would.

A VM without such a copy takes the TPM of its newest backup, as does one whose backup is newer than the copy. What the guest put in its TPM since is gone, so have the BitLocker recovery key of a Windows VM at hand. A VM with a TPM and neither copy nor backup, a host device, an encrypted disk or a disk that is no file cannot be started elsewhere. Without a copy of its UEFI settings it starts with new ones. It gets a new console password, and no media that the new host does not have. The disks are never copied: they must be on storage that both hosts reach.

The lost host is put in maintenance. **Keep it away from the shared storage when you start it again**, until the panel reaches it: libvirt starts VMs with autostart as soon as the host boots. Once it answers, the panel turns off the autostart of the VMs that moved, tells at once if one runs on both hosts, and offers to remove the old copies. Their disks stay.

The inventory warning triangle identifies an external snapshot limitation detected during host sampling. Open the VM to check its current disk definitions. A qcow2 format alone does not establish a file-backed disk.

Once a day the panel asks this of every host with redundant VMs, while all hosts of the cluster answer and none is in maintenance. **Health → Needs attention** then lists a host with running VMs that fit on no other, and why is behind **See why**. It asks again each hour while there are some. **Acknowledge** hides a host until other VMs of it no longer fit.

## Start order

The job worker starts the VMs, apart from the jobs, so a queue of backups does not hold them up. Run the panel on a machine that is not one of these hosts.

Each redundancy group has its own order: **Set an order** on its card on the Availability page. Drag the VMs into order, or move them with the arrows; under **Settings** a VM can start together with the one above it, wait some seconds before the next, or wait until its guest agent answers, for at most ten minutes. Without an order, all VMs of the group start at once.

The order holds when a host fails and its VMs start on the other side, and when a host has restarted: then the panel starts those of its VMs that ran before. Hosts that start at the same time, as after a power cut, wait for each other's lower numbers, at most ten minutes in all. The panel tries a VM for five minutes, as its storage may come up after the host. VMs that stopped in the quarter of an hour before the restart start again too, as a host that restarts in good order shuts its VMs down first; one that was shut down in the panel stays off. A host in maintenance is left alone.

A VM with a place in the order has no autostart, as its host would start it at once: the panel turns it off, and on again when you remove the order. Without the panel nothing starts these VMs.

While VMs are being started, the page says so, and **Stop here** leaves those that are still off as they are. Notification targets can choose **VMs started in order**.

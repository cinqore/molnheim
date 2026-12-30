"""Inventory branches and matching list scopes share the same placement fields."""
from urllib.parse import urlencode

from django.db.models import Case, Count, IntegerField, Q, When, prefetch_related_objects
from django.http import Http404
from django.shortcuts import render
from django.urls import reverse
from django.utils.translation import gettext as _

from .models import Cluster, Compute, Datacenter, Organization, Tag


MANY = 500  # hosts and VMs: a tree of more has only the cluster that is open, and reads another as it is opened
FOUND = 60  # of each kind that a search of such a tree shows


def many():
    """Whether there are more hosts and VMs than one page lists."""
    from instances.models import Instance

    return Compute.objects.count() + Instance.objects.filter(is_template=False).count() > MANY


def group_members(vms, group):
    """Match the full path or a descendant, excluding siblings with a common prefix."""
    return vms.filter(Q(vm_group=group) | Q(vm_group__startswith=group + " / "))


def branches(hosts, clusters):
    """Include empty organizations, sites and legacy sites without an owner."""
    pairs = set(Organization.objects.values_list("name", "site"))
    pairs.update((c.customer, c.datacenter) for c in clusters)
    pairs.update((h.customer, h.site_name) for h in hosts)
    linked = {site for _, site in pairs}
    pairs.update(("", site) for site in Datacenter.names(hosts) if site not in linked)
    return pairs


def scoped(request, hosts):
    if not request.user.is_superuser or not ({"site", "customer"} & request.GET.keys()):
        return hosts
    prefetch_related_objects(hosts, "tags")
    q = request.GET
    return [h for h in hosts if ("site" not in q or h.site_name == q["site"])
            and ("customer" not in q or h.customer == q["customer"])
            and ("cluster" not in q or h.cluster == q["cluster"])
            and ("node" not in q or str(h.pk) == q["node"])]


def detail(request, host, vm=None):
    if not request.user.is_superuser:
        return {}
    scope = dict(site=host.site_name, customer=host.customer, cluster=host.cluster)
    if not vm or not host.cluster:
        scope["node"] = str(host.pk)
    if vm and vm.vm_group:
        scope["group"] = vm.vm_group
    return tree(request, list(Compute.objects.order_by("name")), selected=scope, current=vm)


def tree(request, hosts, rows=(), selected=None, current=None, summarize=False):
    if not request.user.is_superuser:
        return {}
    from instances.dashboard import latest
    from instances.models import Instance

    prefetch_related_objects(hosts, "tags")
    from instances.activity import inventory_activity

    activities = inventory_activity()
    states = {row.pk: getattr(row, "info", None) for row in rows}
    samples = {h.pk: h for h in latest()}
    scope = selected or {k: request.GET[k] for k in ("site", "customer", "cluster", "node", "group", "logical") if k in request.GET}
    organizations = {}
    saved_clusters = list(Cluster.objects.all())
    large = many()
    # of a large inventory: the one place whose hosts and VMs are in the page
    opened = (scope.get("customer"), scope.get("site"), scope.get("cluster", "")) if large else None

    def shut(path):
        """Whether that site or cluster is read once it is opened."""
        return large and any(path.get(key, "") != value for key, value in zip(("customer", "site", "cluster"), opened) if key in path)

    def child(nodes, kind, name, path):
        return nodes.setdefault((kind, path.get("customer"), name), dict(kind=kind, name=name, query=urlencode(path),
            active=not current and path == scope, children={}, vms=[], count=0))

    def parent(site, org="", cluster=""):
        organization = child(organizations, "organization", org or "Default", {"customer": org})
        if not site:
            return
        path = {"site": site, "customer": org}
        node = child(organization["children"], "site", site, path)
        lineage = [organization, node]
        node["later"] = shut(path)
        if cluster:
            path["cluster"] = cluster
            lineage.append(child(node["children"], "cluster", cluster, path))
            lineage[-1]["later"] = shut(path)
        return path, lineage

    def section(cluster, path, kind):
        label = _("Physical") if kind == "physical" else _("Logical")
        if kind == "logical":
            path = dict(path, logical="1")
        branch = child(cluster["children"], kind, label, path)
        branch.update(active=kind == "logical" and path == scope, cluster_id=cluster.get("pk"))
        return branch

    def folder(root, path, group, increment=0):
        names = []
        for part in group.split(" / "):
            names.append(part)
            full = " / ".join(names)
            node = child(root["children"], "group", part, dict(path, group=full))
            node.update(cluster_id=root.get("cluster_id"), full=full)
            node["count"] += increment
            root = node
        return root

    for org, site in branches(hosts, saved_clusters):
        parent(site, org)
    group_names = set()
    for saved in saved_clusters:
        path, lineage = parent(saved.datacenter, saved.customer, saved.name)
        if saved.is_default:
            for node in lineage:
                node["protected"] = True
        lineage[-1]["pk"] = saved.pk
        if lineage[-1]["later"]:
            continue
        section(lineage[-1], path, "physical")
        logical = section(lineage[-1], path, "logical")
        for group in saved.vm_groups:
            folder(logical, path, group)
        if current and saved.contains(current.compute):
            group_names.update(saved.vm_groups)

    guests_by_host, counted, inside = {}, {}, hosts
    if large:
        counted = dict(Instance.objects.filter(is_template=False).order_by().values_list("compute").annotate(Count("pk")))
        inside = [host for host in hosts if (host.customer, host.site_name, host.cluster) == opened]
    for vm in Instance.objects.filter(compute__in=inside, is_template=False).only(
                "pk", "name", "compute_id", "vm_group", "uuid", "is_template", "config_differs", "disk_warning", "agent_issue",
                "disk_acknowledged", "agent_acknowledged").order_by("name"):
        guests_by_host.setdefault(vm.compute_id, []).append(vm)
    title = [scope.get("customer") or "Default"] if "customer" in scope else []
    title.extend([scope.get("site"), scope.get("cluster")])
    for host in hosts:
        path, lineage = parent(host.site_name, host.customer, host.cluster)
        for node in lineage:
            node["has_hosts"] = True
        if str(host.pk) == scope.get("node"):
            title.append(host.name)
        sample = samples.get(host.pk)
        if summarize:
            for ancestor in lineage:
                ancestor.setdefault("members", []).append((host, sample.sample if sample and sample.fresh and sample.sample.online else None))
        if large and (host.customer, host.site_name, host.cluster) != opened:
            for node in lineage:
                node["count"] += counted.get(host.pk, 0)
            continue
        physical = section(lineage[-1], path, "physical")
        physical["count"] += 1
        logical = section(lineage[-1], path, "logical")
        node = child(physical["children"], "host", host.name, dict(path, node=str(host.pk)))
        node["pk"] = host.pk
        node["off"] = host.off_since is not None
        node["online"] = sample.sample.online if sample and sample.fresh else None
        members = guests_by_host.get(host.pk, [])
        for node in lineage:
            node["count"] += len(members)
        logical["count"] += len(members)
        for vm in members:
            node = logical
            if vm.vm_group:
                if current and (current.compute_id == host.pk or current.compute.shares_cluster(host)):
                    group_names.add(vm.vm_group)
                node = folder(logical, path, vm.vm_group, 1)
            vm.activity = activities.get(str(vm.uuid))
            vm.tree_host = host.name
            vm.tree_info = states.get(vm.pk)
            node["vms"].append(vm)

    def ordered(nodes):
        for node in nodes.values():
            node["children"] = ordered(node["children"])
            node["vms"].sort(key=lambda vm: vm.name.casefold())
        return sorted(nodes.values(), key=lambda node: (node["kind"] != "physical", node["name"].casefold()))

    logical = scope.get("logical") == "1" and not scope.get("group")
    title.append(_("Logical") if logical else scope.get("group"))
    physical = {k: v for k, v in scope.items() if k not in ("group", "logical")}
    active_cluster = next((c.pk for c in saved_clusters if physical == {
        "site": c.datacenter, "customer": c.customer, "cluster": c.name}), None)
    return {"branches": ordered(organizations), "large_inventory": large, "scope_query": urlencode(scope),
            "scope_title": " / ".join(filter(None, title[2:] if active_cluster else title)), "active_cluster": active_cluster,
            "cluster_place": [(name, reverse("computes") + "?" + urlencode(query)) for name, query in (
                (physical["customer"], {"customer": physical["customer"]}),
                (physical["site"], {"customer": physical["customer"], "site": physical["site"]})) if name] if active_cluster else [],
            "physical_query": urlencode(physical),
            "group_names": sorted(group_names), "current_vm": current, "scope_group": scope.get("group") or logical, "logical_root": logical}


def branch(request):
    """What is below a site or a cluster of a large inventory, for the tree that opens it."""
    q = request.GET
    scope = {key: q[key] for key in ("site", "customer", "cluster") if key in q}
    if not {"site", "customer"} <= scope.keys():
        raise Http404
    nodes = tree(request, list(Compute.objects.order_by("name")), selected=scope)["branches"]
    for kind, name in (("organization", scope["customer"] or "Default"), ("site", scope["site"]), ("cluster", scope.get("cluster"))):
        if name is not None:
            nodes = next((node["children"] for node in nodes if (node["kind"], node["name"]) == (kind, name)), None)
            if nodes is None:
                raise Http404
    return render(request, "fleet_branch.html", {"branches": nodes})


def picked(request):
    """(the hosts of the scope the address asks for or None, what scope_select.html shows): ?scope=org:<name> or a cluster's number, or as a cluster's page
    links to a list, ?cluster=<its place>."""
    clusters, fleet = list(Cluster.objects.order_by("customer", "datacenter", "name")), Compute.objects.prefetch_related("tags")
    scope, hosts = request.GET.get("scope", ""), None
    if not scope and request.GET.get("cluster"):
        scope = next((str(cluster.pk) for cluster in clusters if " / ".join((cluster.customer or "Default", cluster.datacenter, cluster.name)) == request.GET["cluster"]), "")
    if scope.startswith("org:"):
        hosts = list(fleet.filter(customer=scope[4:]))
    elif scope:
        cluster = next((cluster for cluster in clusters if str(cluster.pk) == scope), None)
        if cluster is None:
            raise Http404
        hosts = [host for host in fleet if cluster.contains(host)]
    return hosts, {"scopes": clusters, "selected_scope": scope, "orgs": sorted({cluster.customer for cluster in clusters}, key=str.casefold)}


def having(vms, words, places=True):
    """Those of the VMs whose name, group, UUID, tags or place have every one of the words. places: False for a user who is not told of the hosts."""
    for word in words:
        if not places:
            vms = vms.filter(Q(name__icontains=word) | Q(uuid__startswith=word))
            continue
        vms = vms.filter(Q(name__icontains=word) | Q(vm_group__icontains=word) | Q(uuid__startswith=word) | Q(compute__name__icontains=word) | Q(compute__customer__icontains=word) | Q(compute__cluster__icontains=word)
                         | Q(compute__datacenter__icontains=word) | Q(pk__in=Tag.objects.filter(name__iexact=word).values("instances")))
    return vms


def matching(words):
    """(clusters, hosts, VMs) that have every one of the words in their name or place."""
    from instances.models import Instance

    clusters, hosts = Cluster.objects.order_by("name", "customer", "datacenter"), Compute.objects.order_by("name")
    for word in words:
        place = Q(customer__icontains=word) | Q(datacenter__icontains=word)
        clusters = clusters.filter(Q(name__icontains=word) | place)
        hosts = hosts.filter(Q(name__icontains=word) | Q(hostname__icontains=word) | Q(cluster__icontains=word) | place)
    first = words[0] if words else ""
    # a name that has the first word comes before a place that has it
    clusters, hosts, vms = (rows.annotate(away=Case(When(name__icontains=first, then=0), default=1, output_field=IntegerField())).order_by("away", *rows.query.order_by)
                            for rows in (clusters, hosts, having(Instance.objects.filter(is_template=False).order_by("name"), words)))
    return clusters, hosts, vms


def find(request):
    """The clusters, hosts and VMs of a large inventory that have every word asked for, or are as the filter says: a flat list."""
    from instances.activity import inventory_activity

    words, mode = request.GET.get("q", "").split()[:5], request.GET.get("mode", "")
    clusters, hosts, vms = matching(words)
    vms = vms.select_related("compute")
    activities = inventory_activity()
    if mode in ("pin", "recent"):
        vms = vms.filter(uuid__in=request.GET.get("uuids", "").split(",")[:200])
    elif mode == "busy":
        vms = vms.filter(uuid__in=list(activities))
    elif mode == "warning":
        vms = vms.filter(Q(config_differs=True) | Q(disk_acknowledged=False) & ~Q(disk_warning="") | Q(agent_acknowledged=False) & ~Q(agent_issue=""))
    elif mode in ("1", "5"):
        vms = vms.filter(running_id="") if mode == "5" else vms.exclude(running_id__in=("", "?"))
    if mode or not words:
        hosts, clusters = hosts.none(), clusters.none()
    if not mode and not words:
        vms = vms.none()
    total = clusters.count() + hosts.count() + vms.count()
    clusters, hosts, vms = list(clusters[:FOUND]), list(hosts[:FOUND]), list(vms[:FOUND])
    kept = {(cluster.customer, cluster.datacenter, cluster.name): cluster.pk for cluster in Cluster.objects.all()} if vms else {}
    for vm in vms:
        vm.activity, vm.tree_host = activities.get(str(vm.uuid)), vm.compute.name
        vm.tree_cluster = kept.get((vm.compute.customer, vm.compute.site_name, vm.compute.cluster))
    return render(request, "fleet_found.html", {"clusters": clusters, "hosts": hosts, "vms": vms, "total": total, "shown": len(clusters) + len(hosts) + len(vms)})


def choose_host(hosts, rule):
    """Rank eligible hosts by running allocations, with stable ties."""
    if rule == "manual":
        return None
    ranked = []
    for host in hosts:
        if host.status is not True or host.maintenance or host.read_only:
            continue
        data = host.shown_capacity
        if not data or not data.get("memory") or not data.get("cpus"):
            continue
        ram, cpu = data["memory"], data["cpus"]
        used = data.get("assigned", {}).get("running")
        allocated = data.get("vcpus", {}).get("running")
        if used is None or allocated is None or used >= ram:
            continue
        pressure = max(used / ram, allocated / cpu)
        score = {"memory": used - ram, "cpu": allocated - cpu, "balanced": pressure}[rule]
        ranked.append((score, pressure, host.pk))
    return min(ranked)[2] if ranked else None


def cluster_totals(scope, computes, instances, loads, sizes):
    """Include empty clusters and count capacity only where hosts reported it."""
    from collections import Counter

    running = Counter(vm.compute_id for vm in instances if vm.info and vm.info[0] == 1)
    rows = {}

    def row(site, customer, cluster):
        key = (site, customer, cluster)
        query = dict(site=site, customer=customer, cluster=cluster)
        return rows.setdefault(key, dict(query=urlencode(query), placement=" / ".join((customer or "Default", site, cluster)),
                                         hosts=0, online=0, running=0, memory=0, capacity=0, vcpus=0, cpus=0,
                                         maintenance=0))

    if "node" not in scope:
        for saved in Cluster.objects.all():
            path = dict(site=saved.datacenter, customer=saved.customer, cluster=saved.name)
            if all(path[k] == v for k, v in scope.items()):
                row(**path)
    for host in computes:
        total = row(host.site_name, host.customer, host.cluster)
        total["hosts"] += 1
        total["maintenance"] += int(bool(host.maintenance))
        if host.pk in sizes:
            memory, cpus = sizes[host.pk]
            assigned, vcpus = loads[host.pk]
            total["online"] += 1
            total["running"] += running[host.pk]
            total["memory"] += assigned * 1024
            total["capacity"] += memory * 1024
            total["vcpus"] += vcpus
            total["cpus"] += cpus
    return [rows[key] for key in sorted(rows)]

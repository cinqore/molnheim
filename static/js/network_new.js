// A new network's steps (network_new.html; vm_wizard.js moves between them): the fields of the chosen type, and the
// names of the networks that the VLANs make.
(() => {
    const form = document.getElementById("network-form"), page = document.getElementById("network-new");
    const switches = JSON.parse(document.getElementById("net-switches").textContent);
    const ipv6 = document.getElementById("net_ipv6"), name = document.getElementById("net_name");
    const ovs = document.getElementById("net_ovs"), bridge = document.getElementById("net_bridge"), vlans = document.getElementById("net_vlans");
    const names = form.querySelector("[data-names]");
    const one = name.labels[0].textContent;
    let mode = "";
    function numbers(text) {  // null where it is no list of VLANs
        const found = new Set();
        for (const part of text.trim().replace(/\s*-\s*/g, "-").split(/[\s,;]+/).filter(Boolean)) {
            const ends = /^(\d{1,4})(?:-(\d{1,4}))?$/.exec(part), first = ends ? Number(ends[1]) : 0, last = ends ? Number(ends[2] || ends[1]) : 0;
            if (first < 1 || last < first || last > 4094) return null;
            for (let id = first; id <= last; id++) found.add(id);
        }
        return found.size > 64 ? null : [...found].sort((a, b) => a - b);
    }
    function show() {
        const tagged = mode === "bridge" && ovs.checked;
        form.querySelector("[data-vlans]").hidden = vlans.disabled = !tagged;
        const ids = tagged ? numbers(vlans.value) : [];
        vlans.setCustomValidity(ids ? "" : vlans.dataset.wrong);
        const many = Boolean(ids && ids.length);
        name.labels[0].textContent = many ? name.dataset.many : one;
        if (many && !name.value) name.value = name.dataset.stem;
        names.hidden = !many;
        if (many) names.textContent = names.dataset.text + " " + ids.slice(0, 8).map(id => name.value + id).join(", ") + (ids.length > 8 ? " … (" + ids.length + ")" : "");
        const fields = document.getElementById("net_ipv6_fields");
        fields.hidden = !ipv6.checked;
        for (const input of fields.querySelectorAll("input")) input.disabled = !ipv6.checked;
        document.getElementById("net_subnet6").required = ipv6.checked;
    }
    for (const field of [ovs, ipv6]) field.addEventListener("change", show);
    for (const field of [vlans, name]) field.addEventListener("input", show);
    bridge.addEventListener("input", () => { if (bridge.value in switches) ovs.checked = true; show(); });
    choiceDialog(page, "forward", chosen => {
        mode = chosen;
        document.getElementById("net_subnet").required = mode === "nat" || mode === "route";
        show();
    });
})();

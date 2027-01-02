// The first step of an import from a connected VMware server: its VMs are read after the page is shown, as a large vCenter takes some seconds.
(() => {
    const form = document.getElementById("import-server");
    const place = form.querySelector("[data-vms]");
    const button = form.querySelector(".steps-foot button");
    const chosen = form.querySelector("[data-chosen]");
    const servers = form.querySelector("select[name=server]");
    const most = Number(form.dataset.most);

    function count() {
        const ticked = form.querySelectorAll("[name=vm]:checked").length;
        button.disabled = !ticked || ticked > most;
        chosen.textContent = ticked > most ? chosen.dataset.many : ticked ? chosen.dataset.one.replace("%(count)s", ticked) : "";
    }
    async function read(again = "") {
        const notice = panelFeedback.notice(place);
        panelFeedback.loading(notice);
        count();
        try {
            const list = await panelFeedback.fragment(place.dataset.url + again, "[data-list]", 120000);
            place.replaceChildren(list);
            findRows(list.querySelector("[data-find-rows]"));
            list.querySelector("[data-again]").onclick = () => read("?again=1");
        } catch {
            panelFeedback.failed(notice, () => read(again));
        }
    }
    form.addEventListener("change", event => {
        if (event.target === servers) {
            form.querySelectorAll("[name=vm]").forEach(box => { box.checked = false; });
            form.submit();
        } else count();
    });
    read();
})();

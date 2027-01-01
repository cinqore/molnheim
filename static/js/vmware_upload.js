// The choice of exports of VMware, one or several: they are sent as soon as they are dropped or chosen. In the side panel the page beneath sends
// them (upload_send.js), so that the upload goes on when the panel is closed.
(() => {
    const form = document.getElementById("vmware-upload");
    const field = document.getElementById("vmware-files");
    const error = form.querySelector("[data-error]");
    const drop = form.querySelector(".drop-files");
    const next = key => form.dataset.next.replace(form.dataset.nobody, key);
    const here = new Set();  // the exports chosen since the page was opened
    document.querySelectorAll("[data-upload]").forEach(link => { link.href = next(link.dataset.upload); });

    const base = name => name.replace(/\.[^.]+$/, "").toLowerCase();
    // [the exports: {name, files}, what is wrong with the choice]
    function exportsOf(chosen) {
        const files = [...chosen].filter(file => /\.(ova|ovf|vmdk)$/i.test(file.name));  // a manifest or a certificate is not needed
        const of = ending => files.filter(file => file.name.toLowerCase().endsWith(ending));
        if (!files.length) return [[], chosen.length ? form.dataset.wrong : ""];
        const groups = of(".ova").map(file => ({name: file.name, files: [file]}));
        const described = of(".ovf").map(file => ({name: file.name, files: [file]}));
        const loose = [];
        for (const disk of of(".vmdk")) {
            // vSphere calls the disks of web.ovf web-1.vmdk, or web-disk1.vmdk
            const owner = described.length === 1 ? described[0] : described.filter(one => base(disk.name).startsWith(base(one.name)))
                .sort((a, b) => b.name.length - a.name.length)[0];
            (owner?.files || loose).push(disk);
        }
        if (described.some(one => one.files.length < 2)) return [[], form.dataset.more];
        if (loose.length) {
            const heads = loose.filter(file => !/-(flat|ctk|delta|s\d{3}|f\d{3})\.vmdk$/i.test(file.name));
            if (described.length || heads.length > 1) return [[], form.dataset.wrong];
            groups.push({name: (heads[0] || loose[0]).name, files: loose});
        }
        return [[...groups, ...described], ""];
    }
    function begin(files) {
        const [exports, why] = exportsOf(files);
        error.textContent = why;
        error.hidden = !why;
        if (!exports.length) return;
        for (const one of exports) here.add(uploadState.idOf(one.files));
        const sender = uploadState.sender();
        // as a message, the files no longer belong to this page, which may be closed before they are sent
        sender.postMessage({exports}, location.origin);
        form.querySelector(sender === window ? "[data-stay]" : "[data-going]").hidden = false;
    }
    field.addEventListener("change", () => {
        begin([...field.files]);
        field.value = "";
        window.unsavedForms?.forget();
    });
    for (const kind of ["dragenter", "dragover"]) drop.addEventListener(kind, () => drop.classList.add("over"));
    for (const kind of ["dragleave", "drop"]) drop.addEventListener(kind, () => drop.classList.remove("over"));
    // beside the area too: the browser would open the file in place of the page
    for (const kind of ["dragover", "drop"]) document.addEventListener(kind, event => event.preventDefault());
    drop.addEventListener("drop", event => begin([...event.dataTransfer.files]));
    form.addEventListener("submit", event => event.preventDefault());

    // the only one chosen here goes on to its next step by itself
    document.addEventListener("uploads-told", event => {
        const row = here.size === 1 && event.detail.find(({id}) => here.has(id));
        if (!row || row.state !== "done") return;
        here.clear();
        uploadState.leave(row.id);
        location.assign(next(row.upload));
    });
})();

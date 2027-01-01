// The choice of exports of VMware, one or several, which are then sent by a window of their own (upload_window.js).
(() => {
    const form = document.getElementById("vmware-upload");
    const field = document.getElementById("vmware-files");
    const button = form.querySelector("[type=submit]");
    const error = form.querySelector("[data-error]");
    const list = form.querySelector("[data-files]");
    const drop = form.querySelector(".drop-files");
    const next = key => form.dataset.next.replace(form.dataset.nobody, key);
    document.querySelectorAll("[data-upload]").forEach(link => { link.href = next(link.dataset.upload); });

    const base = name => name.replace(/\.[^.]+$/, "").toLowerCase();
    // [the exports: {name, files}, what is wrong with the choice]
    function chosen() {
        const files = [...field.files].filter(file => /\.(ova|ovf|vmdk)$/i.test(file.name));  // a manifest or a certificate is not needed
        const of = ending => files.filter(file => file.name.toLowerCase().endsWith(ending));
        if (!files.length) return [[], field.files.length ? form.dataset.wrong : ""];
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
    field.addEventListener("change", () => {
        const [exports, why] = chosen();
        error.textContent = why;
        error.hidden = !why;
        list.replaceChildren(...exports.map(one => {
            const row = document.createElement("li");
            row.className = "upload-file";
            for (const text of [one.files.map(file => file.name).join(", "), uploadState.size(one.files.reduce((sum, file) => sum + file.size, 0))]) {
                row.append(Object.assign(document.createElement("span"), {textContent: text}));
            }
            return row;
        }));
        button.disabled = !exports.length;
    });
    for (const kind of ["dragenter", "dragover"]) drop.addEventListener(kind, event => { event.preventDefault(); drop.classList.add("over"); });
    for (const kind of ["dragleave", "drop"]) drop.addEventListener(kind, event => { event.preventDefault(); drop.classList.remove("over"); });
    drop.addEventListener("drop", event => {
        field.files = event.dataTransfer.files;
        field.dispatchEvent(new Event("change"));
    });

    const stay = event => event.preventDefault();
    form.addEventListener("submit", event => {
        event.preventDefault();
        event.stopPropagation();
        const [exports] = chosen();
        if (!exports.length) return;
        const other = window.open("", "molnheim-uploads", "popup,width=460,height=420");
        const going = form.querySelector("[data-going]");
        const give = () => {
            other.postMessage({exports}, location.origin);
            going.hidden = false;
            removeEventListener("beforeunload", stay);
        };
        if (!other) {
            uploadSend.add(exports);  // the browser opens no window: this one sends them, and has to stay
            form.querySelector("[data-stay]").hidden = false;
        } else if (other.uploadSend) {
            give();
        } else {
            addEventListener("beforeunload", stay);  // the window that opens has not got the files yet
            addEventListener("message", function ready(message) {
                if (message.source !== other || message.data !== "uploads-ready") return;
                removeEventListener("message", ready);
                give();
            });
            other.location = form.dataset.window;
        }
        window.unsavedForms?.forget();
        field.value = "";
        field.dispatchEvent(new Event("change"));
    });
})();

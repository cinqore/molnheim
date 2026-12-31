// Sends an export of VMware to the panel in parts (instances/vmware_upload.py). What has come is kept there: after a break,
// also of the page, the same files go on where they were.
(() => {
    const form = document.getElementById("vmware-upload");
    const field = document.getElementById("vmware-files");
    const button = form.querySelector("[type=submit]");
    const error = form.querySelector("[data-error]");
    const state = form.querySelector("[data-state]");
    const percent = state.querySelector("[data-percent]");
    const told = state.querySelector("[data-told]");
    const bar = state.querySelector("[data-bar]");
    const list = state.querySelector("[data-files]");
    const lang = document.documentElement.lang || undefined;
    const TRIES = 6;
    let sending = false;

    const next = key => form.dataset.next.replace(form.dataset.nobody, key);
    document.querySelectorAll("[data-upload]").forEach(link => { link.href = next(link.dataset.upload); });

    function size(bytes) {
        const units = ["B", "KiB", "MiB", "GiB", "TiB"];
        let unit = 0;
        while (bytes >= 1024 && unit < 4) { bytes /= 1024; unit++; }
        return new Intl.NumberFormat(lang, {maximumFractionDigits: unit > 2 ? 1 : 0}).format(bytes) + "\u00a0" + units[unit];
    }
    function duration(seconds) {
        const [amount, unit] = seconds < 90 ? [seconds, "second"] : seconds < 5400 ? [seconds / 60, "minute"] : [seconds / 3600, "hour"];
        return new Intl.NumberFormat(lang, {style: "unit", unit, unitDisplay: "long", maximumFractionDigits: unit === "hour" ? 1 : 0}).format(amount);
    }
    const words = (text, values) => text.replace(/%\((\w+)\)s/g, (_all, name) => values[name]);
    function wrong(text) {
        error.textContent = text;
        error.hidden = !text;
    }

    function chosen() {
        const files = [...field.files].filter(file => /\.(ova|ovf|vmdk)$/i.test(file.name));  // a manifest or a certificate is not needed
        const kinds = ending => files.filter(file => file.name.toLowerCase().endsWith(ending)).length;
        if (!files.length) return [files, field.files.length ? form.dataset.wrong : ""];
        if (kinds(".ova") && files.length > 1 || kinds(".ovf") > 1) return [files, form.dataset.wrong];
        if (kinds(".ovf") && !kinds(".vmdk")) return [files, form.dataset.more];
        return [files, ""];
    }
    // the files, as they are and how much of each the panel has
    function draw(files) {
        list.replaceChildren(...files.map(file => {
            const row = document.createElement("li");
            row.className = "upload-file";
            for (const text of [file.name, size(file.size)]) row.append(Object.assign(document.createElement("span"), {textContent: text}));
            row.append(document.createElement("i"));
            return row;
        }));
        state.hidden = !files.length;
    }
    field.addEventListener("change", () => {
        const [files, why] = chosen();
        wrong(why);
        draw(files);
        percent.textContent = "";
        told.textContent = size(files.reduce((sum, file) => sum + file.size, 0));
        button.disabled = Boolean(why) || !files.length;
    });
    const drop = form.querySelector(".drop-files");
    for (const kind of ["dragenter", "dragover"]) drop.addEventListener(kind, event => { event.preventDefault(); drop.classList.add("over"); });
    for (const kind of ["dragleave", "drop"]) drop.addEventListener(kind, event => { event.preventDefault(); drop.classList.remove("over"); });
    drop.addEventListener("drop", event => {
        if (sending) return;
        field.focus();
        field.files = event.dataTransfer.files;
        field.dispatchEvent(new Event("change"));
    });

    function post(url, body, progress) {
        return new Promise((resolve, reject) => {
            const request = new XMLHttpRequest();
            request.open("POST", url);
            request.setRequestHeader("X-CSRFToken", form.querySelector("[name=csrfmiddlewaretoken]").value);
            request.setRequestHeader("X-Requested-With", "XMLHttpRequest");
            request.setRequestHeader("Content-Type", typeof body === "string" ? "application/json" : "application/octet-stream");
            request.timeout = 30 * 60 * 1000;
            if (progress) request.upload.onprogress = event => progress(event.loaded);
            request.onload = () => {
                let data = null;
                try { data = JSON.parse(request.responseText); } catch { /* a page of a proxy */ }
                if (data && (request.status < 300 || request.status === 409)) resolve(data);
                else reject(Object.assign(new Error(data?.error || request.statusText || String(request.status)), {last: Boolean(data) || request.status === 401 || request.status === 413}));
            };
            request.onerror = request.ontimeout = () => reject(new Error(form.dataset.lost));
            request.send(body);
        });
    }

    async function send(files) {
        const started = await post(form.action, JSON.stringify({files: files.map(file => ({name: file.name, size: file.size}))}));
        const total = files.reduce((sum, file) => sum + file.size, 0);
        const got = started.files.map(file => file.got);
        const marks = [];  // of the last seconds: how fast it goes
        let shown = 0;
        function show(index, now) {
            const done = got.reduce((sum, one, i) => sum + (i === index ? now : one), 0);
            const at = performance.now();
            if (at - shown < 200 && done < total) return;
            shown = at;
            marks.push([at, done]);
            while (marks.length > 2 && at - marks[0][0] > 15000) marks.shift();
            const speed = (done - marks[0][1]) / Math.max(1, at - marks[0][0]) * 1000;
            const part = total ? done / total : 1;
            percent.textContent = new Intl.NumberFormat(lang, {style: "percent"}).format(Math.floor(part * 100) / 100);
            bar.setAttribute("aria-valuenow", Math.floor(part * 100));
            bar.firstElementChild.style.width = part * 100 + "%";
            list.children[index].style.setProperty("--sent", now / files[index].size);
            list.children[index].classList.toggle("sent", now === files[index].size);
            const texts = [words(form.dataset.of, {done: size(done), total: size(total)})];
            if (speed > 0 && at - marks[0][0] > 2000 && done < total) texts.push(size(speed) + "/s", words(form.dataset.left, {time: duration((total - done) / speed)}));
            told.textContent = texts.join(" · ");
        }
        for (const [index, file] of files.entries()) {
            show(index, got[index]);
            let failed = 0;
            while (got[index] < file.size) {
                const at = got[index];
                try {
                    const answer = await post(`${started.to}${index}/?at=${at}`, file.slice(at, at + started.part), sent => show(index, Math.min(file.size, at + sent)));
                    if (answer.got === at && ++failed > TRIES) throw Object.assign(new Error(form.dataset.lost), {last: true});
                    if (answer.got === at) await new Promise(done => setTimeout(done, 1000));
                    else failed = 0;
                    got[index] = answer.got;
                } catch (problem) {
                    if (problem.last || ++failed > TRIES) throw problem;
                    await new Promise(done => setTimeout(done, Math.min(15000, 1000 * 2 ** failed)));
                }
            }
            show(index, got[index]);
        }
        return started.upload;
    }

    addEventListener("beforeunload", event => { if (sending) event.preventDefault(); });
    form.addEventListener("submit", async event => {
        event.preventDefault();
        event.stopPropagation();
        const [files, why] = chosen();
        if (sending || why || !files.length) return;
        sending = true;
        button.disabled = field.disabled = true;
        drop.hidden = true;
        wrong("");
        state.classList.add("sending");
        try {
            const key = await send(files);
            sending = false;
            told.textContent = form.dataset.done;
            field.disabled = false;
            window.unsavedForms?.forget();
            location.assign(next(key));
        } catch (problem) {
            sending = false;
            state.classList.remove("sending");
            field.disabled = button.disabled = drop.hidden = false;
            button.textContent = form.dataset.again;
            wrong(problem.message);
        }
    });
})();

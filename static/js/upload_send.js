// Sends exports of VMware to the panel in parts (instances/vmware_upload.py), one after another. What has come is kept there: after a break, also
// of the page, the same files go on where they were. It works in a window of its own, so that the other goes on through the panel, or in the page
// of the import where the browser opens none. Its element is [data-send].
window.uploadSend = (() => {
    const place = document.querySelector("[data-send]");
    const TRIES = 6;
    const exports = [];  // {id, files, row}
    let sending = false;

    function post(url, body, progress) {
        return new Promise((resolve, reject) => {
            const request = new XMLHttpRequest();
            request.open("POST", url);
            request.setRequestHeader("X-CSRFToken", document.querySelector("[name=csrfmiddlewaretoken]").value);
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
            request.onerror = request.ontimeout = () => reject(new Error(place.dataset.lost));
            request.send(body);
        });
    }
    // beside what other rows there are, such as one that is done and waits for its next step
    function tell() {
        const mine = exports.map(one => one.row), ids = new Set(mine.map(row => row.id));
        uploadState.write([...uploadState.read().rows.filter(row => !ids.has(row.id) && row.state === "done"), ...mine]);
    }
    async function send({files, row}) {
        const started = await post(place.dataset.send, JSON.stringify({files: files.map(file => ({name: file.name, size: file.size}))}));
        const got = started.files.map(file => file.got);
        const marks = [];  // of the last seconds: how fast it goes
        let shown = 0;
        function show(index, now) {
            const at = performance.now();
            row.done = got.reduce((sum, one, i) => sum + (i === index ? now : one), 0);
            marks.push([at, row.done]);
            while (marks.length > 2 && at - marks[0][0] > 15000) marks.shift();
            row.speed = at - marks[0][0] > 2000 ? Math.max(0, (row.done - marks[0][1]) / (at - marks[0][0]) * 1000) : 0;
            if (at - shown < 400 && row.done < row.total) return;
            shown = at;
            tell();
        }
        for (const [index, file] of files.entries()) {
            show(index, got[index]);
            let failed = 0;
            while (got[index] < file.size) {
                const at = got[index];
                try {
                    const answer = await post(`${started.to}${index}/?at=${at}`, file.slice(at, at + started.part), sent => show(index, Math.min(file.size, at + sent)));
                    if (answer.got === at && ++failed > TRIES) throw Object.assign(new Error(place.dataset.lost), {last: true});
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
    async function work() {
        if (sending) return;
        sending = true;
        const alive = setInterval(tell, 5000);  // a slow part tells nothing for long
        let one;
        while ((one = exports.find(({row}) => row.state === "waits"))) {
            one.row.state = "sends";
            tell();
            try {
                one.row.upload = await send(one);
                one.row.state = "done";
            } catch (problem) {
                one.row.state = "failed";
                one.row.error = problem.message;
            }
            tell();
        }
        clearInterval(alive);
        sending = false;
        place.dispatchEvent(new CustomEvent("sent", {detail: exports.every(({row}) => row.state === "done")}));
    }
    addEventListener("beforeunload", event => { if (sending) event.preventDefault(); });
    document.addEventListener("click", event => {
        const button = event.target.closest("[data-uploads] [data-again]");
        const one = button && exports.find(({row}) => row.id === button.closest("[data-id]").dataset.id);
        if (!one) return;
        Object.assign(one.row, {state: "waits", error: ""});
        work();
    });
    return {
        add(groups) {
            for (const {name, files} of groups) {
                const id = files.map(file => `${file.name}:${file.size}`).join("|");
                const before = exports.find(({row}) => row.id === id);
                if (before && before.row.state !== "failed") continue;
                if (before) exports.splice(exports.indexOf(before), 1);
                exports.push({files, row: {id, name, state: "waits", done: 0, total: files.reduce((sum, file) => sum + file.size, 0), speed: 0, error: ""}});
            }
            tell();
            work();
        },
    };
})();

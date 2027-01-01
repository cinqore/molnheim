// Sends exports of VMware to the panel in parts (instances/vmware_upload.py), one after another. What has come is kept there: after a break, also
// of the page, the same files go on where they were. The page that lies beneath the side panel does it, or the import itself where it is a page of
// its own. Its element is [data-send].
window.uploadSend = (() => {
    const place = document.querySelector("[data-send]");
    const TRIES = 6;
    const exports = [];  // {files, row}, those that are not done
    const find = id => exports.find(({row}) => row.id === id);
    let sending = false, asked = null;  // the request under way

    function post(url, body, progress) {
        return new Promise((resolve, reject) => {
            const request = new XMLHttpRequest();
            request.open("POST", url);
            request.setRequestHeader("X-CSRFToken", place.querySelector("[name=csrfmiddlewaretoken]").value);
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
            request.onabort = () => reject(Object.assign(new Error(), {last: true}));
            asked = request;
            request.send(body);
        });
    }
    // in the places they have; what is there of other tabs, or is done and waits for its next step, stays
    function tell() {
        const mine = new Map(exports.map(({row}) => [row.id, {...row, at: Date.now()}]));
        const rows = uploadState.read().map(row => {
            const now = mine.get(row.id) || row;
            mine.delete(row.id);
            return now;
        });
        uploadState.write([...rows, ...mine.values()]);
    }
    async function send(one) {
        const {files, row} = one;
        const started = await post(place.dataset.send, JSON.stringify({files: files.map(file => ({name: file.name, size: file.size}))}));
        one.remove = started.remove;
        if (one.stopped) throw new Error();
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
                    if (one.stopped) throw problem;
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
            if (one.stopped) {  // what has come of it is not wanted
                if (one.remove) post(one.remove, "{}").catch(() => { /* it goes by itself after some days */ });
                continue;
            }
            tell();
            if (one.row.state === "done") exports.splice(exports.indexOf(one), 1);
        }
        clearInterval(alive);
        sending = false;
    }
    addEventListener("beforeunload", event => { if (sending) event.preventDefault(); });
    addEventListener("pagehide", () => {
        for (const {row} of exports) Object.assign(row, {state: "stopped", error: ""});
        if (exports.length) tell();
    });
    addEventListener("message", event => {
        if (event.origin === location.origin && event.data?.exports) window.uploadSend.add(event.data.exports);
    });
    return {
        has: id => Boolean(find(id)),
        again(id) {
            Object.assign(find(id).row, {state: "waits", error: ""});
            tell();
            work();
        },
        stop(id) {
            const one = find(id);
            one.stopped = true;
            exports.splice(exports.indexOf(one), 1);
            if (one.row.state === "sends") asked?.abort();
        },
        add(groups) {
            for (const {name, files} of groups) {
                const id = uploadState.idOf(files);
                const before = find(id);
                if (before && before.row.state !== "failed") continue;
                if (before) exports.splice(exports.indexOf(before), 1);
                exports.push({files, row: {id, name, state: "waits", done: 0, total: files.reduce((sum, file) => sum + file.size, 0), speed: 0, error: ""}});
            }
            tell();
            work();
        },
    };
})();

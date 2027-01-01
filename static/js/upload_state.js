// How far the uploads of exports are (upload_send.js writes it), on every page that has a place for it ([data-uploads]): at the foot of the
// window while one works elsewhere in the panel, and in the import itself. They share it through the browser's storage of the panel.
window.uploadState = (() => {
    const key = "molnheim-uploads:" + document.querySelector("[data-uploads]")?.dataset.user;
    const lang = document.documentElement.lang || undefined;
    const QUIET = 15000;  // without word from the window that sends, for so long, it is gone
    const read = () => { try { return JSON.parse(localStorage.getItem(key)) || {at: 0, rows: []}; } catch { return {at: 0, rows: []}; } };
    const size = bytes => {
        const units = ["B", "KiB", "MiB", "GiB", "TiB"];
        let unit = 0;
        while (bytes >= 1024 && unit < 4) { bytes /= 1024; unit++; }
        return new Intl.NumberFormat(lang, {maximumFractionDigits: unit > 2 ? 1 : 0}).format(bytes) + "\u00a0" + units[unit];
    };
    const duration = seconds => {
        const [amount, unit] = seconds < 90 ? [seconds, "second"] : seconds < 5400 ? [seconds / 60, "minute"] : [seconds / 3600, "hour"];
        return new Intl.NumberFormat(lang, {style: "unit", unit, unitDisplay: "long", maximumFractionDigits: unit === "hour" ? 1 : 0}).format(amount);
    };
    const words = (text, values) => text.replace(/%\((\w+)\)s/g, (_all, name) => values[name]);

    function row(place, one, stopped) {
        const part = place.querySelector("template").content.firstElementChild.cloneNode(true);
        const at = name => part.querySelector(`[data-${name}]`);
        const share = one.total ? one.done / one.total : 1;
        part.dataset.id = one.id;
        at("name").textContent = one.name;
        at("percent").textContent = new Intl.NumberFormat(lang, {style: "percent"}).format(Math.floor(share * 100) / 100);
        at("bar").setAttribute("aria-valuenow", Math.floor(share * 100));
        at("bar").firstElementChild.style.width = share * 100 + "%";
        const texts = one.state === "waits" ? [place.dataset.waits] : one.error ? [one.error] : one.state === "done" ? [place.dataset.done]
            : stopped ? [place.dataset.stopped] : [words(place.dataset.of, {done: size(one.done), total: size(one.total)})];
        if (one.state === "sends" && one.speed && !stopped) texts.push(size(one.speed) + "/s", words(place.dataset.left, {time: duration((one.total - one.done) / one.speed)}));
        at("told").textContent = texts.join(" · ");
        part.classList.toggle("done", one.state === "done");
        part.classList.toggle("text-danger", Boolean(one.error));
        at("next").hidden = one.state !== "done";
        at("next").href = place.dataset.next.replace(place.dataset.nobody, one.upload || "");
        at("again").hidden = !one.error;
        at("show").hidden = one.state === "done" || stopped || !at("show").matches("button");
        at("leave").hidden = one.state !== "done" && !stopped;
        return part;
    }
    function draw() {
        const now = read();
        const stopped = Date.now() - now.at > QUIET;
        for (const place of document.querySelectorAll("[data-uploads]")) {
            const rows = now.rows.map(one => row(place, one, stopped && one.state !== "done"));
            const held = place.contains(document.activeElement) && document.activeElement;
            const focus = held && [held.closest("[data-id]")?.dataset.id, held.getAttributeNames().find(name => /^data-(next|again|show|leave)$/.test(name))];
            place.querySelector("[data-rows]").replaceChildren(...rows);
            place.hidden = !rows.length;
            if (focus?.[1]) place.querySelector(`[data-id="${focus[0]}"] [${focus[1]}]:not([hidden])`)?.focus();
        }
    }
    function write(rows) {
        try { localStorage.setItem(key, JSON.stringify({at: Date.now(), rows})); } catch { /* told in this window alone */ }
        draw();
    }
    addEventListener("storage", event => { if (event.key === key) draw(); });
    setInterval(() => { if (read().rows.some(one => one.state !== "done")) draw(); }, 5000);
    document.addEventListener("click", event => {
        const button = event.target.closest("[data-uploads] :is([data-leave],[data-next],[data-show])");
        if (!button) return;
        if ("show" in button.dataset) return void window.open("", "molnheim-uploads");
        write(read().rows.filter(one => one.id !== button.closest("[data-id]").dataset.id));
    });
    draw();
    return {read, write, size};
})();

// What a page asks for once it is shown (instances.trends): the trends of a place, of its VMs, and a group's heatmap. Each is asked for
// when it comes near the screen, and again every ten minutes while nobody is in it.
for (const box of document.querySelectorAll('[data-trends]')) {
    const kept = box.innerHTML;
    let shown = null;
    const load = async () => {
        try {
            const html = await (await panelFetch(box.dataset.trends, AbortSignal.timeout(60000))).text();
            if (html === shown) return;
            box.innerHTML = html;
            if (shown === null) {  // the lines are drawn from the left the first time only
                box.classList.add('trends-new');
                setTimeout(() => box.classList.remove('trends-new'), 1500);
            }
            shown = html;
            window.drawLevelTables?.(box);
            if (box.querySelector('#heatmap')) window.drawHeatmap?.();
        } catch {
            if (shown === null) {
                box.innerHTML = kept;
                for (const slot of box.querySelectorAll('.is-waiting, .skeleton')) slot.remove();
                const notice = document.createElement('div');
                box.append(notice);
                panelFeedback.failed(notice, load);
            }
        }
    };
    new IntersectionObserver((entries, watch) => {
        if (!entries.some(entry => entry.isIntersecting)) return;
        watch.disconnect();
        load();
        setInterval(() => { if (!document.hidden && !window.sessionEnded && !box.matches(':hover, :focus-within')) load(); }, 600000);
    }, {rootMargin: '400px'}).observe(box);
}

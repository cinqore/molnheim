// Small movements when a page opens: bars grow, numbers count up and graphs are drawn from the left. Each plays once,
// not again when a page reads itself anew, and none for those who ask their system for less motion.
(() => {
    if (matchMedia('(prefers-reduced-motion:reduce)').matches) return;
    const root = document.documentElement, ease = part => 1 - (1 - part) ** 3;

    // done once the box is in view: what is further down waits until it is scrolled to
    const seen = window.whenSeen = (box, act) => new IntersectionObserver((entries, watch) => {
        if (!entries.some(entry => entry.isIntersecting)) return;
        watch.disconnect();
        act();
    }, {threshold: .3}).observe(box);

    root.classList.add('arrive');  // the bars and the heatmap: molnheim.css
    document.addEventListener('DOMContentLoaded', () => {
        setTimeout(() => root.classList.remove('arrive'), 1200);
        const started = Date.now();
        const counts = [];
        for (const box of document.querySelectorAll('.fleet-tile > strong, .fleet-tile > div > strong, .pool-ring strong, .host-page .fs-4')) {
            const text = box.childElementCount ? '' : box.textContent, found = text.match(/^(\D*)(\d{1,6})([\s\S]*)$/);
            if (found && Number(found[2]) > 1 && !/^[^\d]\d{3}/.test(found[3])) counts.push({box, text, before: found[1], number: Number(found[2]), after: found[3]});
        }
        const count = () => {
            const part = Math.min(1, (Date.now() - started) / 600);
            for (const one of counts) {
                if (one.shown !== undefined && one.box.textContent !== one.shown && one.box.textContent !== one.text) one.gone = true;  // a script has a newer number
                if (one.gone) continue;
                one.shown = one.box.textContent = part < 1 ? one.before + Math.round(one.number * ease(part)) + one.after : one.text;
            }
            if (part < 1) requestAnimationFrame(count);
        };
        if (counts.length && !document.hidden) count();
    });

    const DRAWN = 700, PULSE = 900, drawn = new Set();
    const again = chart => requestAnimationFrame(() => { if (chart.ctx) chart.draw(); });
    const keyOf = canvas => canvas.id || (canvas.getAttribute('aria-label') || '') + (canvas.closest('[data-level]')?.dataset.level || '');
    window.drawnAnew = canvas => drawn.delete(keyOf(canvas));  // a graph of another time is drawn from the left again
    // charts.js registers it for every graph
    window.chartMotion = {
        id: 'motion',
        beforeDatasetsDraw(chart) {
            const own = chart.motion ||= {key: keyOf(chart.canvas)};
            if (own.done || !chart.width || !chart.data.datasets.some(set => set.data.length > 1)) return;
            if (drawn.has(own.key) || document.hidden) {
                own.done = true;
                return;
            }
            if (!own.start) {
                if (own.waits === undefined) {
                    own.waits = true;
                    seen(chart.canvas, () => { own.start = Date.now(); again(chart); });
                    addEventListener('beforeprint', () => { own.done = true; if (chart.ctx) chart.draw(); }, {once: true});
                }
            }
            const part = own.start ? Math.min(1, (Date.now() - own.start) / DRAWN) : 0;
            if (part === 1) {
                own.done = true;
                if (own.key) drawn.add(own.key);
                return;
            }
            const area = chart.chartArea;
            chart.ctx.save();
            chart.ctx.beginPath();
            chart.ctx.rect(area.left - 5, 0, (area.width + 10) * ease(part), chart.height);
            chart.ctx.clip();
            own.clipped = true;
            if (own.start) again(chart);
        },
        afterDatasetsDraw(chart) {
            const own = chart.motion;
            if (own?.clipped) {
                chart.ctx.restore();
                own.clipped = false;
            }
            // a live graph's newest reading sends out a ring as it comes (addPoint)
            const part = (Date.now() - (chart.newest || 0)) / PULSE;
            if (part >= 1) return;
            chart.data.datasets.forEach((set, i) => {
                const point = chart.getDatasetMeta(i).data.at(-1);
                if (!point || point.skip || set.data.at(-1)?.y == null) return;
                chart.ctx.save();
                chart.ctx.globalAlpha = 1 - part;
                chart.ctx.strokeStyle = set.borderColor;
                chart.ctx.lineWidth = 2;
                chart.ctx.beginPath();
                chart.ctx.arc(point.x, point.y, 2 + 9 * ease(part), 0, 2 * Math.PI);
                chart.ctx.stroke();
                chart.ctx.restore();
            });
            again(chart);
        },
    };
    // a small graph that moves on by dx glides there
    window.glide = (path, dx) => path.animate([{transform: `translateX(${dx}px)`}, {transform: 'none'}], {duration: 600, easing: 'ease-out'});
})();

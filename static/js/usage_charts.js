// The use of VMs (instances/usage.py): eight graphs in a [data-usage] element, of one VM with what it is made of, or of several beside each
// other, a line per VM. drawUsage(box, [url], hours) reads and draws; again for another range or other VMs. On a VM's Usage tab the same
// graphs also go on live. The pointer on one graph shows that moment in all of them.
(() => {
    // the columns of a point: instances.usage.COLUMNS, after its time
    const AT = 0, CPU = 1, MEMORY = 2, DISK = 3, NETWORK = 4, WAIT = 5, HELD = 6, SPACE = 7, REQUESTS = 8, DELAY = 9, READ = 10, CAME = 11;
    const rest = (all, part) => point => point[all] === null || point[part] === null ? null : Math.max(0, point[all] - point[part]);
    const own = column => point => point[column] ?? null;
    // total: what the number above the graph and the line of a VM beside others are; parts: the lines of one alone
    const metrics = {
        cpu: {unit: '%', max: 100, total: own(CPU)},
        memory: {unit: '%', max: 100, total: point => point[MEMORY] ?? point[HELD] ?? null, parts: [own(MEMORY), own(HELD)]},
        disk: {unit: 'MB/s', total: own(DISK), parts: [own(READ), rest(DISK, READ)]},
        network: {unit: 'Mbit/s', total: own(NETWORK), parts: [own(CAME), rest(NETWORK, CAME)]},
        requests: {unit: '/s', total: own(REQUESTS)},
        wait: {unit: 'ms', total: own(WAIT)},
        delay: {unit: '%', total: own(DELAY)},
        space: {unit: 'GiB', total: own(SPACE)},
    };
    const DAY = 86400000, LIVE = 600000, STEP = 5000;
    const calm = matchMedia('(prefers-reduced-motion:reduce)').matches;
    const amount = new Intl.NumberFormat(document.documentElement.lang || undefined, {maximumSignificantDigits: 3, useGrouping: false});
    const says = (value, unit) => value === null || value === undefined ? '–' : unit === '%' ? formatPercent(value) : unit === '/s' ? amount.format(value) + '/s' : amount.format(value) + ' ' + unit;
    const several = i => 'hsl(' + (i * 137 + 213) % 360 + ' 70% ' + (getComputedStyle(document.documentElement).getPropertyValue('--chart-lightness').trim() || '40%') + ')';
    const rowsOf = new WeakMap();  // a box's answers, as drawn
    let latest = 0;

    function line(points, value, gap) {
        const data = [];
        for (const point of points) {
            const y = value(point);
            // one reading that has no such figure, as the first after the panel started anew, is no gap; a while without any is: the VM was off, or the worker
            if (y === null) continue;
            if (data.length && point[AT] - data.at(-1).x > gap) data.push({x: data.at(-1).x + 1, y: null});
            data.push({x: point[AT], y});
        }
        return data;
    }

    // the colour of a line fades towards the bottom of the graph
    const wash = colour => context => {
        const {ctx, chartArea} = context.chart;
        if (!chartArea) return 'transparent';
        const fill = ctx.createLinearGradient(0, chartArea.top, 0, chartArea.bottom);
        fill.addColorStop(0, 'color-mix(in srgb, ' + colour + ' 34%, transparent)');
        fill.addColorStop(1, 'color-mix(in srgb, ' + colour + ' 2%, transparent)');
        return fill;
    };

    // the reading nearest to a time, null where the graph has a gap there
    function nearest(data, x, gap) {
        let best = null;
        for (const point of data) if (point.y !== null && (best === null || Math.abs(point.x - x) < Math.abs(best.x - x))) best = point;
        return best && Math.abs(best.x - x) <= gap ? best : null;
    }

    const follow = {  // the line and the dots at the moment that the pointer is on, in every graph of the box
        id: 'follow',
        afterEvent(chart, {event}) {
            const box = chart.canvas.closest('[data-usage], [data-hours]'), area = chart.chartArea;
            const x = event.type === 'mouseout' || event.x < area.left || event.x > area.right ? null : chart.scales.x.getValueForPixel(event.x);
            if (box && box.momentShown !== x) moment(box, x);
        },
        afterDatasetsDraw(chart) {
            const x = chart.moment, {ctx, chartArea} = chart;
            if (x === null || x === undefined) return;
            const at = chart.scales.x.getPixelForValue(x);
            ctx.save();
            ctx.strokeStyle = chart.options.color;
            ctx.globalAlpha = .45;
            ctx.setLineDash([3, 3]);
            ctx.beginPath();
            ctx.moveTo(at, chartArea.top);
            ctx.lineTo(at, chartArea.bottom);
            ctx.stroke();
            ctx.setLineDash([]);
            ctx.globalAlpha = 1;
            for (const set of chart.data.datasets) {
                const point = nearest(set.data, x, chart.gap);
                if (!point) continue;
                ctx.fillStyle = set.borderColor;
                ctx.beginPath();
                ctx.arc(at, chart.scales.y.getPixelForValue(point.y), 4, 0, 2 * Math.PI);
                ctx.fill();
            }
            ctx.restore();
        },
    };

    const chartsOf = box => [...box.querySelectorAll('canvas[data-usage-metric]')].map(canvas => Chart.getChart(canvas)).filter(Boolean);
    function moment(box, x) {
        box.momentShown = x;
        for (const chart of chartsOf(box)) {
            chart.moment = x;
            chart.draw();
            head(chart);
        }
    }

    // the number above a graph: at the pointer's moment, or the last one, or the mean of a past range; with its mean and peak
    function head(chart) {
        const card = chart.canvas.closest('.usage-card'), grid = card.closest('.usage-grid'), {unit} = chart.metric;
        const now = card.querySelector('[data-now]'), range = card.querySelector('[data-range]');
        if (chart.data.datasets.length && chart.many) {
            now.textContent = range.textContent = '';
            return;
        }
        const values = chart.totals.filter(point => point.y !== null);
        const mean = values.length ? values.reduce((sum, point) => sum + point.y, 0) / values.length : null;
        const peak = values.length ? Math.max(...values.map(point => point.y)) : null;
        if (chart.moment !== null && chart.moment !== undefined) {
            const point = nearest(chart.totals, chart.moment, chart.gap);
            now.textContent = says(point && point.y, unit);
            range.textContent = localTime(new Date(point ? point.x : chart.moment), chart.live ? 't' : 'm');
            return;
        }
        now.textContent = says(values.length ? values.at(-1).y : null, unit);
        range.textContent = values.length ? grid.dataset.mean + ' ' + says(mean, unit) + ' · ' + grid.dataset.peak + ' ' + says(peak, unit) : '';
    }

    function draw(box, answers, hours, again) {
        const live = hours === 'live', many = answers.length > 1, now = live ? Math.max(Date.now(), ...answers.map(answer => answer.points.at(-1)?.[AT] || 0)) : Date.now();
        const start = now - (live ? LIVE : hours * 3600000);
        // averaged to about 400 points; an older one stands for an hour or a day
        const gap = live ? 400000 : hours > 1440 ? 2.5 * DAY : Math.max(hours > 168 ? 3 * 3600000 : 1800000, hours * 3600000 / 130);
        const style = getComputedStyle(box), muted = style.getPropertyValue('--bs-secondary-color').trim();
        const colours = ['--bs-primary', '--usage-two'].map(name => style.getPropertyValue(name).trim());
        const tick = x => {
            const [date, clock] = localTime(new Date(x), 'm').split(' ');
            return !live && hours > 48 ? date.slice(5) : clock;
        };
        for (const canvas of box.querySelectorAll('canvas[data-usage-metric]')) {
            const metric = metrics[canvas.dataset.usageMetric], card = canvas.closest('.usage-card');
            let sets;
            if (many) {
                sets = answers.map((answer, i) => ({label: answer.name, data: line(answer.points, metric.total, gap), borderColor: several(i), backgroundColor: several(i)}));
            } else {
                const {points} = answers[0], names = [canvas.dataset.one, canvas.dataset.two];
                sets = (metric.parts || [metric.total]).map((value, i) => ({label: names[i], data: line(points, value, gap), borderColor: colours[i], backgroundColor: wash(colours[i]), fill: i === 0}));
                if (metric.parts && !sets.some(set => set.data.length)) sets = [{label: '', data: line(points, metric.total, gap), borderColor: colours[0], backgroundColor: wash(colours[0]), fill: true}];
            }
            for (const set of sets) Object.assign(set, {borderWidth: 2, tension: .3, cubicInterpolationMode: 'monotone', pointHitRadius: 0, pointHoverRadius: 0,
                pointRadius: set.data.filter(point => point.y !== null).length < 3 ? 3 : 0, pointBackgroundColor: set.borderColor});
            const nothing = !sets.some(set => set.data.length), none = card.querySelector('[data-none]'), key = card.querySelector('[data-key]');
            none.hidden = !nothing;
            none.textContent = card.closest('.usage-grid').dataset.none;
            key.hidden = many || sets.length < 2;
            let chart = Chart.getChart(canvas);
            if (chart && !(again && chart.data.datasets.length === sets.length)) {
                chart.destroy();
                chart = null;
            }
            if (chart) {  // the live graph moves on: its points glide to their new places
                chart.data.datasets.forEach((set, i) => { set.data = sets[i].data; set.pointRadius = sets[i].pointRadius; });
                Object.assign(chart.options.scales.x, {min: start, max: now});
            } else {
                window.drawnAnew?.(canvas);
                chart = new Chart(canvas, {
                    type: 'line',
                    data: {datasets: sets},
                    plugins: [follow],
                    options: {
                        animation: live && !calm ? {duration: 700, easing: 'easeOutCubic'} : false, maintainAspectRatio: false, color: style.color,
                        events: ['mousemove', 'mouseout', 'touchstart', 'touchmove'],
                        interaction: {mode: 'nearest', axis: 'x', intersect: false},
                        scales: {
                            x: {type: 'linear', min: start, max: now, grid: {display: false}, border: {display: false}, ticks: {color: muted, maxRotation: 0, callback: tick},
                                afterBuildTicks: axis => { axis.ticks = [0, 1, 2, 3, 4].map(i => ({value: axis.min + (axis.max - axis.min) * i / 4})); }},
                            y: {min: 0, max: metric.max, suggestedMax: metric.unit === '%' ? 2 : .1, border: {display: false}, grid: {color: style.getPropertyValue('--bs-border-color').trim()},
                                ticks: {color: muted, maxTicksLimit: 5, callback: y => metric.unit === '%' ? formatPercent(y) : amount.format(y)}}
                        },
                        plugins: {legend: {display: many, labels: {color: style.color, usePointStyle: true, boxHeight: 6}}, tooltip: {enabled: many || sets.length > 1, usePointStyle: true, callbacks: {
                            title: items => items.length ? localTime(new Date(items[0].parsed.x), live ? 't' : 'm') : '',
                            label: item => ' ' + item.dataset.label + ' · ' + says(item.parsed.y, metric.unit)
                        }}}
                    }
                });
                chart.moment = null;
            }
            Object.assign(chart, {metric, many, live, gap: live ? gap : gap / 2, totals: many ? [] : line(answers[0].points, metric.total, gap)});
            if (live && again) chart.newest = nothing ? 0 : Date.now();  // motion.js marks it
            chart.update();
            head(chart);
        }
    }

    window.drawUsage = async (box, urls, hours) => {
        const mine = box.usageRequest = ++latest;
        const notice = box.querySelector('[data-usage-notice]');
        panelFeedback.loading(notice);
        let answers;
        try {
            answers = await Promise.all(urls.map(async url => {
                const target = new URL(url, location.href);
                target.searchParams.set('hours', hours === 'live' ? 1 : hours);
                return (await panelFetch(target, AbortSignal.timeout(30000))).json();
            }));
        } catch {
            if (mine === box.usageRequest) panelFeedback.failed(notice, () => drawUsage(box, urls, hours));
            return false;
        }
        if (mine !== box.usageRequest) return false;
        panelFeedback.clear(notice);
        const empty = hours !== 'live' && answers.every(answer => !answer.points.length);
        box.querySelector('[data-usage-empty]').hidden = !empty;
        box.querySelector('.usage-grid').hidden = empty;
        rowsOf.set(box, answers);
        if (!empty) draw(box, answers, hours, false);
        return true;
    };

    // the Usage tab of a VM: its graphs are drawn once it is opened, and live ones go on while it is open
    const pane = document.getElementById('graphics'), ranges = document.getElementById('usage-range');
    if (pane && ranges) {
        const box = document.getElementById('usage-past'), tab = document.getElementById('graphics-tab'), note = pane.querySelector('[data-live-note]');
        let hours = ranges.querySelector('.active').dataset.hours, poll = null, sample = null, opened = false;
        const devices = (metric, rows, unit) => {  // each disk's or card's own, where there are several
            const list = box.querySelector('[data-metric=' + metric + '] [data-devices]');
            list.hidden = !rows || rows.length < 2;
            list.replaceChildren(...(list.hidden ? [] : rows.map(([name, values]) => {
                const item = document.createElement('li'), label = document.createElement('span');
                label.textContent = name;
                item.append(label, values.map(value => says(value, unit)).join(' / '));
                return item;
            })));
        };
        const stop = () => { poll?.stop(); };
        const go = () => {
            if (hours !== 'live' || !pane.dataset.live) return;
            if (poll) return poll.start();
            // the first reading at once, then every 5 s like the host's graphs; each is the average since the one before (sample)
            poll = pollWhileVisible(STEP, () => $.getJSON(pane.dataset.live, sample ? {sample} : {}).fail(() => { sample = null; }), data => {
                sample = data.sample || null;
                const answers = rowsOf.get(box);
                if (hours !== 'live' || !answers || !data.point) return;
                const {points} = answers[0], last = points.at(-1);
                // what is read only every few minutes stays as it was
                if (last) data.point[SPACE] ??= last[SPACE];
                points.push(data.point);
                while (points.length > 2 && points[1][AT] < data.point[AT] - LIVE) points.shift();
                devices('disk', data.blkdata.map(disk => [disk.dev, disk.data]), 'MB/s');
                devices('network', data.netdata.map(nic => [nic.mac, nic.data]), 'Mbit/s');
                if (!document.hidden) draw(box, answers, 'live', true);
            }, 0);
        };
        const show = async () => {
            opened = true;
            stop();
            if (note) note.hidden = hours !== 'live';
            if (hours !== 'live') { devices('disk'); devices('network'); }
            if (await drawUsage(box, [box.dataset.usage], hours === 'live' ? 'live' : Number(hours)) && tab.classList.contains('active')) go();
        };
        ranges.addEventListener('click', event => {
            const button = event.target.closest('[data-hours]');
            if (!button) return;
            for (const one of ranges.children) {
                one.classList.toggle('active', one === button);
                one.setAttribute('aria-pressed', String(one === button));
            }
            hours = button.dataset.hours;
            show();
        });
        tab.addEventListener('shown.bs.tab', () => opened ? go() : show());
        tab.addEventListener('hidden.bs.tab', stop);
        if (tab.classList.contains('active')) show();
    }

    // the comparison page
    const picker = document.getElementById('compare-vms');
    if (picker) new TomSelect(picker, {plugins: ['remove_button'], maxItems: Number(picker.dataset.max)});
    const page = document.getElementById('compare');
    if (page) drawUsage(page, [...page.querySelectorAll('[data-url]')].map(el => el.dataset.url), Number(page.dataset.hours));
})();

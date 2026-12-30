// The charts of the resource forecast: each day's mean, the line it leads along with the band most days stay in, and the limit.
for (const canvas of document.querySelectorAll('canvas[data-forecast]')) (() => {
    const data = JSON.parse(document.getElementById(canvas.dataset.forecast).textContent);
    if (!data.past.length) { canvas.closest('.forecast-chart').hidden = true; return; }
    const style = getComputedStyle(document.body), colour = style.getPropertyValue('--bs-primary').trim(), muted = style.getPropertyValue('--bs-secondary-color').trim();
    const faint = part => `color-mix(in srgb, ${colour} ${part}%, transparent)`;
    const sizes = ['B', 'KiB', 'MiB', 'GiB', 'TiB', 'PiB'];
    const say = value => {
        if (data.unit === '%') return formatPercent(value);
        if (data.unit === 'cores' || data.unit === 'MB/s' || data.unit === 'ms') return formatNumber(value) + (data.unit === 'cores' ? '' : ' ' + data.unit);
        if (data.unit !== 'bytes') return value >= 1000 ? formatNumber(value / 1000) + ' Gbit/s' : value >= 1 || !value ? formatNumber(value) + ' Mbit/s' : formatNumber(value * 1000) + ' kbit/s';
        let step = 0;
        while (value >= 1024 && step < sizes.length - 1) { value /= 1024; step++; }
        return formatNumber(value) + ' ' + sizes[step];
    };
    const points = rows => rows.map(([x, y]) => ({x, y}));
    const line = (label, rows, more) => ({label, data: points(rows), borderColor: colour, backgroundColor: colour, borderWidth: 2, pointRadius: 0, pointHitRadius: 8, ...more});
    const fade = ({chart: {ctx, chartArea: area}}) => {  // the past stands on a wash that fades out downwards
        if (!area) return faint(12);
        const down = ctx.createLinearGradient(0, area.top, 0, area.bottom);
        down.addColorStop(0, faint(38));
        down.addColorStop(1, faint(2));
        return down;
    };
    const now = data.past.at(-1), last = (data.ahead.at(-1) || now)[0];
    const sets = [line(canvas.dataset.past, data.past, {cubicInterpolationMode: 'monotone', borderWidth: 2.5, fill: 'origin', backgroundColor: fade,
        pointRadius: data.past.map((_, i) => i === data.past.length - 1 ? 4.5 : 0), pointBackgroundColor: colour, pointBorderColor: style.getPropertyValue('--bs-body-bg').trim(), pointBorderWidth: 2, order: 1})];
    if (data.ahead.length) sets.push(
        line(canvas.dataset.ahead, data.ahead, {borderDash: [5, 5], order: 2}),
        line('', data.low, {borderWidth: 0, inner: true, order: 3}),
        line(canvas.dataset.band, data.high, {borderWidth: 0, fill: '-1', backgroundColor: faint(15), band: true, order: 3}));
    const tallest = Math.max(...data.past.map(row => row[1]), ...data.high.map(row => row[1]), 0);
    // a limit far above everything would press the line to the bottom: the numbers above tell it
    const limit = data.limit && (data.unit === '%' || tallest > data.limit / 4) ? data.limit : null;
    // a tick is a day, and as many as have room; of bytes the steps are round in their own unit
    const DAY = 86400000, days = Math.round((last - data.past[0][0]) / DAY), every = width => Math.max(1, Math.ceil(days / Math.max(2, Math.min(8, width / 90))));
    const round = most => {
        const unit = 1024 ** Math.max(0, Math.min(5, Math.floor(Math.log2(Math.max(1, most)) / 10))), raw = most / unit / 5, ten = 10 ** Math.floor(Math.log10(raw));
        return unit * ten * [1, 2, 5, 10].find(step => step * ten >= raw);
    };
    const top = Math.max(tallest, limit ? limit * 1.04 : 0), step = data.unit === 'bytes' && top > 0 ? round(top) : undefined;
    // the limit with its name, and where the past ends
    const marks = {id: 'marks', beforeDatasetsDraw({ctx, chartArea: area, scales: {x, y}}) {
        const rule = (from, to, paint, dash) => {
            ctx.strokeStyle = paint;
            ctx.setLineDash(dash);
            ctx.beginPath();
            ctx.moveTo(...from);
            ctx.lineTo(...to);
            ctx.stroke();
        };
        ctx.save();
        ctx.lineWidth = 1;
        ctx.font = `12px ${style.fontFamily}`;
        if (data.ahead.length) {
            const at = x.getPixelForValue(now[0]);
            rule([at, area.top], [at, area.bottom], muted, [2, 4]);
            ctx.fillStyle = muted;
            ctx.textAlign = 'left';
            ctx.fillText(canvas.dataset.today, at + 6, area.bottom - 8);
        }
        if (limit) {
            const at = y.getPixelForValue(limit), paint = style.getPropertyValue('--bs-warning').trim();
            rule([area.left, at], [area.right, at], paint, [6, 4]);
            ctx.fillStyle = muted;
            ctx.textAlign = 'right';
            ctx.fillText(canvas.dataset.limit, area.right - 4, at - 6);
        }
        ctx.restore();
    }};
    new Chart(canvas, {type: 'line', data: {datasets: sets}, plugins: [marks], options: {
        animation: false, maintainAspectRatio: false, interaction: {mode: 'nearest', axis: 'x', intersect: false},
        scales: {
            x: {type: 'linear', min: data.past[0][0], max: last, border: {display: false}, afterBuildTicks: axis => { axis.ticks = Array.from({length: Math.floor(days / every(axis.width)) + 1}, (_, i) => ({value: data.past[0][0] + i * every(axis.width) * DAY})); },
                ticks: {maxRotation: 0, autoSkip: false, callback: x => localTime(new Date(x), 'm').slice(5, 10)}, grid: {display: false}},
            y: {min: 0, max: data.unit === '%' ? 100 : step ? Math.ceil(top / step) * step : undefined, suggestedMax: limit ? limit * 1.04 : undefined, border: {display: false}, ticks: {maxTicksLimit: step ? 12 : 6, stepSize: step, callback: say}}
        },
        plugins: {
            legend: {display: false},
            tooltip: {filter: item => !item.dataset.inner && (item.dataset.order === 1 || item.parsed.x > now[0]), callbacks: {
                title: items => items.length ? localTime(new Date(items[0].parsed.x), 'm').slice(0, 10) : '',
                label: item => item.dataset.label + ' · ' + (item.dataset.band ? say(data.low[item.dataIndex][1]) + ' – ' : '') + say(item.parsed.y)
            }}
        }
    }});
})();

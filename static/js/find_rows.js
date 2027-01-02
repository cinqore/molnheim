// A long list to look in (data-find-rows, with how many rows it shows at first): what is typed in its [data-find] keeps the rows that have
// every word; those that are ticked always show. A heading ([data-head]) goes with its rows.
window.findRows = box => {
    const input = box.querySelector('[data-find]'), told = box.querySelector('[data-told]'), first = Number(box.dataset.findRows);
    const rows = [...box.querySelectorAll('[data-row]')];
    function draw() {
        const words = input.value.toLowerCase().split(/\s+/).filter(Boolean);
        let found = 0, shown = 0;
        for (const row of rows) {
            const wanted = words.every(word => row.textContent.toLowerCase().includes(word)), ticked = !!row.querySelector('input:checked');
            if (wanted) found++;
            row.hidden = !(ticked || wanted && found <= first);
            if (!row.hidden) shown++;
        }
        for (const head of box.querySelectorAll('[data-head]')) {
            let next = head.nextElementSibling;
            while (next?.hidden && next.hasAttribute('data-row')) next = next.nextElementSibling;
            head.hidden = !next?.hasAttribute('data-row');
        }
        told.hidden = shown === rows.length;
        told.textContent = told.dataset.told.replace('%(shown)s', shown).replace('%(all)s', rows.length);
    }
    input.hidden = rows.length <= 12;
    input.addEventListener('input', draw);
    input.addEventListener('keydown', event => { if (event.key === 'Enter') event.preventDefault(); });  // it is in a form
    draw();
};
document.querySelectorAll('[data-find-rows]').forEach(findRows);

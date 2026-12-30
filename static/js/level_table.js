// The table of a level with many parts (instances/level_table.html): what is typed keeps the rows that have it. sort_tables.js sorts
// those a page comes with; one read later is made to here.
function drawLevelTables(root) {
    for (const table of root.querySelectorAll('.level-table table[data-sortable]')) if (!table.querySelector('th[role=columnheader]')) new Tablesort(table);
}
document.addEventListener('input', event => {
    if (!event.target.matches('[data-level-find]')) return;
    const words = event.target.value.toLowerCase().split(/\s+/).filter(Boolean);
    for (const row of event.target.closest('.level-table').querySelectorAll('tbody tr')) row.hidden = !words.every(word => row.cells[0].textContent.toLowerCase().includes(word));
});

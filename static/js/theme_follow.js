// A theme that follows the computer: before the page is drawn, and as the computer's mode changes.
(() => {
    const {light, dark} = document.currentScript.dataset;
    const query = matchMedia('(prefers-color-scheme: dark)');
    function apply() {
        document.documentElement.dataset.panelTheme = query.matches ? dark : light;
        if (query.matches) document.documentElement.dataset.bsTheme = 'dark';
        else delete document.documentElement.dataset.bsTheme;
    }
    apply();
    query.addEventListener('change', () => { apply(); setTimeout(() => window.recolorCharts?.(), 200); });
})();

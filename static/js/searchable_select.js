// Tom Select moves the field's label to its own box: the hidden <select> it
// keeps is named by that label too, for screen readers that still meet it.
function labelOriginal() {
    var label = document.getElementById(this.input.id + "-ts-label");
    if (label) {
        this.input.setAttribute("aria-labelledby", label.id);
    }
}

// A <select data-searchable> of many users or VMs gets a search box (Tom Select).
document.querySelectorAll("select[data-searchable]").forEach(function (select) {
    new TomSelect(select, {
        onInitialize: labelOriginal,
        refreshThrottle: 0,  // at once: Enter just after typing takes what was typed, not the first of all
        ...select.hasAttribute("data-empty") && {allowEmptyOption: true, plugins: ["dropdown_input"]},  // its first choice, all of them, can be taken again
        // the VMs of a large inventory: looked for as they are typed (instances.chosen)
        ...select.dataset.remote && {
            shouldLoad: function (text) { return text.trim().length > 1; },
            load: function (text, done) {
                this.clearOptions();
                fetch(select.dataset.remote + "?q=" + encodeURIComponent(text), {headers: {"X-Requested-With": "XMLHttpRequest"}})
                    .then(response => response.json()).then(answer => done(answer.found)).catch(() => done());
            },
            score: () => () => 1,  // the panel has chosen them
        },
        // the box leaves its focused, taller look at once: else the next tap's
        // button moves away under the finger on a phone
        onItemAdd: function () { this.blur(); },
    });
});

// A <select multiple data-tags>: the tags there are, and a new one typed (the
// server checks it) of at most 12 characters (computes.models.TAG_LENGTH), as
// the tags are kept: without the spaces a paste brings, in lower case ("Prod"
// is "prod"). A name that cannot be a tag gets the rule (data-rule), not silence.
function tagName(input) {
    return input.trim().toLowerCase();
}
function isTagName(input) {
    return /^[a-z0-9][a-z0-9._-]{0,11}$/.test(tagName(input));
}
document.querySelectorAll("select[data-tags]").forEach(function (select) {
    new TomSelect(select, {
        refreshThrottle: 0,
        onInitialize: labelOriginal,
        create: function (input) {
            return {value: tagName(input), text: tagName(input)};
        },
        createFilter: function (input) {
            return isTagName(input) && !Object.hasOwn(this.options, tagName(input));
        },
        persist: false,
        onItemAdd: function () { this.setTextboxValue(""); this.refreshOptions(false); },  // what was typed is chosen now
        render: {
            // the page's own words (data-add, data-rule): the library's are English
            option_create: function (data, escape) {
                return '<div class="create">' + escape(select.dataset.add.replace("%(tag)s", tagName(data.input))) + "</div>";
            },
            no_results: function (data, escape) {
                return isTagName(data.input) ? null : '<div class="no-results">' + escape(select.dataset.rule) + "</div>";
            },
        },
    });
});

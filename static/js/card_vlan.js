// The VLAN field of a network card: there where the chosen source takes one. The card's own number is for the source it is in;
// another bridge keeps what is written, a network has its VLAN itself.
document.querySelectorAll("[data-vlan-of]").forEach(part => {
    const source = document.getElementById(part.dataset.vlanOf);
    const field = part.querySelector("input");
    const show = () => {
        const option = source.selectedOptions[0];
        part.hidden = field.disabled = !(option && "vlans" in option.dataset);
    };
    source.addEventListener("change", () => {
        show();
        if (!source.value) field.value = field.defaultValue;
        else if (source.value.startsWith("net:")) field.value = "";
    });
    show();
});

window.AppPageLifecycle.onPageLoad(function() {
    const form = document.getElementById('form-consulta-mes');
    const controls = form?.querySelector('[data-mes-controles]');
    if (!controls?.hidden) return;

    const nativeField = form.querySelector('[data-mes-nativo]');
    const native = form.elements.mes;
    const month = controls.querySelector('select');
    const year = controls.querySelector('input');
    if (/^\d{4}-\d{2}$/.test(native.value)) {
        const [savedYear, savedMonth] = native.value.split('-');
        year.value = savedYear;
        month.value = savedMonth;
    }

    const updateMonth = () => {
        native.value = month.value && year.validity.valid
            ? `${year.value.padStart(4, '0')}-${month.value}` : '';
    };
    native.required = false;
    nativeField.hidden = true;
    for (const input of [month, year]) {
        input.required = true;
        input.addEventListener('change', updateMonth);
    }
    year.addEventListener('input', updateMonth);
    form.addEventListener('submit', updateMonth);
    controls.hidden = false;
    month.dispatchEvent(new Event('change', { bubbles: true }));
});

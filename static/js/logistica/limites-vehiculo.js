window.AppPageLifecycle.onPageLoad(function() {
    const plate = document.querySelector('[data-placa-vehiculo]');
    if (!plate || plate.dataset.limitsBound) return;
    plate.dataset.limitsBound = 'true';

    const type = plate.form.elements.tipo;
    const capacity = plate.form.elements.capacidad;
    const updatePlateExample = () => {
        plate.placeholder = type.value === 'Maquinaria Amarilla' ? 'Ej: MC123456' : 'Ej: ABC123';
    };
    const normalizePlate = value => value.toUpperCase().replace(/[^A-Z0-9]/g, '');

    type.addEventListener('change', updatePlateExample);
    plate.addEventListener('input', () => {
        plate.value = normalizePlate(plate.value).slice(0, plate.maxLength);
    });
    plate.addEventListener('paste', event => {
        const text = event.clipboardData?.getData('text');
        if (text === undefined) return;
        event.preventDefault();
        const start = plate.selectionStart;
        const end = plate.selectionEnd;
        const remaining = Math.max(0, plate.maxLength - (plate.value.length - (end - start)));
        plate.setRangeText(normalizePlate(text).slice(0, remaining), start, end, 'end');
    });

    let lastCapacity = capacity.value;
    capacity.addEventListener('input', () => {
        if (capacity.valueAsNumber > 50) {
            capacity.value = lastCapacity;
        } else if (!capacity.validity.badInput) {
            lastCapacity = capacity.value;
        }
    });
    updatePlateExample();
});

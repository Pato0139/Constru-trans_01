const normalizeSelectText = text => text.normalize('NFD').replace(/\p{Diacritic}/gu, '').toLowerCase().trim();

function enhanceAppSelect(select, template) {
    if (select.hidden || select.disabled || select.multiple || select.size > 1) return;

    const details = template.content.firstElementChild.cloneNode(true);
    const summary = details.querySelector('summary');
    const selected = details.querySelector('.app-select-value');
    const search = details.querySelector('input');
    const list = details.querySelector('.app-select-list');
    const empty = details.querySelector('.app-select-empty');
    const error = details.querySelector('.app-select-error');
    const label = select.labels[0];
    const labelText = label?.textContent.trim().replace(/\s+/g, ' ') || select.getAttribute('aria-label');
    const searchLabel = select.dataset.searchPlaceholder;
    if (select.id) {
        error.id = `${select.id}-error`;
        summary.setAttribute('aria-describedby', error.id);
    }

    if (searchLabel) {
        search.hidden = false;
        search.placeholder = searchLabel;
        search.setAttribute('aria-label', searchLabel);
    }
    if (labelText) list.setAttribute('aria-label', labelText);

    const buttons = Array.from(select.options, option => {
        const button = document.createElement('button');
        button.type = 'button';
        button.disabled = option.disabled || (option.parentElement.tagName === 'OPTGROUP' && option.parentElement.disabled);
        const text = option.dataset.nombre || option.label;
        const name = document.createElement('span');
        name.textContent = text;
        button.append(name);
        if (option.dataset.documento) {
            const documentNumber = document.createElement('small');
            documentNumber.textContent = option.dataset.documento;
            button.append(documentNumber);
        }
        button.addEventListener('click', () => {
            select.selectedIndex = option.index;
            select.dispatchEvent(new Event('input', { bubbles: true }));
            select.dispatchEvent(new Event('change', { bubbles: true }));
            details.open = false;
            summary.focus();
        });
        list.append(button);
        return { button, option, text: normalizeSelectText(`${text} ${option.dataset.documento || ''}`) };
    });

    function refreshSelection() {
        const option = select.selectedOptions[0];
        selected.textContent = option?.dataset.nombre || option?.label || 'Selecciona una opción';
        summary.setAttribute('aria-label', [labelText, selected.textContent].filter(Boolean).join(': '));
        buttons.forEach(entry => entry.button.setAttribute('aria-pressed', String(entry.option.selected)));
        if (select.validity.valid) {
            error.hidden = true;
            summary.removeAttribute('aria-invalid');
        }
    }

    function filterOptions() {
        const query = normalizeSelectText(search.value);
        buttons.forEach(({ button, option, text }) => { button.hidden = option.hidden || !text.includes(query); });
        empty.hidden = buttons.some(({ button }) => !button.hidden);
    }

    select.addEventListener('change', () => {
        refreshSelection();
        filterOptions();
    });
    select.addEventListener('invalid', event => {
        event.preventDefault();
        error.textContent = select.validationMessage;
        error.hidden = false;
        summary.setAttribute('aria-invalid', 'true');
        if (!select.form?.querySelector('.app-select summary[aria-invalid="true"]:focus')) {
            summary.focus();
        }
    });
    select.form?.addEventListener('reset', () => queueMicrotask(refreshSelection));
    label?.addEventListener('click', event => {
        event.preventDefault();
        summary.focus();
    });
    search.addEventListener('input', filterOptions);
    summary.addEventListener('click', () => {
        document.querySelectorAll('.app-select[open]').forEach(other => {
            if (other !== details) other.open = false;
        });
    });
    details.addEventListener('toggle', () => {
        if (!details.open) return;
        search.value = '';
        filterOptions();
        if (searchLabel) search.focus();
    });
    details.addEventListener('keydown', event => {
        if (event.key !== 'Escape' || !details.open) return;
        event.preventDefault();
        details.open = false;
        summary.focus();
    });

    refreshSelection();
    filterOptions();
    select.after(details, error);
    select.hidden = true;
}

window.AppPageLifecycle.onPageLoad(function() {
    const template = document.getElementById('app-select-template');
    if (template) {
        document.querySelectorAll('select[data-app-select]').forEach(select => enhanceAppSelect(select, template));
    }
});

document.addEventListener('click', event => {
    document.querySelectorAll('.app-select[open]').forEach(details => {
        if (!details.contains(event.target)) details.open = false;
    });
});

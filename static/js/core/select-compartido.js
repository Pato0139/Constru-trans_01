const normalizeSelectText = text => text.normalize('NFD').replace(/\p{Diacritic}/gu, '').toLowerCase().trim();

// La capa superior evita que las tablas y tarjetas recorten el menú.
let activeSelectPanel;
function positionSelectPanel() {
    if (!activeSelectPanel) return;
    const { details, summary, panel } = activeSelectPanel;
    if (!details.isConnected || !details.open || !summary.getClientRects().length) {
        details.open = false;
        activeSelectPanel = null;
        return;
    }
    const rect = summary.getBoundingClientRect();
    const viewport = window.visualViewport;
    const left = (viewport?.offsetLeft || 0) + 8;
    const top = (viewport?.offsetTop || 0) + 8;
    const bottom = top + (viewport?.height || innerHeight) - 16;
    const right = left + (viewport?.width || document.documentElement.clientWidth) - 16;
    if (rect.bottom < top || rect.top > bottom || rect.right < left || rect.left > right) {
        details.open = false;
        return;
    }
    const below = bottom - rect.bottom - 6;
    const above = rect.top - top - 6;
    const width = Math.min(Math.max(rect.width, 220), right - left);
    panel.style.width = width + 'px';
    panel.style.left = Math.max(left, Math.min(rect.left, right - width)) + 'px';
    const up = below < 320 && above > below;
    panel.style.maxHeight = Math.max(0, up ? above : below) + 'px';
    panel.style.top = (up ? rect.top - 6 - panel.offsetHeight : rect.bottom + 6) + 'px';
}
window.addEventListener('resize', positionSelectPanel);
window.visualViewport?.addEventListener('resize', positionSelectPanel);
window.visualViewport?.addEventListener('scroll', positionSelectPanel);
document.addEventListener('scroll', event => {
    if (activeSelectPanel && !activeSelectPanel.panel.contains(event.target)) positionSelectPanel();
}, true);

function enhanceAppSelect(select, template) {
    if (
        select.hidden
        || select.multiple
        || select.size > 1
        || select.classList.contains('visually-hidden')
        || select.classList.contains('d-none')
        || select.getAttribute('aria-hidden') === 'true'
        || select.closest('[hidden]')
    ) return;
    const filterCard = select.closest('.filter-bar-card, .filter-card-container, [data-filter-panel]');
    if (filterCard && window.AjaxFilters && !select.closest('[data-ct-filter-enhanced]')) return;

    const details = template.content.firstElementChild.cloneNode(true);
    const summary = details.querySelector('summary');
    const panel = details.querySelector('.app-select-panel');
    if (panel.showPopover) panel.popover = 'manual';
    const selected = details.querySelector('.app-select-value');
    const search = details.querySelector('input');
    const list = details.querySelector('.app-select-list');
    const empty = details.querySelector('.app-select-empty');
    const error = details.querySelector('.app-select-error');
    const label = select.labels[0];
    const labelText = label?.textContent.trim().replace(/\s+/g, ' ') || select.getAttribute('aria-label');
    const searchLabel = select.dataset.searchPlaceholder || 'Buscar opciones';
    if (select.id) {
        error.id = `${select.id}-error`;
        summary.setAttribute('aria-describedby', error.id);
    }

    search.hidden = false;
    search.placeholder = searchLabel;
    search.setAttribute('aria-label', searchLabel);
    if (labelText) list.setAttribute('aria-label', labelText);

    let buttons;
    function rebuildOptions() {
        list.replaceChildren();
        buttons = Array.from(select.options, option => {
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
                if (select.matches(':disabled')) return;
                select.selectedIndex = option.index;
                select.dispatchEvent(new Event('input', { bubbles: true }));
                select.dispatchEvent(new Event('change', { bubbles: true }));
                details.open = false;
                summary.focus();
            });
            list.append(button);
            return { button, option, text: normalizeSelectText(`${text} ${option.dataset.documento || ''}`) };
        });
        refreshSelection();
        filterOptions();
    }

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
        if (activeSelectPanel?.panel === panel) positionSelectPanel();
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
    select.form?.addEventListener('reset', () => queueMicrotask(() => {
        details.open = false;
        search.value = '';
        refreshSelection();
        filterOptions();
    }));
    label?.addEventListener('click', event => {
        event.preventDefault();
        summary.focus();
    });
    search.addEventListener('input', event => {
        event.stopPropagation();
        filterOptions();
    });
    search.addEventListener('change', event => event.stopPropagation());
    summary.addEventListener('click', event => {
        if (select.matches(':disabled')) {
            event.preventDefault();
            return;
        }
        document.querySelectorAll('.app-select[open]').forEach(other => {
            if (other !== details) other.open = false;
        });
    });
    details.addEventListener('toggle', () => {
        if (!details.open || !details.isConnected) {
            if (activeSelectPanel?.panel === panel) activeSelectPanel = null;
            if (panel.isConnected && panel.hidePopover) panel.hidePopover();
            return;
        }
        refreshSelection();
        search.value = '';
        filterOptions();
        if (panel.showPopover) {
            panel.showPopover();
            activeSelectPanel = { details, summary, panel };
            positionSelectPanel();
        }
        list.scrollTop = 0;
        search.focus({ preventScroll: true });
    });
    details.addEventListener('focusout', event => {
        if (event.relatedTarget && !details.contains(event.relatedTarget)) details.open = false;
    });
    details.addEventListener('keydown', event => {
        if (event.target === search && event.key === 'Enter') {
            event.preventDefault();
            event.stopPropagation();
            buttons.find(({ button }) => !button.hidden && !button.disabled)?.button.click();
            return;
        }
        if (event.key !== 'Escape' || !details.open) return;
        event.preventDefault();
        details.open = false;
        summary.focus();
    });

    function refreshDisabled() {
        const disabled = select.matches(':disabled');
        summary.setAttribute('aria-disabled', String(disabled));
        summary.tabIndex = disabled ? -1 : 0;
        if (disabled) details.open = false;
    }

    rebuildOptions();
    refreshDisabled();
    const observer = new MutationObserver(() => {
        rebuildOptions();
        refreshDisabled();
    });
    observer.observe(select, {
        childList: true, subtree: true, characterData: true,
        attributeFilter: ['disabled', 'hidden', 'selected', 'label', 'value', 'data-nombre', 'data-documento']
    });
    select.after(details, error);
    select.hidden = true;
    select.dataset.appSelect = '';
}

const appSelectSelector = 'select:not([data-app-select-native], [aria-hidden="true"], .visually-hidden, .d-none, .select2-hidden-accessible, .swal2-container select, [name$="_length"], [name$="-length"])';

window.AppPageLifecycle.onPageLoad(function() {
    queueMicrotask(() => {
        const template = document.getElementById('app-select-template');
        if (template) {
            document.querySelectorAll(appSelectSelector).forEach(select => enhanceAppSelect(select, template));
        }
    });
});

new MutationObserver(records => {
    const template = document.getElementById('app-select-template');
    if (!template) return;
    for (const record of records) {
        for (const node of record.addedNodes) {
            if (!(node instanceof Element) || !node.isConnected) continue;
            if (node.matches(appSelectSelector)) enhanceAppSelect(node, template);
            node.querySelectorAll(appSelectSelector).forEach(select => enhanceAppSelect(select, template));
        }
    }
}).observe(document.body, { childList: true, subtree: true });

document.addEventListener('click', event => {
    document.querySelectorAll('.app-select[open]').forEach(details => {
        if (!details.contains(event.target)) details.open = false;
    });
});

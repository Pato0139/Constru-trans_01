/**
 * @file Gestión del formulario de catálogo de materiales de proveedores
 */

/**
 * Inicializa el formset de catálogo de proveedores
 * @listens DOMContentLoaded
 */
window.AppPageLifecycle.onPageLoad(() => {
  const table = document.getElementById('supplier-catalog-formset');
  const addButton = document.getElementById('add-material-row');
  const totalForms = document.getElementById('id_catalogo-TOTAL_FORMS');

  if (!table || !addButton || !totalForms) return;

  const tbody = table.querySelector('tbody');
  const form = table.closest('form');
  const priceError = 'No se permiten precios negativos. Ingresa un valor mayor que cero.';

  function clearPriceError(field) {
    field.setCustomValidity('');
  }

  function showPriceError(field) {
    field.setCustomValidity(priceError);
    field.reportValidity();
  }

  tbody.addEventListener('paste', (event) => {
    const field = event.target.closest('input[name$="-precio_actual"]');
    if (!field) return;

    const pastedValue = (event.clipboardData?.getData('text') || '').trim().replace(/[−–]/g, '-');
    if (pastedValue.startsWith('-')) {
      event.preventDefault();
      showPriceError(field);
      window.setTimeout(() => clearPriceError(field), 2500);
    }
  });

  tbody.addEventListener('input', (event) => {
    const field = event.target.closest('input[name$="-precio_actual"]');
    if (!field) return;

    if (field.valueAsNumber < 0) {
      field.value = '';
      showPriceError(field);
      return;
    }
    clearPriceError(field);
  });

  form?.addEventListener('submit', (event) => {
    const negativePrice = Array.from(tbody.querySelectorAll('input[name$="-precio_actual"]'))
      .find((field) => field.value !== '' && field.valueAsNumber < 0);
    if (negativePrice) {
      event.preventDefault();
      showPriceError(negativePrice);
    }
  });

  /**
   * Actualiza los contadores de fila después de agregar o eliminar
   */
  function refreshCounters() {
    tbody.querySelectorAll('.supplier-formset-row:not(.d-none)').forEach((row, index) => {
      const counter = row.querySelector('.supplier-row-count');
      if (counter) counter.textContent = index + 1;
    });
  }

  function refreshRowStock(row) {
    const select = row.querySelector('select[name$="-material"]');
    const stockCell = row.querySelector('.supplier-stock-current');
    if (!select || !stockCell) return;

    const selectedOption = select.selectedOptions[0];
    const stockValue = stockCell.querySelector('.supplier-stock-value');
    const stock = selectedOption?.dataset.stock;
    if (stockValue) stockValue.textContent = stock == null ? '—' : new Intl.NumberFormat('es-CO').format(Number(stock));
  }

  tbody.querySelectorAll('.supplier-formset-row').forEach(refreshRowStock);
  tbody.addEventListener('change', (event) => {
    const select = event.target.closest('select[name$="-material"]');
    if (select) refreshRowStock(select.closest('.supplier-formset-row'));
  });

  addButton.addEventListener('click', () => {
    const prototype = document.getElementById('empty-supplier-row').content.querySelector('tr');
    const formCount = Number(totalForms.value);
    tbody.insertAdjacentHTML('beforeend', prototype.outerHTML.replaceAll('__prefix__', formCount));
    refreshRowStock(tbody.lastElementChild);
    totalForms.value = formCount + 1;
    refreshCounters();
  });

  tbody.addEventListener('click', (event) => {
    const button = event.target.closest('.supplier-remove-row');
    if (!button) return;

    const row = button.closest('.supplier-formset-row');
    const deleteInput = row.querySelector('input[name$="-DELETE"]');

    if (deleteInput) {
      deleteInput.checked = true;
      row.classList.add('d-none');
    } else {
      row.remove();
    }

    refreshCounters();
  });
});

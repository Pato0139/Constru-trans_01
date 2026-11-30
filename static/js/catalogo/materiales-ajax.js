/**
 * AJAX implementation for materials list using core helpers
 */

window.AppPageLifecycle.onPageLoad(function () {
    const form = document.querySelector('.standard-filter-bar form');
    const materialInput = form?.querySelector('[name="material"]');
    const clearBtn = form?.querySelector('.filter-clear-btn');
    const tableEl = document.getElementById('tablaMateriales');

    if (!form || !tableEl) return;

    form.dataset.ajax = 'false';
    const campos = Array.from(form.querySelectorAll('input[name], select[name]'));
    const valores = () => Object.fromEntries(campos.map(campo => [campo.name, campo.value.trim()]));
    let filtros = valores();
    let productoId = tableEl.dataset.materialId || '';
    const table = AppAjaxTable.init({
        selector: '#tablaMateriales',
        url: tableEl.dataset.apiUrl,
        filters: {
            ...Object.fromEntries(campos.map(campo => [campo.name, () => filtros[campo.name]])),
            id: () => productoId,
            base: tableEl.dataset.base
        },
        columns: [
            {
                data: 'material',
                className: 'py-3 px-4',
                width: '20%',
                render: function (data) {
                    return `<span class="fw-medium">${data}</span>`;
                }
            },
            {
                data: 'marca',
                className: 'py-3 col-marca',
                width: '13%',
                render: function (data) {
                    return `<span class="fw-medium">${data || '-'}</span>`;
                }
            },
            {
                data: 'tipo',
                className: 'py-3 px-4',
                width: '17%',
                render: function (data) {
                    return `<span class="badge badge-tipo">${data || '-'}</span>`;
                }
            },
            {
                data: 'unidad',
                className: 'py-3 px-4 text-center',
                width: '9%'
            },
            {
                data: 'precio',
                className: 'py-3 px-4 text-center fw-medium',
                width: '11%',
                render: function (data) {
                    return `$${data}`;
                }
            },
            {
                data: 'stock',
                className: 'py-3 px-4 text-center',
                width: '8%',
                render: function (data, type, row) {
                    const stock = Number(data) || 0;
                    const minimo = Number(row.stock_minimo) || 0;
                    let clase = 'bg-success-subtle text-success';
                    let titulo = 'Stock disponible';
                    if (stock === 0) {
                        clase = 'bg-danger-subtle text-danger';
                        titulo = 'Sin stock';
                    } else if (stock <= minimo) {
                        clase = 'bg-warning-subtle text-warning';
                        titulo = `Stock bajo (mínimo: ${minimo})`;
                    }
                    return `<span class="badge ${clase}" title="${titulo}">${stock}</span>`;
                }
            },
            {
                data: 'estado',
                className: 'py-3 px-4 text-center',
                width: '7%',
                render: function (data) {
                    const activo = data === 'activo';
                    const color = activo ? '#10b981' : '#64748b';
                    const texto = activo ? 'Activo' : 'Inactivo';
                    return `<span class="d-inline-block rounded-circle" style="width:10px;height:10px;background:${color}" title="${texto}" aria-label="${texto}"></span>`;
                }
            },
            {
                data: 'acciones',
                orderable: false,
                searchable: false,
                className: 'py-3 px-4 text-center',
                width: '15%'
            }
        ],
        emptyText: '<div class="py-5"><i class="bi bi-box-seam d-block mb-3" style="font-size:2.5rem;opacity:0.4"></i><p class="fw-medium mb-1">No se encontraron productos</p><small>Probá ajustando los filtros o creá un producto nuevo con el botón superior.</small></div>',
        infoEmpty: '',
        infoFiltered: ''
    });

    if (!table) return;

    const count = document.getElementById('materiales-count');
    $(tableEl).on('draw.dt', function () {
        const page = table.page.info();
        if (page.recordsDisplay && page.start >= page.recordsDisplay) {
            table.page('last').draw('page');
            return;
        }
        if (count) count.textContent = `${page.recordsDisplay} registros`;
    });

    let pendingReload;
    function applyFilters() {
        clearTimeout(pendingReload);
        if (!form.reportValidity()) return;
        const nuevosFiltros = valores();
        const maximo = Number(nuevosFiltros.precio_max);
        const limite = maximo > 0 && maximo % 1000 === 0 ? maximo + 999.99 : maximo;
        if (nuevosFiltros.precio_min && nuevosFiltros.precio_max &&
            Number(nuevosFiltros.precio_min) > limite) {
            AppHTTP.showError('El precio máximo debe ser igual o mayor que el mínimo.');
            return;
        }
        filtros = nuevosFiltros;
        productoId = '';
        table.ajax.reload();
    }

    form.addEventListener('submit', function (event) {
        event.preventDefault();
        applyFilters();
    });
    materialInput?.addEventListener('input', function () {
        clearTimeout(pendingReload);
        pendingReload = setTimeout(applyFilters, 300);
    });
    campos.filter(campo => campo.matches('select, input[type="number"]'))
        .forEach(campo => campo.addEventListener('change', applyFilters));

    clearBtn?.addEventListener('click', function (event) {
        event.preventDefault();
        campos.forEach(campo => { campo.value = ''; });
        applyFilters();
    });
});

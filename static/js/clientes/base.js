/**
 * Inicializa AOS (Animate On Scroll) con configuración predeterminada
 */
AOS.init({
    duration: 800,
    once: true,
    easing: 'ease-in-out'
});

/** Manejo de la barra lateral móvil del panel de cliente. */
(function initClientSidebar() {
    function closeSidebar() {
        document.getElementById('sidebar')?.classList.remove('active');
        document.getElementById('sidebarOverlay')?.classList.remove('active');
        document.body.style.overflow = '';
    }

    document.addEventListener('click', (event) => {
        const toggle = event.target.closest('#sidebarToggle');
        const sidebar = document.getElementById('sidebar');
        const overlay = document.getElementById('sidebarOverlay');

        if (toggle && sidebar && overlay) {
            const isOpen = sidebar.classList.toggle('active');
            overlay.classList.toggle('active', isOpen);
            document.body.style.overflow = isOpen ? 'hidden' : '';
            return;
        }

        if (event.target.closest('#sidebarClose') || event.target.closest('#sidebarOverlay')) {
            closeSidebar();
            return;
        }

        if (event.target.closest('#sidebar a') && window.innerWidth < 992) {
            closeSidebar();
        }
    });
})();

// Configurar manejo de errores de DataTables
$.fn.dataTable.ext.errMode = 'throw';

/**
 * Inicializa DataTables y mensajes Django cuando el DOM está listo
 */
window.AppPageLifecycle.onPageLoad(function() {
    /**
     * Configuración predeterminada de DataTables para todas las tablas
     */
    $('.table:not(.no-datatable)').each(function() {
        if ($.fn.dataTable.isDataTable(this)) return;
        $(this).DataTable({
        "language": {
            "search": "Buscar:",
            "lengthMenu": "Mostrar _MENU_ registros por página",
            "zeroRecords": "No se encontraron resultados",
            "info": "Mostrando registros del _START_ al _END_ de un total de _TOTAL_ registros",
            "infoEmpty": "No hay registros disponibles",
            "infoFiltered": "(filtrado de _MAX_ registros totales)",
            "paginate": {
                "first": "Primero",
                "last": "Último",
                "next": "Siguiente",
                "previous": "Anterior"
            }
        },
        "pageLength": 10,
        "responsive": true,
        "dom": '<"d-flex justify-content-between align-items-center flex-wrap gap-3 mb-3"lf>r<"dt-table-scroll"t><"d-flex justify-content-between align-items-center flex-wrap gap-3 mt-3"ip>'
        });
    });

    /**
     * Procesa y muestra mensajes de Django usando SweetAlert2
     */
    const djangoMessagesDiv = document.getElementById('django-messages-data');
    if (djangoMessagesDiv && djangoMessagesDiv.dataset.toastShown !== 'true') {
        djangoMessagesDiv.dataset.toastShown = 'true';
        const messages = djangoMessagesDiv.querySelectorAll('.django-message-item');
        messages.forEach(msgEl => {
            const tags = msgEl.dataset.tags;
            const text = msgEl.dataset.text;
            
            Swal.fire({
                icon: tags === 'error' ? 'error' : (tags === 'success' ? 'success' : 'info'),
                title: tags.charAt(0).toUpperCase() + tags.slice(1),
                text: text,
                toast: true,
                position: 'top-end',
                showConfirmButton: false,
                timer: 5000,
                timerProgressBar: true,
                background: '#1a1a1a',
                color: '#ffffff',
                iconColor: tags === 'success' ? '#10b981' : (tags === 'error' ? '#ef4444' : '#F39C12'),
                customClass: {
                    popup: 'rounded-4 border-white-10 shadow-2xl'
                }
            });
        });
    }
});

/**
 * Filtro para inputs que solo aceptan valores numéricos
 * @listens input
 */
$(document).on('input', '.numeric-only', function() {
    this.value = this.value.replace(/[^0-9]/g, '');
});

/**
 * Confirmación de cierre de sesión con SweetAlert2
 * @listens click
 */
$(document).on('click', '.confirm-logout', function(e) {
    e.preventDefault();
    const url = $(this).attr('href');
    
    const isLight = (document.documentElement.getAttribute('data-theme') || document.body.getAttribute('data-theme')) === 'light';
    Swal.fire({
        title: '¿Cerrar sesión?',
        text: '¿Estás seguro de que deseas salir del sistema?',
        icon: 'question',
        showCancelButton: true,
        confirmButtonColor: '#f97316',
        cancelButtonColor: isLight ? '#64748b' : '#475569',
        confirmButtonText: 'Sí, salir',
        cancelButtonText: 'Cancelar',
        background: isLight ? '#ffffff' : '#1e293b',
        color: isLight ? '#0f172a' : '#f8fafc',
        customClass: {
            popup: 'rounded-4 border-white-10 shadow-2xl'
        }
    }).then((result) => {
        if (result.isConfirmed) {
            window.location.href = url;
        }
    });
});

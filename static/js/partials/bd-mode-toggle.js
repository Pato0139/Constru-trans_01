/**
 * Manejador de confirmación para cambio de modo de base de datos
 */
document.addEventListener('submit', async (event) => {
    const form = event.target;
    if (!form.matches('.bd-mode-form')) return;

    event.preventDefault();

    const message = 'Al hacer esto cerrarás sesión y deberás volver a iniciar sesión. ¿Deseas continuar?';
    const options = {
        title: '¿Cambiar de Base de Datos?',
        text: message,
        icon: 'warning',
        showCancelButton: true,
        confirmButtonColor: '#3085d6',
        cancelButtonColor: '#d33',
        confirmButtonText: 'Sí, continuar',
        cancelButtonText: 'Cancelar'
    };
    let confirmed;
    try {
        confirmed = typeof window.Swal?.fire === 'function'
            ? (await window.Swal.fire(options)).isConfirmed
            : window.confirm(message);
    } catch {
        confirmed = window.confirm(message);
    }
    if (confirmed) form.submit();
});

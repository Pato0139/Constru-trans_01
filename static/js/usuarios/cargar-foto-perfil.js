document.addEventListener('change', function(event) {
    const input = event.target;
    if (input.id !== 'ctAvatarFileInput' || !input.files.length) return;

    const status = document.getElementById('ctAvatarUploadStatus');
    status.textContent = 'Guardando foto…';
    input.form.requestSubmit();
});

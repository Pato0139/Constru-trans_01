document.addEventListener('change', async function(event) {
    const input = event.target;
    if (input.id !== 'foto_perfil_input') return;

    const preview = input.form.querySelector('#preview-image');
    const error = input.form.querySelector('#foto_perfil_error');
    const savedPhoto = preview.dataset.savedPhoto;
    const [file] = input.files;

    error.textContent = '';
    input.removeAttribute('aria-invalid');
    preview.hidden = !savedPhoto;
    if (savedPhoto) {
        preview.src = savedPhoto;
    } else {
        preview.removeAttribute('src');
    }
    if (!file) return;

    if (file.size > 5 * 1024 * 1024) {
        error.textContent = 'La foto debe pesar máximo 5 MB.';
        input.value = '';
        return;
    }

    try {
        const source = await new Promise((resolve, reject) => {
            const reader = new FileReader();
            reader.onload = () => resolve(reader.result);
            reader.onerror = reject;
            reader.readAsDataURL(file);
        });
        const image = new Image();
        image.src = source;
        await image.decode();
        if (input.files[0] !== file) return;
        preview.src = source;
        preview.hidden = false;
    } catch {
        if (input.files[0] !== file) return;
        error.textContent = 'No se pudo abrir la imagen. Selecciona otra foto.';
        input.value = '';
    }
});

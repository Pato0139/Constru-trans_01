from pathlib import Path

from django.conf import settings
from django.core.files.base import ContentFile
from django.core.files.storage import Storage, default_storage
from django.urls import reverse


class DatabaseAvatarStorage(Storage):
    def _photos(self):
        from .models import FotoPerfilArchivo

        return FotoPerfilArchivo.objects.using("default")

    def _save(self, name, content):
        self._photos().create(nombre=name, contenido=content.read())
        return name

    def _open(self, name, mode="rb"):
        photo = self._photos().filter(nombre=name).first()
        if photo is None:
            raise FileNotFoundError(name)
        return ContentFile(bytes(photo.contenido), name=Path(name).name)

    def exists(self, name):
        return self._photos().filter(nombre=name).exists()

    def delete(self, name):
        self._photos().filter(nombre=name).delete()

    def url(self, name):
        return reverse("usuarios:foto_perfil_archivo", kwargs={"nombre": name})


def avatar_storage():
    if getattr(settings, "PROFILE_PHOTOS_IN_DATABASE", False):
        return DatabaseAvatarStorage()
    return default_storage

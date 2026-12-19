"""
Unguessable names for user uploads stored in the public media folder.

Files kept their original names ("cv.pdf", "nin.jpg"), so anyone could fetch
another user's CV or ID document just by guessing a common filename. Uploads
now get a random 32-character name; only the extension is kept.
"""
import os
import uuid

from django.utils.deconstruct import deconstructible


@deconstructible
class RandomName:
    def __init__(self, folder):
        self.folder = folder.strip("/")

    def __call__(self, instance, filename):
        ext = os.path.splitext(filename)[1].lower()[:10]
        return f"{self.folder}/{uuid.uuid4().hex}{ext}"

    def __eq__(self, other):
        return isinstance(other, RandomName) and other.folder == self.folder

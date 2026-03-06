from __future__ import annotations

from flask_login import UserMixin


class User(UserMixin):
    def __init__(self, id: int, nome: str, email: str):
        self.id = id
        self.nome = nome
        self.email = email

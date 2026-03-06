from __future__ import annotations

from flask_login import UserMixin


class User(UserMixin):
    # BUG-A01 FIX v34: adicionado is_admin e ativo para suportar painel admin
    def __init__(self, id: int, nome: str, email: str,
                 is_admin: bool = False, ativo: bool = True):
        self.id = id
        self.nome = nome
        self.email = email
        self.is_admin = bool(is_admin)
        self.ativo = bool(ativo)

from __future__ import annotations

from flask_login import UserMixin

class User(UserMixin):
    """
    Modelo de Usuário (Flask-Login).
    Expandido para incluir variáveis frequentemente acessadas pelo frontend
    (is_admin, ativo, casa_id) sem precisar consultar o banco a cada view.
    """
    def __init__(self, id: int, nome: str, email: str,
                 is_admin: bool = False, ativo: bool = True, casa_id: str = None):
        self.id = id
        self.nome = nome
        self.email = email
        self.is_admin = bool(is_admin)
        self.ativo = bool(ativo)
        self.casa_id = casa_id

    @property
    def is_active(self) -> bool:
        """Flask-Login usa esta property para bloquear usuários desativados.
        Sem esta sobrescrita, UserMixin.is_active retorna True por padrão,
        permitindo que contas desativadas mantenham acesso via sessão existente."""
        return self.ativo
from __future__ import annotations

from dataclasses import dataclass

from flask_login import UserMixin


@dataclass
class User(UserMixin):
    id: int
    nome: str
    email: str
    is_admin: bool = False
    ativo: bool = True
    casa_id: str | None = None

    @property
    def is_active(self) -> bool:  # pragma: no cover - property wrapper
        return bool(self.ativo)

    def get_id(self) -> str:
        return str(self.id)

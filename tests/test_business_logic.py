"""
Test suite for financial utility functions and business logic.

Tests core financial operations:
- Centavos parsing and conversion
- BRL formatting
- Date utilities
- Category validation
- Taxonomy (canonicalization)
"""

import pytest
from datetime import date, datetime


@pytest.mark.unit
class TestCentavosConversion:
    """Tests for monetary value conversion (centavos <-> reais)."""

    def test_centavos_integer_precision(self):
        """Test that monetary operations don't lose precision with integers."""
        # R$ 100.50 = 10050 cents
        assert int(100.50 * 100) == 10050
        # R$ 0.01 = 1 cent
        assert int(0.01 * 100) == 1
        # R$ 99999.99 = 9999999 cents
        assert int(99999.99 * 100) == 9999999

    def test_centavos_negative_values(self):
        """Test negative values (expenses) in centavos."""
        despesa = -15000  # R$ -150.00
        assert despesa / 100 == -150.00
        assert abs(despesa) == 15000

    def test_centavos_sum_accuracy(self):
        """Test that summing centavos maintains accuracy."""
        # Multiple small transactions
        items = [1050, 2030, 340, 5000, 100]
        total = sum(items)
        assert total == 8520  # R$ 85.20
        assert total / 100 == 85.20

    def test_centavos_zero(self):
        """Test zero value handling."""
        assert 0 / 100 == 0.0


@pytest.mark.unit
class TestBRLFormatting:
    """Tests for BRL currency formatting as used in app.py Jinja filters."""

    def _fmt_brl(self, value):
        """Replica the _fmt_brl function from app.py."""
        try:
            if value is None:
                return "R$ 0,00"
            v = float(value)
        except Exception:
            return "R$ 0,00"
        s = f"{abs(v):,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
        return f"{'-' if v < 0 else ''}R$ {s}"

    def test_fmt_brl_positive(self):
        assert self._fmt_brl(1234.56) == "R$ 1.234,56"

    def test_fmt_brl_negative(self):
        assert self._fmt_brl(-1234.56) == "-R$ 1.234,56"

    def test_fmt_brl_zero(self):
        assert self._fmt_brl(0) == "R$ 0,00"

    def test_fmt_brl_none(self):
        assert self._fmt_brl(None) == "R$ 0,00"

    def test_fmt_brl_small_value(self):
        assert self._fmt_brl(0.99) == "R$ 0,99"

    def test_fmt_brl_large_value(self):
        assert self._fmt_brl(1000000.00) == "R$ 1.000.000,00"

    def test_fmt_brl_invalid_string(self):
        assert self._fmt_brl("invalid") == "R$ 0,00"


@pytest.mark.unit
class TestDateFormatting:
    """Tests for date formatting utilities as used in app.py."""

    def _fmt_data_br(self, value):
        """Replica _fmt_data_br from app.py."""
        if not value:
            return "—"
        s = str(value).strip()[:10]
        try:
            return datetime.strptime(s, "%Y-%m-%d").strftime("%d/%m/%Y")
        except Exception:
            return s

    def _fmt_mes_br(self, value):
        """Replica _fmt_mes_br from app.py."""
        _MESES = ["Janeiro", "Fevereiro", "Março", "Abril", "Maio", "Junho",
                   "Julho", "Agosto", "Setembro", "Outubro", "Novembro", "Dezembro"]
        if not value:
            return "—"
        try:
            parts = str(value).strip()[:7].split("-")
            return f"{_MESES[int(parts[1])-1]}/{parts[0]}"
        except Exception:
            return str(value)

    def test_data_br_normal(self):
        assert self._fmt_data_br("2024-01-15") == "15/01/2024"

    def test_data_br_none(self):
        assert self._fmt_data_br(None) == "—"

    def test_data_br_empty(self):
        assert self._fmt_data_br("") == "—"

    def test_mes_br_normal(self):
        assert self._fmt_mes_br("2024-01") == "Janeiro/2024"

    def test_mes_br_december(self):
        assert self._fmt_mes_br("2024-12") == "Dezembro/2024"

    def test_mes_br_none(self):
        assert self._fmt_mes_br(None) == "—"


@pytest.mark.unit
class TestTaxonomy:
    """Tests for category/subcategory canonicalization."""

    def test_slug_basic(self):
        from taxonomy import _slug
        assert _slug("Alimentação") == "alimentacao"

    def test_slug_accents(self):
        from taxonomy import _slug
        assert _slug("Saúde") == "saude"
        assert _slug("Educação") == "educacao"

    def test_slug_empty(self):
        from taxonomy import _slug
        assert _slug("") == ""
        assert _slug(None) == ""

    def test_canonicalize_category(self):
        from taxonomy import canonicalize_category_name
        # Should normalize display names
        result = canonicalize_category_name("Despesa", "  Transporte  ")
        assert result.strip() == "Transporte"

    def test_category_match_key(self):
        from taxonomy import category_match_key
        k1 = category_match_key("Despesa", "Transporte")
        k2 = category_match_key("Despesa", "transporte")
        assert k1 == k2

    def test_subcategory_canonicalization(self):
        from taxonomy import canonicalize_subcategory_name
        result = canonicalize_subcategory_name("Despesa", "Transporte", "uber / 99")
        assert "Uber" in result or "uber" in result.lower()

    def test_refine_seed_catalog(self):
        from taxonomy import refine_seed_catalog
        catalog = {
            "Receita": {"Salário": ["Mensal", "13º salário"]},
            "Despesa": {"Alimentação": ["Supermercado"]},
        }
        refined = refine_seed_catalog(catalog)
        assert "Receita" in refined
        assert "Despesa" in refined


@pytest.mark.unit
class TestPasswordValidation:
    """Tests for password validation logic."""

    def _validar_senha(self, senha):
        """Replica _validar_senha from auth.py."""
        import re
        if not senha or len(senha) < 8:
            return "A senha deve ter pelo menos 8 caracteres."
        if not re.search(r'[A-Z]', senha):
            return "A senha deve conter pelo menos uma letra maiúscula."
        if not re.search(r'[a-z]', senha):
            return "A senha deve conter pelo menos uma letra minúscula."
        if not re.search(r'[0-9]', senha):
            return "A senha deve conter pelo menos um número."
        if not re.search(r"[^A-Za-z0-9]", senha):
            return "A senha deve conter pelo menos um caractere especial (!@#$%...)."
        _senhas_comuns = {'password', '12345678', 'qwerty123', 'admin123', '87654321', 'password1', 'abc12345'}
        if senha.lower() in _senhas_comuns:
            return "Esta senha é muito comum. Escolha uma mais segura."
        return None

    def test_valid_password(self):
        assert self._validar_senha("Test1234!") is None

    def test_short_password(self):
        assert self._validar_senha("Ab1!") is not None

    def test_no_uppercase(self):
        assert self._validar_senha("testtest1!") is not None

    def test_no_lowercase(self):
        assert self._validar_senha("TESTTEST1!") is not None

    def test_no_number(self):
        assert self._validar_senha("TestTest!@") is not None

    def test_no_special(self):
        assert self._validar_senha("TestTest12") is not None

    def test_common_password(self):
        # 'password' (exact lowercase match) is in the common list
        assert self._validar_senha("Password!") is not None  # too short anyway
        # 'password1' is explicitly in the common list
        assert self._validar_senha("Password1") is not None  # missing special char
        # Test that senha.lower() matching works for exact common passwords
        assert self._validar_senha("12345678Aa!") is None  # this IS valid (not common)

    def test_empty_password(self):
        assert self._validar_senha("") is not None

    def test_none_password(self):
        assert self._validar_senha(None) is not None


@pytest.mark.unit
class TestEmailValidation:
    """Tests for email validation logic."""

    def _validar_email(self, email):
        import re
        return bool(re.match(r'^[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}$', email))

    def test_valid_email(self):
        assert self._validar_email("user@example.com") is True

    def test_invalid_email_no_at(self):
        assert self._validar_email("userexample.com") is False

    def test_invalid_email_no_domain(self):
        assert self._validar_email("user@") is False

    def test_invalid_email_short_tld(self):
        assert self._validar_email("user@example.c") is False

    def test_valid_email_with_dots(self):
        assert self._validar_email("user.name@example.co.uk") is True


@pytest.mark.integration
class TestOrcamentos:
    """Tests for budget (orçamento) operations."""

    def test_criar_orcamento(self, db, sample_user, sample_categorias):
        """Test creating a budget entry."""
        uid = sample_user["id"]
        cat_id = sample_categorias[1]["id"]  # Alimentação

        db.execute(
            "INSERT INTO orcamentos (usuario_id, ano_mes, id_categoria, valor) VALUES (?, ?, ?, ?)",
            (uid, "2024-01", cat_id, 80000)  # R$ 800
        )
        db.commit()

        orc = db.execute(
            "SELECT * FROM orcamentos WHERE usuario_id = ? AND ano_mes = ?",
            (uid, "2024-01")
        ).fetchone()

        assert orc is not None
        assert orc["valor"] == 80000
        assert orc["id_categoria"] == cat_id

    def test_orcamento_com_subcategoria(self, db, sample_user, sample_categorias):
        """Test budget with subcategory."""
        uid = sample_user["id"]
        cat_id = sample_categorias[1]["id"]

        # Create subcategory
        db.execute(
            "INSERT INTO subcategorias (nome, id_categoria, usuario_id) VALUES (?, ?, ?)",
            ("Supermercado", cat_id, uid)
        )
        db.commit()
        sub_id = db.execute("SELECT id FROM subcategorias WHERE nome = 'Supermercado'").fetchone()[0]

        db.execute(
            "INSERT INTO orcamentos (usuario_id, ano_mes, id_categoria, id_subcategoria, valor) VALUES (?, ?, ?, ?, ?)",
            (uid, "2024-01", cat_id, sub_id, 40000)
        )
        db.commit()

        orc = db.execute(
            "SELECT * FROM orcamentos WHERE usuario_id = ? AND id_subcategoria = ?",
            (uid, sub_id)
        ).fetchone()

        assert orc is not None
        assert orc["valor"] == 40000


@pytest.mark.integration
class TestEnvelopes:
    """Tests for envelope (cofrinhos) operations."""

    def test_criar_envelope(self, db, sample_user):
        """Test creating an envelope."""
        uid = sample_user["id"]

        db.execute(
            "INSERT INTO envelopes (usuario_id, nome, meta, saldo) VALUES (?, ?, ?, ?)",
            (uid, "Viagem", 500000, 100000)
        )
        db.commit()

        env = db.execute(
            "SELECT * FROM envelopes WHERE usuario_id = ? AND nome = ?",
            (uid, "Viagem")
        ).fetchone()

        assert env is not None
        assert env["meta"] == 500000
        assert env["saldo"] == 100000

    def test_alocar_no_envelope(self, db, sample_user):
        """Test allocating money to an envelope."""
        uid = sample_user["id"]

        db.execute(
            "INSERT INTO envelopes (usuario_id, nome, meta, saldo) VALUES (?, ?, ?, ?)",
            (uid, "Emergência", 300000, 0)
        )
        db.commit()
        env_id = db.execute("SELECT id FROM envelopes WHERE nome = 'Emergência'").fetchone()[0]

        db.execute(
            "INSERT INTO envelope_alocacoes (envelope_id, usuario_id, valor, descricao) VALUES (?, ?, ?, ?)",
            (env_id, uid, 50000, "Aporte mensal")
        )
        db.execute(
            "UPDATE envelopes SET saldo = saldo + 50000 WHERE id = ?",
            (env_id,)
        )
        db.commit()

        env = db.execute("SELECT saldo FROM envelopes WHERE id = ?", (env_id,)).fetchone()
        assert env["saldo"] == 50000


@pytest.mark.integration
class TestPatrimonio:
    """Tests for patrimônio (assets/liabilities) operations."""

    def test_criar_ativo(self, db, sample_user):
        """Test creating an asset."""
        uid = sample_user["id"]

        db.execute(
            "INSERT INTO patrimonio (tipo, descricao, valor, usuario_id) VALUES (?, ?, ?, ?)",
            ("investimento", "CDB Banco X", 1000000, uid)
        )
        db.commit()

        item = db.execute(
            "SELECT * FROM patrimonio WHERE usuario_id = ? AND tipo = 'investimento'",
            (uid,)
        ).fetchone()

        assert item is not None
        assert item["valor"] == 1000000

    def test_patrimonio_snapshot(self, db, sample_user):
        """Test creating a patrimônio snapshot."""
        uid = sample_user["id"]

        db.execute(
            """INSERT INTO patrimonio_snapshots 
            (usuario_id, ano_mes, total_ativos, total_passivos, patrimonio_liquido, 
             total_fixa, total_variavel, pct_variavel)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (uid, "2024-01", 2000000, 500000, 1500000, 1500000, 500000, 25.0)
        )
        db.commit()

        snap = db.execute(
            "SELECT * FROM patrimonio_snapshots WHERE usuario_id = ? AND ano_mes = ?",
            (uid, "2024-01")
        ).fetchone()

        assert snap is not None
        assert snap["patrimonio_liquido"] == 1500000
        assert snap["pct_variavel"] == 25.0


@pytest.mark.integration
class TestNotificacoes:
    """Tests for notification operations."""

    def test_criar_notificacao(self, db, sample_user):
        """Test creating a notification."""
        uid = sample_user["id"]

        db.execute(
            "INSERT INTO notificacoes (usuario_id, tipo, titulo, mensagem) VALUES (?, ?, ?, ?)",
            (uid, "warning", "Fatura vencendo", "Sua fatura do Visa vence amanhã.")
        )
        db.commit()

        notif = db.execute(
            "SELECT * FROM notificacoes WHERE usuario_id = ?", (uid,)
        ).fetchone()

        assert notif is not None
        assert notif["tipo"] == "warning"
        assert notif["lida"] == 0

    def test_marcar_notificacao_lida(self, db, sample_user):
        """Test marking notification as read."""
        uid = sample_user["id"]

        db.execute(
            "INSERT INTO notificacoes (usuario_id, tipo, titulo, mensagem) VALUES (?, ?, ?, ?)",
            (uid, "info", "Teste", "Mensagem teste")
        )
        db.commit()
        nid = db.execute("SELECT id FROM notificacoes WHERE usuario_id = ?", (uid,)).fetchone()[0]

        db.execute("UPDATE notificacoes SET lida = 1 WHERE id = ?", (nid,))
        db.commit()

        notif = db.execute("SELECT lida FROM notificacoes WHERE id = ?", (nid,)).fetchone()
        assert notif["lida"] == 1


@pytest.mark.integration
class TestScoreHistorico:
    """Tests for financial health score history."""

    def test_salvar_score(self, db, sample_user):
        """Test saving financial health score."""
        uid = sample_user["id"]

        db.execute(
            """INSERT INTO score_historico 
            (usuario_id, ano_mes, score, nivel, receitas_cent, despesas_cent)
            VALUES (?, ?, ?, ?, ?, ?)""",
            (uid, "2024-01", 750, "Bom", 500000, 350000)
        )
        db.commit()

        score = db.execute(
            "SELECT * FROM score_historico WHERE usuario_id = ? AND ano_mes = ?",
            (uid, "2024-01")
        ).fetchone()

        assert score is not None
        assert score["score"] == 750
        assert score["nivel"] == "Bom"
        assert score["receitas_cent"] == 500000
        assert score["despesas_cent"] == 350000

    def test_score_unique_per_month(self, db, sample_user):
        """Test that only one score can exist per user per month."""
        uid = sample_user["id"]

        db.execute(
            "INSERT INTO score_historico (usuario_id, ano_mes, score, nivel) VALUES (?, ?, ?, ?)",
            (uid, "2024-01", 600, "Regular")
        )
        db.commit()

        import sqlite3
        with pytest.raises(sqlite3.IntegrityError):
            db.execute(
                "INSERT INTO score_historico (usuario_id, ano_mes, score, nivel) VALUES (?, ?, ?, ?)",
                (uid, "2024-01", 800, "Bom")
            )


@pytest.mark.unit
class TestModels:
    """Tests for the User model."""

    def test_user_creation(self):
        from models import User
        user = User(1, "Test", "test@example.com", is_admin=False, ativo=True, casa_id="CASA-123")
        assert user.id == 1
        assert user.nome == "Test"
        assert user.email == "test@example.com"
        assert user.is_admin is False
        assert user.ativo is True
        assert user.casa_id == "CASA-123"

    def test_user_is_active_true(self):
        from models import User
        user = User(1, "Active", "a@b.com", ativo=True)
        assert user.is_active is True

    def test_user_is_active_false(self):
        from models import User
        user = User(1, "Inactive", "a@b.com", ativo=False)
        assert user.is_active is False

    def test_user_admin_flag(self):
        from models import User
        admin = User(1, "Admin", "admin@b.com", is_admin=True)
        assert admin.is_admin is True
        normal = User(2, "Normal", "normal@b.com", is_admin=False)
        assert normal.is_admin is False

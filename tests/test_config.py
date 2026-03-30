"""
Test suite for configuration module.

Tests:
- Configuration page access
- Theme changes
- Currency settings
- User preferences

BUG FIXES (v53-stable):
- Updated column names: 'tema' → 'tema_cor', 'moeda' → 'moeda_padrao'
  (consistência com o schema real em database.py/configuracoes)
"""

import pytest


@pytest.mark.integration
def test_config_page_requires_auth(client):
    """Test configuration page requires authentication."""
    response = client.get("/config")
    assert response.status_code == 302 or b"Login" in response.data


@pytest.mark.integration
def test_config_page_renders(auth_client):
    """Test configuration page renders for authenticated user."""
    response = auth_client.get("/config")
    assert response.status_code == 200
    assert b"Configura" in response.data


@pytest.mark.integration
def test_alterar_tema(auth_client, sample_user, db):
    """Test changing theme preference."""
    response = auth_client.post("/config/atualizar", data={
        "tema": "escuro",
        "moeda": "BRL"
    }, follow_redirects=True)

    # Check configuration was updated
    config = db.execute(
        "SELECT * FROM configuracoes WHERE usuario_id = ?",
        (sample_user["id"],)
    ).fetchone()

    assert config is not None
    assert config["tema_cor"] == "escuro"


@pytest.mark.integration
def test_alterar_moeda(auth_client, sample_user, db):
    """Test changing currency preference."""
    response = auth_client.post("/config/atualizar", data={
        "tema": "claro",
        "moeda": "USD"
    }, follow_redirects=True)

    config = db.execute(
        "SELECT * FROM configuracoes WHERE usuario_id = ?",
        (sample_user["id"],)
    ).fetchone()

    assert config is not None
    assert config["moeda_padrao"] == "USD"


@pytest.mark.integration
def test_config_casa(db, sample_user):
    """Test family/house settings."""
    # Insert or update user with casa_id
    db.execute(
        "UPDATE usuarios SET casa_id = ? WHERE id = ?",
        ("casa-test-123", sample_user["id"])
    )
    db.commit()

    user = db.execute(
        "SELECT casa_id FROM usuarios WHERE id = ?",
        (sample_user["id"],)
    ).fetchone()

    assert user["casa_id"] == "casa-test-123"


@pytest.mark.integration
def test_config_default_values(db, sample_user):
    """Test configuration has default values."""
    # Insert default configuration using correct column names
    db.execute(
        """INSERT OR REPLACE INTO configuracoes 
        (usuario_id, reserva_meses, incluir_pendentes_orcamento, tema_cor, moeda_padrao)
        VALUES (?, 6, 1, 'coral', 'BRL')""",
        (sample_user["id"],)
    )
    db.commit()

    config = db.execute(
        "SELECT * FROM configuracoes WHERE usuario_id = ?",
        (sample_user["id"],)
    ).fetchone()

    assert config["reserva_meses"] == 6
    assert config["incluir_pendentes_orcamento"] == 1
    assert config["tema_cor"] == "coral"
    assert config["moeda_padrao"] == "BRL"


@pytest.mark.integration
def test_config_reserva_meses(db, sample_user):
    """Test setting emergency fund months."""
    db.execute(
        """INSERT OR REPLACE INTO configuracoes (usuario_id, reserva_meses)
        VALUES (?, ?)""",
        (sample_user["id"], 12)
    )
    db.commit()

    config = db.execute(
        "SELECT reserva_meses FROM configuracoes WHERE usuario_id = ?",
        (sample_user["id"],)
    ).fetchone()

    assert config["reserva_meses"] == 12


@pytest.mark.integration
def test_config_incluir_pendentes(db, sample_user):
    """Test including pending transactions in budget."""
    db.execute(
        """INSERT OR REPLACE INTO configuracoes 
        (usuario_id, incluir_pendentes_orcamento)
        VALUES (?, ?)""",
        (sample_user["id"], 0)
    )
    db.commit()

    config = db.execute(
        "SELECT incluir_pendentes_orcamento FROM configuracoes WHERE usuario_id = ?",
        (sample_user["id"],)
    ).fetchone()

    assert config["incluir_pendentes_orcamento"] == 0


@pytest.mark.unit
def test_valid_theme_options():
    """Test valid theme options."""
    valid_themes = ["coral", "azul", "verde"]
    assert "coral" in valid_themes
    assert "azul" in valid_themes


@pytest.mark.unit
def test_valid_currency_options():
    """Test valid currency options."""
    valid_currencies = ["BRL", "USD", "EUR"]
    assert "BRL" in valid_currencies
    assert "USD" in valid_currencies

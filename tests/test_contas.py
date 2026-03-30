"""
Test suite for accounts (contas) and cards module.

Tests:
- Account creation and management
- Credit card management
- Balance tracking
- Transfers between accounts
"""

import pytest


@pytest.mark.integration
def test_criar_conta(auth_client, sample_user, db):
    """Test creating a bank account."""
    response = auth_client.post("/contas/criar", data={
        "nome": "Nova Conta",
        "saldo_inicial": "1500.00"
    }, follow_redirects=True)

    # Check account was created
    conta = db.execute(
        "SELECT * FROM contas WHERE nome = ? AND usuario_id = ?",
        ("Nova Conta", sample_user["id"])
    ).fetchone()

    assert conta is not None
    assert conta["saldo_inicial"] == 150000  # R$ 1500.00 in cents
    assert conta["saldo_atual"] == 150000


@pytest.mark.integration
def test_listar_contas(auth_client, sample_contas):
    """Test listing bank accounts."""
    response = auth_client.get("/conta-cartao")
    assert response.status_code == 200
    assert b"Contas" in response.data


@pytest.mark.integration
def test_editar_conta(db, sample_user, sample_contas):
    """Test editing account information."""
    conta_id = sample_contas[0]["id"]

    db.execute(
        "UPDATE contas SET nome = ? WHERE id = ?",
        ("Conta Atualizada", conta_id)
    )
    db.commit()

    conta = db.execute("SELECT * FROM contas WHERE id = ?", (conta_id,)).fetchone()
    assert conta["nome"] == "Conta Atualizada"


@pytest.mark.integration
def test_criar_cartao(auth_client, sample_user, sample_contas, db):
    """Test creating a credit card."""
    conta_id = sample_contas[0]["id"]

    response = auth_client.post("/cartoes/criar", data={
        "nome": "Cartão Teste",
        "limite": "5000.00",
        "dia_fechamento": "15",
        "dia_vencimento": "25",
        "id_conta": str(conta_id)
    }, follow_redirects=True)

    # Check card was created
    cartao = db.execute(
        "SELECT * FROM cartoes WHERE nome = ? AND usuario_id = ?",
        ("Cartão Teste", sample_user["id"])
    ).fetchone()

    assert cartao is not None
    assert cartao["limite"] == 500000  # R$ 5000.00 in cents
    assert cartao["dia_fechamento"] == 15
    assert cartao["dia_vencimento"] == 25


@pytest.mark.integration
def test_transferencia(db, sample_user, sample_contas):
    """Test transfer between accounts."""
    conta_origem = sample_contas[0]["id"]
    conta_destino = sample_contas[1]["id"]
    valor_transferencia = 10000  # R$ 100.00 in cents

    # Get initial balances
    saldo_origem_antes = db.execute(
        "SELECT saldo_atual FROM contas WHERE id = ?", (conta_origem,)
    ).fetchone()["saldo_atual"]

    saldo_destino_antes = db.execute(
        "SELECT saldo_atual FROM contas WHERE id = ?", (conta_destino,)
    ).fetchone()["saldo_atual"]

    # Simulate transfer (update balances)
    db.execute(
        "UPDATE contas SET saldo_atual = saldo_atual - ? WHERE id = ?",
        (valor_transferencia, conta_origem)
    )
    db.execute(
        "UPDATE contas SET saldo_atual = saldo_atual + ? WHERE id = ?",
        (valor_transferencia, conta_destino)
    )
    db.commit()

    # Verify balances
    saldo_origem_depois = db.execute(
        "SELECT saldo_atual FROM contas WHERE id = ?", (conta_origem,)
    ).fetchone()["saldo_atual"]

    saldo_destino_depois = db.execute(
        "SELECT saldo_atual FROM contas WHERE id = ?", (conta_destino,)
    ).fetchone()["saldo_atual"]

    assert saldo_origem_depois == saldo_origem_antes - valor_transferencia
    assert saldo_destino_depois == saldo_destino_antes + valor_transferencia


@pytest.mark.integration
def test_saldo_conta(db, sample_user, sample_contas):
    """Test account balance calculation."""
    conta_id = sample_contas[0]["id"]

    conta = db.execute("SELECT * FROM contas WHERE id = ?", (conta_id,)).fetchone()

    # Initial balance should equal current balance for new account
    assert conta["saldo_inicial"] == conta["saldo_atual"]


@pytest.mark.integration
def test_cartao_limite_validation(db, sample_user, sample_contas):
    """Test credit card has proper limit set."""
    conta_id = sample_contas[0]["id"]

    # Create card with specific limit
    db.execute(
        """INSERT INTO cartoes (nome, limite, dia_fechamento, dia_vencimento, id_conta, usuario_id)
        VALUES (?, ?, ?, ?, ?, ?)""",
        ("Teste Limite", 300000, 10, 20, conta_id, sample_user["id"])
    )
    db.commit()

    cartao = db.execute(
        "SELECT * FROM cartoes WHERE nome = ?", ("Teste Limite",)
    ).fetchone()

    assert cartao["limite"] == 300000  # R$ 3000.00


@pytest.mark.integration
def test_conta_compartilhada(db, sample_user):
    """Test creating shared account."""
    db.execute(
        """INSERT INTO contas (nome, saldo_inicial, saldo_atual, usuario_id, compartilhada)
        VALUES (?, ?, ?, ?, 1)""",
        ("Conta Compartilhada", 200000, 200000, sample_user["id"])
    )
    db.commit()

    conta = db.execute(
        "SELECT * FROM contas WHERE nome = ?", ("Conta Compartilhada",)
    ).fetchone()

    assert conta["compartilhada"] == 1


@pytest.mark.integration
def test_contas_requires_auth(client):
    """Test contas page requires authentication."""
    response = client.get("/conta-cartao")
    assert response.status_code == 302 or b"Login" in response.data


@pytest.mark.integration
def test_multiple_cartoes_per_conta(db, sample_user, sample_contas):
    """Test multiple cards can be linked to same account."""
    conta_id = sample_contas[0]["id"]

    # Create two cards for the same account
    db.execute(
        """INSERT INTO cartoes (nome, limite, dia_fechamento, dia_vencimento, id_conta, usuario_id)
        VALUES (?, ?, ?, ?, ?, ?)""",
        ("Cartão 1", 100000, 5, 15, conta_id, sample_user["id"])
    )

    db.execute(
        """INSERT INTO cartoes (nome, limite, dia_fechamento, dia_vencimento, id_conta, usuario_id)
        VALUES (?, ?, ?, ?, ?, ?)""",
        ("Cartão 2", 200000, 10, 20, conta_id, sample_user["id"])
    )
    db.commit()

    cartoes = db.execute(
        "SELECT * FROM cartoes WHERE id_conta = ?", (conta_id,)
    ).fetchall()

    assert len(cartoes) >= 2

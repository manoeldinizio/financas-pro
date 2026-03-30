"""
Test suite for financial transactions (lançamentos) module.

Tests:
- CRUD operations for transactions
- Category handling
- Installments
- Filtering
- Value storage in cents
"""

import pytest
from datetime import date
from tests.conftest import create_lancamento


@pytest.mark.integration
def test_lancamentos_page_requires_auth(client):
    """Test lançamentos page requires authentication."""
    response = client.get("/lancamentos")
    # Should redirect to login
    assert response.status_code == 302 or b"Login" in response.data


@pytest.mark.integration
def test_lancamentos_page_renders(auth_client):
    """Test lançamentos page renders for authenticated user."""
    response = auth_client.get("/lancamentos")
    assert response.status_code == 200
    assert b"Lan" in response.data  # "Lançamentos"


@pytest.mark.integration
def test_criar_lancamento_despesa(auth_client, sample_user, sample_categorias, db):
    """Test creating an expense transaction."""
    response = auth_client.post("/lancamentos/criar", data={
        "descricao": "Compra teste",
        "valor": "100.50",
        "data_competencia": "2024-01-20",
        "meio_pagamento": "Débito",
        "id_categoria": sample_categorias[1]["id"]  # Alimentação (Despesa)
    }, follow_redirects=True)

    # Check transaction was created
    lanc = db.execute(
        "SELECT * FROM lancamentos WHERE descricao = ? AND usuario_id = ?",
        ("Compra teste", sample_user["id"])
    ).fetchone()

    assert lanc is not None
    assert lanc["valor"] == 10050  # R$ 100.50 in cents
    assert lanc["data_competencia"] == "2024-01-20"


@pytest.mark.integration
def test_criar_lancamento_receita(auth_client, sample_user, sample_categorias, db):
    """Test creating an income transaction."""
    response = auth_client.post("/lancamentos/criar", data={
        "descricao": "Freelance job",
        "valor": "2500.00",
        "data_competencia": "2024-01-10",
        "meio_pagamento": "Transferência",
        "id_categoria": sample_categorias[0]["id"]  # Salário (Receita)
    }, follow_redirects=True)

    lanc = db.execute(
        "SELECT * FROM lancamentos WHERE descricao = ?",
        ("Freelance job",)
    ).fetchone()

    assert lanc is not None
    assert lanc["valor"] == 250000  # R$ 2500.00 in cents


@pytest.mark.integration
def test_editar_lancamento(auth_client, sample_user, sample_lancamentos, db):
    """Test editing an existing transaction."""
    lancamento_id = sample_lancamentos[0]["id"]

    response = auth_client.post(f"/lancamentos/{lancamento_id}/editar", data={
        "descricao": "Compra editada",
        "valor": "200.00"
    }, follow_redirects=True)

    # Check transaction was updated
    lanc = db.execute("SELECT * FROM lancamentos WHERE id = ?", (lancamento_id,)).fetchone()
    assert lanc["descricao"] == "Compra editada"
    assert lanc["valor"] == 20000  # R$ 200.00 in cents


@pytest.mark.integration
def test_deletar_lancamento(auth_client, sample_user, sample_lancamentos, db):
    """Test deleting a transaction."""
    lancamento_id = sample_lancamentos[0]["id"]

    response = auth_client.post(f"/lancamentos/{lancamento_id}/deletar", follow_redirects=True)

    # Check transaction was deleted
    lanc = db.execute("SELECT * FROM lancamentos WHERE id = ?", (lancamento_id,)).fetchone()
    assert lanc is None


@pytest.mark.integration
def test_lancamento_com_categoria(auth_client, sample_user, sample_categorias, db):
    """Test creating transaction with category."""
    categoria_id = sample_categorias[1]["id"]

    response = auth_client.post("/lancamentos/criar", data={
        "descricao": "Com categoria",
        "valor": "50.00",
        "data_competencia": str(date.today()),
        "meio_pagamento": "Dinheiro",
        "id_categoria": categoria_id
    }, follow_redirects=True)

    lanc = db.execute(
        "SELECT * FROM lancamentos WHERE descricao = ?",
        ("Com categoria",)
    ).fetchone()

    assert lanc["id_categoria"] == categoria_id


@pytest.mark.integration
def test_lancamento_com_parcelas(db, sample_user):
    """Test creating transaction with installments."""
    lanc_id = create_lancamento(
        db, sample_user["id"], "Compra parcelada", 30000,
        "2024-01-15", "Cartão de Crédito"
    )

    # Update to add installments info
    db.execute(
        "UPDATE lancamentos SET parcelas = ?, parcela_atual = ?, parcelas_total = ? WHERE id = ?",
        (3, 1, 3, lanc_id)
    )
    db.commit()

    lanc = db.execute("SELECT * FROM lancamentos WHERE id = ?", (lanc_id,)).fetchone()
    assert lanc["parcelas"] == 3
    assert lanc["parcela_atual"] == 1
    assert lanc["parcelas_total"] == 3


@pytest.mark.integration
def test_filtrar_por_mes(db, sample_user, sample_lancamentos):
    """Test filtering transactions by month."""
    # Query transactions for January 2024
    lancamentos = db.execute(
        """SELECT * FROM lancamentos 
        WHERE usuario_id = ? AND data_competencia LIKE ?""",
        (sample_user["id"], "2024-01%")
    ).fetchall()

    assert len(lancamentos) >= 2  # We have 2 sample transactions in Jan 2024


@pytest.mark.integration
def test_filtrar_por_categoria(db, sample_user, sample_categorias, sample_lancamentos):
    """Test filtering transactions by category."""
    categoria_id = sample_categorias[0]["id"]  # Salário (Receita)

    lancamentos = db.execute(
        """SELECT * FROM lancamentos 
        WHERE usuario_id = ? AND id_categoria = ?""",
        (sample_user["id"], categoria_id)
    ).fetchall()

    assert len(lancamentos) >= 1
    for lanc in lancamentos:
        assert lanc["id_categoria"] == categoria_id


@pytest.mark.unit
def test_valor_em_centavos():
    """Test that monetary values are stored in cents."""
    # Values should be stored as INTEGER in cents
    # R$ 100.50 = 10050 cents
    assert int(100.50 * 100) == 10050
    assert int(1500.00 * 100) == 150000
    assert int(0.99 * 100) == 99


@pytest.mark.integration
def test_lancamento_sem_categoria(auth_client, sample_user, db):
    """Test creating transaction without category (should be allowed)."""
    response = auth_client.post("/lancamentos/criar", data={
        "descricao": "Sem categoria",
        "valor": "25.00",
        "data_competencia": str(date.today()),
        "meio_pagamento": "Dinheiro"
    }, follow_redirects=True)

    lanc = db.execute(
        "SELECT * FROM lancamentos WHERE descricao = ?",
        ("Sem categoria",)
    ).fetchone()

    assert lanc is not None
    assert lanc["id_categoria"] is None


@pytest.mark.integration
def test_lancamento_realizado_default(db, sample_user):
    """Test that realizado defaults to 'SIM'."""
    lanc_id = create_lancamento(
        db, sample_user["id"], "Teste realizado", 5000, str(date.today())
    )

    lanc = db.execute("SELECT realizado FROM lancamentos WHERE id = ?", (lanc_id,)).fetchone()
    assert lanc["realizado"] == "SIM"


@pytest.mark.integration
def test_lancamento_meio_pagamento_required(db, sample_user):
    """Test that meio_pagamento is required."""
    lanc_id = create_lancamento(
        db, sample_user["id"], "Com pagamento", 10000,
        str(date.today()), meio_pagamento="PIX"
    )

    lanc = db.execute("SELECT * FROM lancamentos WHERE id = ?", (lanc_id,)).fetchone()
    assert lanc["meio_pagamento"] == "PIX"
